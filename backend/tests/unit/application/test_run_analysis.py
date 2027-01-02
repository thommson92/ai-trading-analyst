"""Tests des Anwendungsfalls RunAnalysisUseCase (Sprint 1B).

Prueft ausschliesslich Orchestrierung: Statusuebergaenge, Fehlerisolation je
Aktie und vollstaendiges Scheitern vor Beginn des Screenings. Die
Signalauswertung selbst ist bereits in ``tests/unit/domain/screening``
abgedeckt -- hier zaehlt nur, dass der Use Case sie korrekt aufruft und mit
dem Ergebnis richtig umgeht.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import cycle

import pytest

from ai_trading_analyst.application import run_analysis
from ai_trading_analyst.application.bereitschaft import Bereitschaft
from ai_trading_analyst.application.kerzenvorrat import Kerzenvorrat
from ai_trading_analyst.application.run_analysis import AgentConcurrency, RunAnalysisUseCase
from ai_trading_analyst.bootstrap import build_scoring_params
from ai_trading_analyst.config import LoggingConfig
from ai_trading_analyst.config.loader import load_config
from ai_trading_analyst.domain.analysis import (
    AnalysisRunSummary,
    MarketDataProviderError,
    RepeatSuppressionParameters,
    RunStatus,
    Stock,
    StockScreeningOutcome,
)
from ai_trading_analyst.domain.analysts import AnalystRecommendationStatus
from ai_trading_analyst.domain.backtesting import BacktestParameters
from ai_trading_analyst.domain.earnings import (
    EarningsFilterParameters,
    EarningsFilterStatus,
    NextEarningsDate,
)
from ai_trading_analyst.domain.fundamentals import FundamentalStatus
from ai_trading_analyst.domain.options import OptionsAnalysis, OptionsStatus
from ai_trading_analyst.domain.report import REPORT_SCHEMA_VERSION
from ai_trading_analyst.domain.research import ResearchReport, ResearchStatus
from ai_trading_analyst.domain.scheduling import (
    DashboardPreviewUrlError,
    DashboardPublisher,
    DashboardPublisherError,
    DashboardUploadError,
    Notifier,
    NotifierError,
)
from ai_trading_analyst.domain.scoring import ScoreKind, ScoreStatus
from ai_trading_analyst.domain.screening import (
    SIGNAL_RULE_VERSION,
    CandidateRuleParameters,
    CandleSeries,
    ScreeningResult,
    ScreeningStatus,
)
from ai_trading_analyst.domain.technical import (
    PriceZone,
    TechnicalAnalysisParameters,
    TechnicalAssessment,
    TechnicalAssessmentStatus,
    TechnicalSnapshot,
    TechnicalStatus,
    TurningPointsRating,
)
from ai_trading_analyst.observability import configure_logging
from tests.unit.application.conftest import (
    FakeAnalysisRunRepository,
    FakeAnalystRecommendationsProvider,
    FakeBacktestResultRepository,
    FakeEarningsProvider,
    FakeFundamentalDataProvider,
    FakeMarketDataProvider,
    FakeOptionsDataProvider,
    FakeProcessingErrorRepository,
    FakeResearchProvider,
    FakeScreeningResultRepository,
    FakeStockReportRepository,
    FakeStockRepository,
    FakeTechnicalInterpreter,
    FakeUnitOfWork,
    InMemoryIntradayBarRepository,
    make_incomplete_series,
    make_rated_series,
    make_series,
    make_stock,
)

_PARAMS = CandidateRuleParameters(
    required_crossing_signals=2, signal_lookback_previous_candles=5, warmup_candles=10
)
_EARNINGS_PARAMS = EarningsFilterParameters(configured_exclusion_candles=20, candles_per_day=2)
_SERIES_LENGTH = 11
_BACKTEST_PARAMS = BacktestParameters(
    horizons=(2,),
    minimum_sample_size=1,
    normal_confidence_sample_size=2,
    history_years=5,
)
"""Ein kurzer Horizont, damit die elf Kerzen der Testreihe ueberhaupt
Ereignisse liefern. Was der Backtest inhaltlich rechnet, prueft
``tests/unit/domain/backtesting``; hier zaehlt nur, dass der Use Case ihn
aufruft und das Ergebnis richtig ablegt."""

_SCORING_PARAMS = build_scoring_params(load_config().config)
"""Die Score-Parameter aus der **ausgelieferten** ``config/default.yaml``.

Nicht von Hand gesetzt: Die Schwellen sind gemessen (ADR 0045), und was der
Use Case hier zeigen soll, ist ohnehin nur, dass er beide Scores rechnet und
ablegt. Was sie inhaltlich ergeben, prueft ``tests/unit/domain/scoring``."""

_TECHNICAL_PARAMS = TechnicalAnalysisParameters(
    pivot_reach=1,
    atr_length=2,
    trend_lookback=2,
    extremes_lookback=3,
    history_candles=100,
)
"""Kleine Fenster, damit die elf Kerzen der Testreihe fuer eine
vollstaendige Chartauswertung reichen -- die Voreinstellungen aus ADR 0025
brauchen 40. Was die Auswertung inhaltlich rechnet, prueft
``tests/unit/domain/technical``; hier zaehlt nur, dass der Use Case sie
zur richtigen Zeit aufruft."""


def _build_use_case(
    provider: FakeMarketDataProvider,
    earnings_provider: FakeEarningsProvider | None = None,
    research_provider: FakeResearchProvider | None = None,
    technical_interpreter: FakeTechnicalInterpreter | None = None,
    fundamental_provider: FakeFundamentalDataProvider | None = None,
    ratings_provider: FakeAnalystRecommendationsProvider | None = None,
    options_provider: FakeOptionsDataProvider | None = None,
    technical_params: TechnicalAnalysisParameters | None = None,
    agent_concurrency: AgentConcurrency | None = None,
    backtest_params: BacktestParameters | None = None,
    notifier: Notifier | None = None,
    notify_without_candidates: bool = False,
    repeat_suppression: RepeatSuppressionParameters | None = None,
    min_turning_points: int = 0,
    dashboard_publisher: DashboardPublisher | None = None,
    bereitschaft: Bereitschaft | None = None,
    kerzenvorrat: Kerzenvorrat | None = None,
    export_zeitgrenze: float | None = None,
    gesperrte_reihen: Mapping[str, str] | None = None,
) -> tuple[
    RunAnalysisUseCase,
    FakeStockRepository,
    FakeAnalysisRunRepository,
    FakeScreeningResultRepository,
    FakeProcessingErrorRepository,
]:
    stocks_repo = FakeStockRepository()
    runs_repo = FakeAnalysisRunRepository()
    results_repo = FakeScreeningResultRepository()
    errors_repo = FakeProcessingErrorRepository()
    bars_repo = InMemoryIntradayBarRepository()

    def uow_factory() -> FakeUnitOfWork:
        return FakeUnitOfWork(stocks_repo, bars_repo, runs_repo, results_repo, errors_repo)

    use_case = RunAnalysisUseCase(
        provider,
        earnings_provider or FakeEarningsProvider(),
        research_provider or FakeResearchProvider(),
        technical_interpreter or FakeTechnicalInterpreter(),
        fundamental_provider or FakeFundamentalDataProvider(),
        ratings_provider or FakeAnalystRecommendationsProvider(),
        options_provider or FakeOptionsDataProvider(),
        uow_factory,
        _PARAMS,
        _EARNINGS_PARAMS,
        technical_params or _TECHNICAL_PARAMS,
        backtest_params or _BACKTEST_PARAMS,
        _SCORING_PARAMS,
        agent_concurrency=agent_concurrency,
        notifier=notifier,
        notify_without_candidates=notify_without_candidates,
        repeat_suppression=repeat_suppression,
        min_turning_points=min_turning_points,
        dashboard_publisher=dashboard_publisher,
        bereitschaft=bereitschaft,
        kerzenvorrat=kerzenvorrat,
        export_zeitgrenze=export_zeitgrenze,
        gesperrte_reihen=gesperrte_reihen,
    )
    return use_case, stocks_repo, runs_repo, results_repo, errors_repo


class TestVollstaendigErfolgreicherLauf:
    def test_alle_aktien_werden_gescreent_und_status_ist_completed(self) -> None:
        stock_a, stock_b = make_stock("AAA"), make_stock("BBB")
        provider = FakeMarketDataProvider(
            stocks=(stock_a, stock_b),
            series_by_symbol={
                "AAA": make_series(_SERIES_LENGTH, candidate=True),
                "BBB": make_series(_SERIES_LENGTH, candidate=False),
            },
        )
        use_case, stocks_repo, runs_repo, results_repo, errors_repo = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert summary.run.number_of_stocks == 2
        assert summary.run.candidates_found == 1
        assert len(summary.outcomes) == 2
        assert not summary.errors
        assert {s.symbol for s in stocks_repo.added} == {"AAA", "BBB"}
        assert len(results_repo.added) == 2
        assert not errors_repo.added
        assert runs_repo.get(summary.run.id) == summary.run


class TestTeilweiseErfolgreicherLauf:
    def test_ein_providerfehler_fuehrt_zu_partially_completed(self) -> None:
        stock_a, stock_b = make_stock("AAA"), make_stock("BROKEN")
        provider = FakeMarketDataProvider(
            stocks=(stock_a, stock_b),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=False)},
            error_symbols=frozenset({"BROKEN"}),
        )
        use_case, _, _, results_repo, errors_repo = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.PARTIALLY_COMPLETED
        assert len(summary.outcomes) == 1
        assert summary.outcomes[0].stock.symbol == "AAA"
        assert len(summary.errors) == 1
        assert summary.errors[0].stock_symbol == "BROKEN"
        assert len(results_repo.added) == 1
        assert len(errors_repo.added) == 1

    def test_ein_fehler_stoppt_nicht_die_verarbeitung_der_uebrigen_aktien(self) -> None:
        """Fehlerisolation: BROKEN scheitert in der Mitte, CCC danach wird trotzdem verarbeitet."""
        stocks = (make_stock("AAA"), make_stock("BROKEN"), make_stock("CCC"))
        provider = FakeMarketDataProvider(
            stocks=stocks,
            series_by_symbol={
                "AAA": make_series(_SERIES_LENGTH, candidate=False),
                "CCC": make_series(_SERIES_LENGTH, candidate=False),
            },
            error_symbols=frozenset({"BROKEN"}),
        )
        use_case, _, _, results_repo, errors_repo = _build_use_case(provider)

        summary = use_case.execute()

        assert {o.stock.symbol for o in summary.outcomes} == {"AAA", "CCC"}
        assert {e.stock_symbol for e in summary.errors} == {"BROKEN"}
        assert len(results_repo.added) == 2
        assert len(errors_repo.added) == 1

    def test_unknown_data_incomplete_zaehlt_nicht_als_kandidat(self) -> None:
        stock = make_stock("INCOMPLETE")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"INCOMPLETE": make_incomplete_series(_SERIES_LENGTH)}
        )
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert summary.run.candidates_found == 0
        assert summary.outcomes[0].result.status == ScreeningStatus.UNKNOWN_DATA_INCOMPLETE


class TestVollstaendigesScheiternVorScreeningbeginn:
    def test_fehlschlagende_aktienliste_fuehrt_direkt_zu_failed(self) -> None:
        provider = FakeMarketDataProvider(
            stocks=(),
            series_by_symbol={},
            list_stocks_error=MarketDataProviderError("Marktdatenanbieter nicht erreichbar"),
        )
        use_case, stocks_repo, runs_repo, results_repo, errors_repo = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.FAILED
        assert summary.run.number_of_stocks == 0
        assert summary.run.error_message == "Marktdatenanbieter nicht erreichbar"
        assert not summary.outcomes
        assert not summary.errors
        assert not stocks_repo.added
        assert not results_repo.added
        assert not errors_repo.added
        persisted_run = runs_repo.get(summary.run.id)
        assert persisted_run is not None
        assert persisted_run.status == RunStatus.FAILED

    def test_leere_aktienliste_gilt_als_erfolgreich_abgeschlossen(self) -> None:
        """Kein Fehler, nur nichts zu tun -- kein Grund fuer FAILED."""
        provider = FakeMarketDataProvider(stocks=(), series_by_symbol={})
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert summary.run.number_of_stocks == 0


class TestWiederholsperre:
    """Die Wiederholsperre des Tageslaufs (ADR 0054).

    Vortagesanalysen liegen als Zeilen im Ergebnis-Repository. Das Fenster
    zaehlt Kalendertage der Boersenzeit und klammert den laufenden Tag aus
    -- ein zweiter Lauf desselben Tages (Dispatcher-Retry nach Absturz)
    sperrt deshalb nichts.
    """

    _SPERRE = RepeatSuppressionParameters(window_days=7)

    @staticmethod
    def _fruehere_analyse(symbol: str, evaluated_at: datetime) -> StockScreeningOutcome:
        return StockScreeningOutcome(
            analysis_run_id=uuid.uuid4(),
            stock=make_stock(symbol),
            result=ScreeningResult(status=ScreeningStatus.CANDIDATE),
            decision_candle_index=0,
            evaluated_at=evaluated_at,
            signal_rule_version=SIGNAL_RULE_VERSION,
        )

    @staticmethod
    def _provider(symbol: str = "CAND") -> FakeMarketDataProvider:
        return FakeMarketDataProvider(
            stocks=(make_stock(symbol),),
            series_by_symbol={symbol: make_series(_SERIES_LENGTH, candidate=True)},
        )

    def test_kuerzlich_voll_analysiertes_symbol_wird_komplett_uebersprungen(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Zwei Tage zurueck: sicher ein frueherer Boersen-Kalendertag,
        # unabhaengig davon, zu welcher Uhrzeit der Test laeuft.
        vorgestern = datetime.now(UTC) - timedelta(days=2)
        earnings_provider = FakeEarningsProvider()
        use_case, _, _, results_repo, errors_repo = _build_use_case(
            self._provider(), earnings_provider, repeat_suppression=self._SPERRE
        )
        results_repo.added.append(self._fruehere_analyse("CAND", vorgestern))

        with caplog.at_level("INFO"):
            summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert summary.outcomes == ()
        assert summary.errors == ()
        assert not errors_repo.added
        assert summary.run.number_of_stocks == 0
        # Keine neue Analysezeile -- die Sperre verlaengert sich nicht.
        assert len(results_repo.added) == 1
        # Kein Abruf beim Anbieter: komplett uebersprungen.
        assert earnings_provider.calls == []
        assert "Wiederholsperre: CAND wird uebersprungen" in caplog.text

    def test_der_lauf_desselben_tages_sperrt_nicht(self) -> None:
        """Der Absturz-Fall: Ein abgebrochener Lauf hat Zeilen persistiert,
        der Dispatcher wiederholt am selben Tag -- der Wiederholungslauf
        muss dieselben Kandidaten erneut vollstaendig rechnen, sonst fehlten
        sie dem angenommenen Lauf des Tages fuer sieben Tage."""
        use_case, _, _, results_repo, _ = _build_use_case(
            self._provider(), repeat_suppression=self._SPERRE
        )

        erste = use_case.execute()
        zweite = use_case.execute()

        assert len(erste.outcomes) == 1
        assert len(zweite.outcomes) == 1
        assert len(results_repo.added) == 2

    def test_eine_sieben_tage_alte_analyse_sperrt_nicht_mehr(self) -> None:
        """Tag 0 analysiert, Tag 7 wieder dran -- die Kalendergrenze haengt
        nicht am Minuten-Jitter des Schedulers."""
        stock_alt, stock_neu = make_stock("ALT"), make_stock("NEU")
        provider = FakeMarketDataProvider(
            stocks=(stock_alt, stock_neu),
            series_by_symbol={
                "ALT": make_series(_SERIES_LENGTH, candidate=True),
                "NEU": make_series(_SERIES_LENGTH, candidate=True),
            },
        )
        use_case, _, _, results_repo, _ = _build_use_case(
            provider, repeat_suppression=self._SPERRE
        )
        jetzt = datetime.now(UTC)
        results_repo.added.append(self._fruehere_analyse("ALT", jetzt - timedelta(days=7)))
        results_repo.added.append(self._fruehere_analyse("NEU", jetzt - timedelta(days=2)))

        summary = use_case.execute()

        assert [o.stock.symbol for o in summary.outcomes] == ["ALT"]
        assert summary.run.number_of_stocks == 1

    def test_nur_volle_analysen_sperren(self) -> None:
        use_case, _, _, results_repo, _ = _build_use_case(
            self._provider(), repeat_suppression=self._SPERRE
        )
        kein_kandidat = StockScreeningOutcome(
            analysis_run_id=uuid.uuid4(),
            stock=make_stock("CAND"),
            result=ScreeningResult(status=ScreeningStatus.NOT_CANDIDATE),
            decision_candle_index=0,
            evaluated_at=datetime.now(UTC) - timedelta(days=2),
            signal_rule_version=SIGNAL_RULE_VERSION,
        )
        results_repo.added.append(kein_kandidat)

        summary = use_case.execute()

        assert len(summary.outcomes) == 1

    def test_fenster_null_schaltet_die_sperre_ab(self) -> None:
        use_case, _, _, results_repo, _ = _build_use_case(
            self._provider(), repeat_suppression=RepeatSuppressionParameters(window_days=0)
        )
        results_repo.added.append(
            self._fruehere_analyse("CAND", datetime.now(UTC) - timedelta(days=2))
        )

        summary = use_case.execute()

        assert len(summary.outcomes) == 1

    def test_ohne_parameter_bleibt_das_verhalten_von_heute(self) -> None:
        use_case, _, _, results_repo, _ = _build_use_case(self._provider())
        results_repo.added.append(
            self._fruehere_analyse("CAND", datetime.now(UTC) - timedelta(days=2))
        )

        summary = use_case.execute()

        assert len(summary.outcomes) == 1


class TestEarningsFilter:
    def test_laeuft_nur_fuer_kandidaten(self) -> None:
        stock_a, stock_b = make_stock("CAND"), make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock_a, stock_b),
            series_by_symbol={
                "CAND": make_series(_SERIES_LENGTH, candidate=True),
                "NOCAND": make_series(_SERIES_LENGTH, candidate=False),
            },
        )
        earnings_provider = FakeEarningsProvider()
        use_case, *_ = _build_use_case(provider, earnings_provider)

        summary = use_case.execute()

        assert earnings_provider.calls == ["CAND"]
        by_symbol = {o.stock.symbol: o for o in summary.outcomes}
        assert by_symbol["CAND"].earnings is not None
        assert by_symbol["NOCAND"].earnings is None

    def test_provider_ohne_abdeckung_ergibt_unknown(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        use_case, *_ = _build_use_case(provider, FakeEarningsProvider())

        summary = use_case.execute()

        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.status is EarningsFilterStatus.UNKNOWN
        assert earnings.reason == "no_coverage"

    def test_providerausfall_ergibt_unknown_und_bleibt_kein_processing_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(error_symbols=frozenset({"CAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(provider, earnings_provider)

        with caplog.at_level("WARNING"):
            summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not summary.errors
        assert not errors_repo.added
        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.status is EarningsFilterStatus.UNKNOWN
        assert earnings.reason == "provider_error"
        # Der Ausfall war bislang stumm -- im Log war provider_error nicht
        # von no_coverage zu unterscheiden. Jetzt steht er mit Symbol drin.
        assert "Earnings-Termin fuer CAND nicht verfuegbar" in caplog.text

    def test_unplausibler_termin_ergibt_unknown_und_bleibt_kein_processing_error(self) -> None:
        """Der Anbieter ist erreichbar, seine Antwort aber nicht plausibel

        (Termin vor der Entscheidungskerze) -- das darf die Aktie nicht in
        StockProcessingError verschieben, sondern nur den Earnings-Status auf
        UNKNOWN setzen (ADR 0017: Datenprobleme der Quelle sind kein
        Laufabbruch)."""
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        # Die Entscheidungskerze der Fixture-Serie liegt am 2024-01-03; ein
        # Termin davor ist fuer evaluate_earnings_filter unplausibel.
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={
                "CAND": NextEarningsDate(
                    date=date(2024, 1, 1), source="fake", retrieved_at=datetime.now(UTC)
                )
            }
        )
        use_case, _, _, _, errors_repo = _build_use_case(provider, earnings_provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not summary.errors
        assert not errors_repo.added
        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.status is EarningsFilterStatus.UNKNOWN
        assert earnings.reason == "invalid_data"


class TestFundamentaldatenImTageslauf:
    """ADR 0035 -- Umfang, Kurs und Entkopplung."""

    def _kandidat(self) -> FakeMarketDataProvider:
        stock = make_stock("CAND")
        return FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )

    def test_laufen_fuer_kandidaten(self) -> None:
        use_case, *_ = _build_use_case(self._kandidat())

        summary = use_case.execute()

        fundamentals = summary.outcomes[0].fundamentals
        assert fundamentals is not None
        assert fundamentals.status is FundamentalStatus.COMPLETED

    def test_laufen_nicht_fuer_nicht_kandidaten(self) -> None:
        """Ein Abruf sind rund 4 MB. Ueber die volle Watchliste taeglich
        waeren das 800 MB fuer Zahlen, die sich vierteljaehrlich aendern
        (ADR 0035, Entscheidung 1)."""
        stock = make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        fundamental_provider = FakeFundamentalDataProvider()
        use_case, *_ = _build_use_case(provider, fundamental_provider=fundamental_provider)

        summary = use_case.execute()

        assert summary.outcomes[0].fundamentals is None
        assert fundamental_provider.calls == []

    def test_der_kurs_ist_der_schluss_der_letzten_abgeschlossenen_kerze(self) -> None:
        """Genau der Kurs, auf dem Screening und Chartauswertung stehen --
        keine laufende Kerze und keine zweite Quelle (ADR 0035,
        Entscheidung 2)."""
        provider = self._kandidat()
        reihe = provider.get_candle_series(make_stock("CAND"))
        erwartet = reihe.candle(len(reihe) - 1).close
        fundamental_provider = FakeFundamentalDataProvider()
        use_case, *_ = _build_use_case(provider, fundamental_provider=fundamental_provider)

        use_case.execute()

        assert fundamental_provider.calls == [("CAND", erwartet)]

    def test_der_verwendete_kurs_steht_am_ergebnis(self) -> None:
        """Ohne ihn liesse sich ein Kurs-Gewinn-Verhaeltnis spaeter nicht
        nachrechnen, und die Kennzahl waere eine Behauptung."""
        use_case, *_ = _build_use_case(self._kandidat())

        summary = use_case.execute()

        fundamentals = summary.outcomes[0].fundamentals
        assert fundamentals is not None
        assert fundamentals.price_used is not None

    def test_ein_ausfall_kostet_nur_die_kennzahlen(self) -> None:
        """Ein nicht erreichbares EDGAR ist ein normaler Betriebszustand.

        Wuerde die Ausnahme in den umgebenden Fehlerisolations-Block laufen,
        verloere die Aktie ihr ganzes Ergebnis -- Screening, Chartauswertung
        und Earnings-Filter inklusive (ADR 0035, Entscheidung 3).
        """
        fundamental_provider = FakeFundamentalDataProvider(error_symbols=frozenset({"CAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), fundamental_provider=fundamental_provider
        )

        summary = use_case.execute()

        assert summary.errors == ()
        assert errors_repo.added == []
        ergebnis = summary.outcomes[0]
        assert ergebnis.fundamentals is None
        assert ergebnis.technical is not None
        assert ergebnis.earnings is not None

    def test_ein_vertragsbruch_bleibt_ein_fehler(self) -> None:
        """Nur die Vertragsausnahme wird abgefangen. Eine rohe RuntimeError
        ist ein Programmfehler und soll als solcher sichtbar werden, statt
        als stille Luecke in den Kennzahlen zu enden."""
        fundamental_provider = FakeFundamentalDataProvider(crash_symbols=frozenset({"CAND"}))
        use_case, *_ = _build_use_case(
            self._kandidat(), fundamental_provider=fundamental_provider
        )

        summary = use_case.execute()

        assert summary.outcomes == ()
        assert len(summary.errors) == 1


class TestAnalystenempfehlungenImTageslauf:
    """ADR 0043 -- Umfang, Entkopplung und Fehlerisolation."""

    def _kandidat(self) -> FakeMarketDataProvider:
        stock = make_stock("FIXCAND")
        return FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"FIXCAND": make_series(_SERIES_LENGTH, candidate=True)},
        )

    def test_laufen_fuer_kandidaten(self) -> None:
        ratings = FakeAnalystRecommendationsProvider()
        use_case, _, _, _, _ = _build_use_case(self._kandidat(), ratings_provider=ratings)

        summary = use_case.execute()

        assert ratings.calls == ["FIXCAND"]
        empfehlungen = summary.outcomes[0].analysts
        assert empfehlungen is not None
        assert empfehlungen.status is AnalystRecommendationStatus.COMPLETED
        assert empfehlungen.periods

    def test_wer_kein_kandidat_ist_wird_nicht_abgefragt(self) -> None:
        """Ein Abruf je Watchlist-Titel statt je Kandidat waere bei 190 Aktien
        ein Vielfaches der Anfragen -- fuer eine Angabe, die nur Kandidaten
        betrifft."""
        stock = make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        ratings = FakeAnalystRecommendationsProvider()
        use_case, *_ = _build_use_case(provider, ratings_provider=ratings)

        summary = use_case.execute()

        assert ratings.calls == []
        assert summary.outcomes[0].analysts is None

    def test_ein_ausfall_kostet_nur_punkt_neun(self) -> None:
        """Muster ``_evaluate_fundamentals``: Der Ausfall darf nicht die
        ganze Aktie in einen StockProcessingError verschieben."""
        ratings = FakeAnalystRecommendationsProvider(error_symbols=frozenset({"FIXCAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), ratings_provider=ratings
        )

        summary = use_case.execute()

        assert summary.errors == ()
        assert errors_repo.added == []
        ergebnis = summary.outcomes[0]
        assert ergebnis.technical is not None
        assert ergebnis.earnings is not None
        empfehlungen = ergebnis.analysts
        # **Nicht** None: "nicht abgefragt" und "abgefragt, keine Antwort"
        # sind verschiedene Aussagen (ADR 0043).
        assert empfehlungen is not None
        assert empfehlungen.status is AnalystRecommendationStatus.UNAVAILABLE
        assert empfehlungen.reason == "provider_error"

    def test_eine_unlesbare_antwort_bekommt_einen_eigenen_grund(self) -> None:
        """"Nicht erreicht" und "erreicht, aber unlesbar" sind verschiedene
        Aussagen ueber die Datenlage. Der Earnings-Filter unterscheidet sie
        seit ADR 0017; ohne diese Unterscheidung entstuende der dokumentierte
        Grund ``invalid_data`` nie."""
        ratings = FakeAnalystRecommendationsProvider(format_symbols=frozenset({"FIXCAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), ratings_provider=ratings
        )

        summary = use_case.execute()

        assert summary.errors == ()
        assert errors_repo.added == []
        empfehlungen = summary.outcomes[0].analysts
        assert empfehlungen is not None
        assert empfehlungen.status is AnalystRecommendationStatus.UNAVAILABLE
        assert empfehlungen.reason == "invalid_data"

    def test_ein_vertragsbruch_bleibt_ein_fehler(self) -> None:
        """Nur die Vertragsausnahme wird abgefangen. Eine rohe RuntimeError
        ist ein Programmfehler und soll sichtbar werden."""
        ratings = FakeAnalystRecommendationsProvider(crash_symbols=frozenset({"FIXCAND"}))
        use_case, *_ = _build_use_case(self._kandidat(), ratings_provider=ratings)

        summary = use_case.execute()

        assert summary.outcomes == ()
        assert len(summary.errors) == 1

    def test_sie_haengen_nicht_am_earnings_filter(self) -> None:
        """Anders als die Recherche laufen sie auch bei einem Kandidaten mit
        nahem oder unbekanntem Berichtstermin (CLAUDE.md: Analysemodule sind
        entkoppelt)."""
        earnings = FakeEarningsProvider(error_symbols=frozenset({"FIXCAND"}))
        ratings = FakeAnalystRecommendationsProvider()
        use_case, *_ = _build_use_case(
            self._kandidat(), earnings_provider=earnings, ratings_provider=ratings
        )

        summary = use_case.execute()

        assert ratings.calls == ["FIXCAND"]
        ergebnis = summary.outcomes[0]
        assert ergebnis.earnings is not None
        assert ergebnis.earnings.status is EarningsFilterStatus.UNKNOWN
        assert ergebnis.analysts is not None
        assert ergebnis.analysts.status is AnalystRecommendationStatus.COMPLETED


class TestOptionsanalyseImTageslauf:
    """ADR 0048 -- Umfang, die beiden Eingaben und die Fehlerisolation.

    Der Anwendungsfall ist die einzige Stelle, an der Kurs, Zonen und
    Berichtstermin zusammenkommen. Ob die Optionsanalyse selbst richtig
    rechnet, steht in ``tests/unit/domain/options``; hier zaehlt nur, **womit**
    sie gerufen wird und was ihr Ausfall kostet.
    """

    def _kandidat(self) -> FakeMarketDataProvider:
        stock = make_stock("FIXCAND")
        return FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"FIXCAND": make_series(_SERIES_LENGTH, candidate=True)},
        )

    def _kandidat_mit_zonen(self) -> FakeMarketDataProvider:
        """Wie ``_kandidat``, aber mit einem Saegezahn statt einer Geraden.

        Die flache Reihe des Standard-Doppels ergibt nie einen Wendepunkt und
        damit nie eine Zone -- an ihr liesse sich die Weitergabe nicht
        pruefen. Die Indikatoren bleiben unangetastet: Zonen entstehen aus
        Preisen, Signale aus Indikatoren, und beides ist unabhaengig.
        """
        basis = make_series(_SERIES_LENGTH, candidate=True)
        muster = (100.0, 101.0, 102.0, 103.0, 104.0, 103.0, 102.0, 101.0)
        kerzen = tuple(
            replace(kerze, open=preis, high=preis, low=preis, close=preis)
            for kerze, preis in zip(basis.candles, cycle(muster), strict=False)
        )
        return FakeMarketDataProvider(
            stocks=(make_stock("FIXCAND"),),
            series_by_symbol={"FIXCAND": replace(basis, candles=kerzen)},
        )

    def test_laeuft_fuer_kandidaten(self) -> None:
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(self._kandidat(), options_provider=optionen)

        summary = use_case.execute()

        assert [aufruf[0] for aufruf in optionen.calls] == ["FIXCAND"]
        analyse = summary.outcomes[0].options
        assert analyse is not None
        assert analyse.status is OptionsStatus.COMPLETED
        assert analyse.strategies

    def test_wer_kein_kandidat_ist_wird_nicht_abgefragt(self) -> None:
        """Jede Kette kostet Marktdatenanfragen, und Put-Vorschlaege betreffen
        nur Kandidaten (ADR 0048, Festlegung 2)."""
        stock = make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(provider, options_provider=optionen)

        summary = use_case.execute()

        assert optionen.calls == []
        assert summary.outcomes[0].options is None

    def test_der_kurs_ist_der_schluss_der_letzten_abgeschlossenen_kerze(self) -> None:
        """Derselbe Kurs, auf dem Screening und Chartauswertung stehen. Die
        Optionsanalyse beschafft keinen eigenen -- ohne ihn gaebe es kein
        Strike-Band, und eine zweite Quelle ergaebe ein zweites."""
        provider = self._kandidat()
        reihe = provider.get_candle_series(make_stock("FIXCAND"))
        letzte = reihe.candle(len(reihe) - 1)
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(provider, options_provider=optionen)

        use_case.execute()

        (symbol, kurs, stichtag, _, _) = optionen.calls[0]
        assert (symbol, kurs) == ("FIXCAND", letzte.close)
        assert stichtag == letzte.timestamp.date()

    def test_die_zonen_kommen_aus_der_chartauswertung(self) -> None:
        """Die erste gerichtete Kopplung (CLAUDE.md): Die Optionsanalyse
        leitet keine eigenen Zonen ab, sie bekommt die deterministisch
        ermittelten gereicht."""
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(
            self._kandidat_mit_zonen(), options_provider=optionen
        )

        summary = use_case.execute()

        technisch = summary.outcomes[0].technical
        assert technisch is not None
        assert technisch.zones
        assert optionen.calls[0][3] == len(technisch.zones)

    def test_der_berichtstermin_kommt_aus_dem_earnings_filter(self) -> None:
        """Die dritte gerichtete Kopplung (ADR 0048, Festlegung 4): Die
        Optionsanalyse ermittelt keinen Termin selbst."""
        termin = date(2026, 10, 20)
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={
                "FIXCAND": NextEarningsDate(
                    date=termin, source="fake", retrieved_at=datetime.now(UTC)
                )
            }
        )
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(
            self._kandidat(),
            earnings_provider=earnings_provider,
            options_provider=optionen,
        )

        summary = use_case.execute()

        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.next_earnings_date == termin
        assert optionen.calls[0][4] == termin

    def test_ein_unbekannter_berichtstermin_haelt_nichts_auf(self) -> None:
        """"Unbekannt" ist kein belegter Nichttermin -- er darf deshalb auch
        nicht ausschliessen. Ohne Termin entstehen die Vorschlaege
        vollstaendig (CLAUDE.md, dritte Kopplung, Bedingung 2)."""
        earnings = FakeEarningsProvider(error_symbols=frozenset({"FIXCAND"}))
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(
            self._kandidat(), earnings_provider=earnings, options_provider=optionen
        )

        summary = use_case.execute()

        ergebnis = summary.outcomes[0]
        assert ergebnis.earnings is not None
        assert ergebnis.earnings.status is EarningsFilterStatus.UNKNOWN
        assert optionen.calls[0][4] is None
        analyse = ergebnis.options
        assert analyse is not None
        assert analyse.status is OptionsStatus.COMPLETED

    def test_ein_ausfall_kostet_nur_punkt_dreizehn(self) -> None:
        """Muster ``_evaluate_fundamentals``: Eine nicht angemeldete TWS ist
        ein normaler Betriebszustand (ADR 0014, E2) und darf nicht die ganze
        Aktie in einen StockProcessingError verschieben."""
        optionen = FakeOptionsDataProvider(error_symbols=frozenset({"FIXCAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), options_provider=optionen
        )

        summary = use_case.execute()

        assert summary.errors == ()
        assert errors_repo.added == []
        ergebnis = summary.outcomes[0]
        assert ergebnis.options is None
        # Alles andere bleibt vollstaendig -- die Analysemodule sind entkoppelt.
        assert ergebnis.technical is not None
        assert ergebnis.earnings is not None
        assert ergebnis.fundamentals is not None

    def test_ein_vertragsbruch_bleibt_ein_fehler(self) -> None:
        """Nur die Vertragsausnahme wird gefangen. Eine rohe RuntimeError ist
        ein Programmfehler und soll sichtbar werden."""
        optionen = FakeOptionsDataProvider(crash_symbols=frozenset({"FIXCAND"}))
        use_case, *_ = _build_use_case(self._kandidat(), options_provider=optionen)

        summary = use_case.execute()

        assert summary.outcomes == ()
        assert len(summary.errors) == 1


class TestTechnischeChartauswertung:
    """Doc 10, Paragraph 6.8 -- und vor allem die Entkopplung aus CLAUDE.md:
    Faellt Research oder der Earnings-Anbieter aus, bleibt die technische
    Analyse vollstaendig."""

    def test_laeuft_fuer_kandidaten(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        technical = summary.outcomes[0].technical
        assert technical is not None
        assert technical.status is TechnicalStatus.COMPLETED

    def test_laeuft_nicht_fuer_nicht_kandidaten(self) -> None:
        stock = make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.outcomes[0].technical is None

    def test_ausfall_des_earnings_anbieters_laesst_sie_vollstaendig(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(error_symbols=frozenset({"CAND"}))
        use_case, *_ = _build_use_case(provider, earnings_provider)

        summary = use_case.execute()

        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.status is EarningsFilterStatus.UNKNOWN
        technical = summary.outcomes[0].technical
        assert technical is not None
        assert technical.status is TechnicalStatus.COMPLETED

    def test_ausfall_des_research_anbieters_laesst_sie_vollstaendig(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={
                "CAND": NextEarningsDate(
                    date=date(2024, 3, 1), source="fake", retrieved_at=datetime.now(UTC)
                )
            }
        )
        research_provider = FakeResearchProvider(error_symbols=frozenset({"CAND"}))
        use_case, *_ = _build_use_case(provider, earnings_provider, research_provider)

        summary = use_case.execute()

        research = summary.outcomes[0].research
        assert research is not None
        assert research.status is ResearchStatus.UNAVAILABLE
        technical = summary.outcomes[0].technical
        assert technical is not None
        assert technical.status is TechnicalStatus.COMPLETED

    def test_zu_kurze_historie_ist_kein_verarbeitungsfehler(self) -> None:
        """Sie ergibt ein Ergebnis mit ``INSUFFICIENT_DATA`` -- die Aktie
        bleibt ein normales Screening-Ergebnis, statt ganz zu verschwinden."""
        stock = make_stock("SHORT")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"SHORT": make_series(_SERIES_LENGTH, candidate=True)}
        )
        # Fenster groesser als die Testreihe -- der Fall einer Aktie, die
        # erst seit Kurzem gehandelt wird.
        use_case, _, _, _, errors_repo = _build_use_case(
            provider,
            technical_params=TechnicalAnalysisParameters(extremes_lookback=40, history_candles=250),
        )

        summary = use_case.execute()

        technical = summary.outcomes[0].technical
        assert technical is not None
        assert technical.status is TechnicalStatus.INSUFFICIENT_DATA
        assert technical.reason == "too_few_candles"
        assert errors_repo.added == []


class TestKiEinordnung:
    """Der Technical Agent im Lauf (ADR 0026).

    Der wichtigste Test dieser Klasse ist die Entkopplung: Anders als
    Research laeuft die Einordnung fuer **jeden** Kandidaten mit auswertbarer
    Chartlage, auch wenn der Earnings-Filter ausgeschlagen hat.
    """

    @staticmethod
    def _kandidat() -> FakeMarketDataProvider:
        return FakeMarketDataProvider(
            stocks=(make_stock("CAND"),),
            series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)},
        )

    def test_laeuft_fuer_kandidaten(self) -> None:
        interpreter = FakeTechnicalInterpreter()
        use_case, *_ = _build_use_case(self._kandidat(), technical_interpreter=interpreter)

        summary = use_case.execute()

        assert interpreter.calls == ["CAND"]
        assessment = summary.outcomes[0].technical_assessment
        assert assessment is not None
        assert assessment.status is TechnicalAssessmentStatus.COMPLETED

    def test_laeuft_nicht_fuer_nicht_kandidaten(self) -> None:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("NOCAND"),),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        interpreter = FakeTechnicalInterpreter()
        use_case, *_ = _build_use_case(provider, technical_interpreter=interpreter)

        summary = use_case.execute()

        assert interpreter.calls == []
        assert summary.outcomes[0].technical_assessment is None

    def test_laeuft_auch_ohne_earnings_freigabe(self) -> None:
        """Die Entkopplung aus CLAUDE.md, festgenagelt: Der Earnings-Anbieter
        faellt aus, Research unterbleibt deshalb -- die Einordnung der
        Chartlage laeuft trotzdem. Gerade bei einem Kandidaten mit
        Earnings-Risiko ist sie interessant."""
        earnings_provider = FakeEarningsProvider(error_symbols=frozenset({"CAND"}))
        research_provider = FakeResearchProvider()
        interpreter = FakeTechnicalInterpreter()
        use_case, *_ = _build_use_case(
            self._kandidat(),
            earnings_provider,
            research_provider,
            technical_interpreter=interpreter,
        )

        summary = use_case.execute()

        assert research_provider.calls == []
        assert interpreter.calls == ["CAND"]
        assessment = summary.outcomes[0].technical_assessment
        assert assessment is not None
        assert assessment.status is TechnicalAssessmentStatus.COMPLETED

    def test_ein_anbieterausfall_bleibt_ohne_folgen_fuer_den_lauf(self) -> None:
        interpreter = FakeTechnicalInterpreter(error_symbols=frozenset({"CAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), technical_interpreter=interpreter
        )

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not errors_repo.added
        assessment = summary.outcomes[0].technical_assessment
        assert assessment is not None
        assert assessment.status is TechnicalAssessmentStatus.UNAVAILABLE
        assert assessment.reason == "provider_error"

    def test_ein_vertragsbruch_bleibt_ebenfalls_ohne_folgen(self) -> None:
        """Ein Anbieter, der eine rohe Ausnahme wirft, darf das fertige
        Screening-Ergebnis nicht mitreissen (ADR 0023, derselbe Befund beim
        Research Agent)."""
        interpreter = FakeTechnicalInterpreter(crash_symbols=frozenset({"CAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            self._kandidat(), technical_interpreter=interpreter
        )

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not errors_repo.added
        assessment = summary.outcomes[0].technical_assessment
        assert assessment is not None
        assert assessment.status is TechnicalAssessmentStatus.UNAVAILABLE
        assert assessment.reason == "provider_contract_violation"

    def test_der_deterministische_snapshot_bleibt_bei_einem_ausfall_vollstaendig(self) -> None:
        interpreter = FakeTechnicalInterpreter(error_symbols=frozenset({"CAND"}))
        use_case, *_ = _build_use_case(self._kandidat(), technical_interpreter=interpreter)

        summary = use_case.execute()

        technical = summary.outcomes[0].technical
        assert technical is not None
        assert technical.status is TechnicalStatus.COMPLETED
        assert technical.close is not None

    def test_beide_agenten_laufen_fuer_dieselbe_aktie(self) -> None:
        """Mit Earnings-Freigabe laufen beide -- sie teilen sich denselben
        Pool und stehen sich nicht im Weg."""
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={
                "CAND": NextEarningsDate(
                    date=date(2024, 3, 1), source="fake", retrieved_at=datetime.now(UTC)
                )
            }
        )
        research_provider = FakeResearchProvider()
        interpreter = FakeTechnicalInterpreter()
        use_case, *_ = _build_use_case(
            self._kandidat(),
            earnings_provider,
            research_provider=research_provider,
            technical_interpreter=interpreter,
        )

        summary = use_case.execute()

        assert research_provider.calls == ["CAND"]
        assert interpreter.calls == ["CAND"]
        assert summary.outcomes[0].research is not None
        assert summary.outcomes[0].technical_assessment is not None

    def test_bei_mehreren_aktien_landet_jedes_ergebnis_beim_richtigen_symbol(self) -> None:
        """Der eigentliche Test der nebenlaeufigen Phase.

        Mit nur einer Aktie laeuft die Zuordnung Future -> Auftrag faktisch
        sequentiell und beweist nichts. Hier scheitern zwei von vier Aktien
        auf verschiedene Weise -- wenn die Zuordnung rutscht, bekommt der
        falsche Titel den Ausfall.
        """
        symbole = ["AAA", "BBB", "CCC", "DDD"]
        provider = FakeMarketDataProvider(
            stocks=tuple(make_stock(name) for name in symbole),
            series_by_symbol={
                name: make_series(_SERIES_LENGTH, candidate=True) for name in symbole
            },
        )
        interpreter = FakeTechnicalInterpreter(
            error_symbols=frozenset({"BBB"}), crash_symbols=frozenset({"CCC"})
        )
        use_case, *_ = _build_use_case(provider, technical_interpreter=interpreter)

        summary = use_case.execute()

        # Aus Arbeitsthreads gefuellt -- die Reihenfolge ist nicht zugesichert.
        assert set(interpreter.calls) == set(symbole)
        nach_symbol = {o.stock.symbol: o.technical_assessment for o in summary.outcomes}
        assert nach_symbol["AAA"] is not None
        assert nach_symbol["AAA"].status is TechnicalAssessmentStatus.COMPLETED
        assert nach_symbol["DDD"] is not None
        assert nach_symbol["DDD"].status is TechnicalAssessmentStatus.COMPLETED
        assert nach_symbol["BBB"] is not None
        assert nach_symbol["BBB"].reason == "provider_error"
        assert nach_symbol["CCC"] is not None
        assert nach_symbol["CCC"].reason == "provider_contract_violation"


class TestResearch:
    _EARNINGS_CLEAR = NextEarningsDate(
        date=date(2024, 3, 1), source="fake", retrieved_at=datetime.now(UTC)
    )
    """Weit genug in der Zukunft, um bei configured_exclusion_candles=20
    EARNINGS_CLEAR zu ergeben."""

    def test_laeuft_nur_wenn_earnings_clear_ist(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(next_by_symbol={"CAND": self._EARNINGS_CLEAR})
        research_provider = FakeResearchProvider()
        use_case, *_ = _build_use_case(provider, earnings_provider, research_provider)

        summary = use_case.execute()

        earnings = summary.outcomes[0].earnings
        assert earnings is not None
        assert earnings.status is EarningsFilterStatus.EARNINGS_CLEAR
        assert research_provider.calls == ["CAND"]
        research = summary.outcomes[0].research
        assert research is not None
        assert research.status is ResearchStatus.COMPLETED

    def test_laeuft_nicht_wenn_earnings_nicht_clear_ist(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        research_provider = FakeResearchProvider()
        # Standard-FakeEarningsProvider() -> keine Abdeckung -> UNKNOWN.
        use_case, *_ = _build_use_case(provider, FakeEarningsProvider(), research_provider)

        summary = use_case.execute()

        assert research_provider.calls == []
        assert summary.outcomes[0].research is None

    def test_laeuft_nicht_fuer_nicht_kandidaten(self) -> None:
        stock = make_stock("NOCAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"NOCAND": make_series(_SERIES_LENGTH, candidate=False)},
        )
        research_provider = FakeResearchProvider()
        use_case, *_ = _build_use_case(provider, FakeEarningsProvider(), research_provider)

        use_case.execute()

        assert research_provider.calls == []

    def test_providerausfall_ergibt_unavailable_und_bleibt_kein_processing_error(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(next_by_symbol={"CAND": self._EARNINGS_CLEAR})
        research_provider = FakeResearchProvider(error_symbols=frozenset({"CAND"}))
        use_case, _, _, _, errors_repo = _build_use_case(
            provider, earnings_provider, research_provider
        )

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not summary.errors
        assert not errors_repo.added
        research = summary.outcomes[0].research
        assert research is not None
        assert research.status is ResearchStatus.UNAVAILABLE
        assert research.reason == "provider_error"

    def test_roher_anbieterfehler_kostet_nicht_das_screening_ergebnis(self) -> None:
        """CLAUDE.md: "Faellt Research aus, bleiben technische Analyse und
        Backtesting vollstaendig." Ein Anbieter, der entgegen seinem Vertrag
        eine rohe Ausnahme wirft, darf das fertig berechnete, deterministische
        Screening-Ergebnis nicht mitreissen."""
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,), series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)}
        )
        earnings_provider = FakeEarningsProvider(next_by_symbol={"CAND": self._EARNINGS_CLEAR})
        research_provider = FakeResearchProvider(crash_symbols=frozenset({"CAND"}))
        use_case, _, _, results_repo, errors_repo = _build_use_case(
            provider, earnings_provider, research_provider
        )

        summary = use_case.execute()

        assert summary.run.status == RunStatus.COMPLETED
        assert not summary.errors
        assert not errors_repo.added
        # Entscheidend: Das Screening-Ergebnis ist da, nicht verworfen.
        assert len(results_repo.added) == 1
        assert summary.run.candidates_found == 1
        research = summary.outcomes[0].research
        assert research is not None
        assert research.status is ResearchStatus.UNAVAILABLE
        assert research.reason == "provider_contract_violation"

    def test_gemischter_ausgang_ordnet_die_berichte_richtig_zu(self) -> None:
        """Scheitert eine von mehreren nebenlaeufigen Recherchen, muessen die
        uebrigen trotzdem ihren eigenen Bericht behalten."""
        stocks = tuple(make_stock(symbol) for symbol in ("AAA", "BBB", "CCC"))
        provider = FakeMarketDataProvider(
            stocks=stocks,
            series_by_symbol={
                s.symbol: make_series(_SERIES_LENGTH, candidate=True) for s in stocks
            },
        )
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={s.symbol: self._EARNINGS_CLEAR for s in stocks}
        )
        research_provider = FakeResearchProvider(
            error_symbols=frozenset({"BBB"}), crash_symbols=frozenset({"CCC"})
        )
        use_case, *_ = _build_use_case(provider, earnings_provider, research_provider)

        summary = use_case.execute()

        assert [o.stock.symbol for o in summary.outcomes] == ["AAA", "BBB", "CCC"]
        berichte = {o.stock.symbol: o.research for o in summary.outcomes}
        assert berichte["AAA"] is not None
        assert berichte["AAA"].summary == "Fake-Recherche fuer AAA"
        assert berichte["BBB"] is not None
        assert berichte["BBB"].reason == "provider_error"
        assert berichte["CCC"] is not None
        assert berichte["CCC"].reason == "provider_contract_violation"

    def test_mehrere_kandidaten_werden_nebenlaeufig_recherchiert_ohne_verwechslung(self) -> None:
        """Die Research-Aufrufe je Aktie laufen nebenlaeufig (siehe
        ``RunAnalysisUseCase._run_agents_concurrently``) -- trotzdem muss
        jede Aktie exakt ihren eigenen Bericht bekommen, und die
        Ausgabereihenfolge bleibt die urspruengliche Aktienreihenfolge."""
        stocks = tuple(make_stock(symbol) for symbol in ("AAA", "BBB", "CCC", "DDD"))
        provider = FakeMarketDataProvider(
            stocks=stocks,
            series_by_symbol={
                s.symbol: make_series(_SERIES_LENGTH, candidate=True) for s in stocks
            },
        )
        earnings_provider = FakeEarningsProvider(
            next_by_symbol={s.symbol: self._EARNINGS_CLEAR for s in stocks}
        )
        research_provider = FakeResearchProvider()
        use_case, *_ = _build_use_case(provider, earnings_provider, research_provider)

        summary = use_case.execute()

        assert [o.stock.symbol for o in summary.outcomes] == ["AAA", "BBB", "CCC", "DDD"]
        assert set(research_provider.calls) == {"AAA", "BBB", "CCC", "DDD"}
        for outcome in summary.outcomes:
            assert outcome.research is not None
            assert outcome.research.summary == f"Fake-Recherche fuer {outcome.stock.symbol}"


class TestScoringImTageslauf:
    """ADR 0041, ADR 0045: Beide Scores entstehen im Lauf, nach den Agenten
    und vor der Persistenz -- rein rechnerisch, ohne Netz."""

    def test_ein_kandidat_bekommt_beide_scores(self) -> None:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("CAND"),),
            series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(provider)

        (outcome,) = use_case.execute().outcomes

        assert outcome.swing_score is not None
        assert outcome.investment_score is not None
        assert outcome.swing_score.kind is ScoreKind.SWING
        assert outcome.investment_score.kind is ScoreKind.LONG_TERM

    def test_wer_kein_kandidat_ist_bekommt_keine(self) -> None:
        """Ueber die uebrigen wird nicht berichtet -- ein Score fuer sie
        beantwortete eine Frage, die niemand gestellt hat."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("NIX"),),
            series_by_symbol={"NIX": make_series(_SERIES_LENGTH, candidate=False)},
        )
        use_case, *_ = _build_use_case(provider)

        (outcome,) = use_case.execute().outcomes

        assert outcome.swing_score is None
        assert outcome.investment_score is None

    def test_ohne_fundamentaldaten_entsteht_kein_investment_score_und_der_lauf_haelt(
        self,
    ) -> None:
        """Der Ausfall einer Quelle darf den Lauf nicht kosten: Es entsteht
        ein Ergebnis mit ``INSUFFICIENT_DATA``, kein Verarbeitungsfehler."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("CAND"),),
            series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider,
            fundamental_provider=FakeFundamentalDataProvider(error_symbols=frozenset({"CAND"})),
        )

        summary = use_case.execute()

        (outcome,) = summary.outcomes
        assert summary.errors == ()
        assert outcome.investment_score is not None
        assert outcome.investment_score.status is ScoreStatus.INSUFFICIENT_DATA
        assert outcome.investment_score.value is None


class TestBacktestImTageslauf:
    """ADR 0038: Die historische Signalstatistik entsteht je Kandidat im Lauf,
    auf derselben schon geladenen Kerzenserie."""

    def test_ein_kandidat_bekommt_eine_signalstatistik(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        (outcome,) = summary.outcomes
        assert outcome.backtest, "Der Kandidat hat keine Signalstatistik bekommen"
        assert all(r.stock_id == stock.id for r in outcome.backtest)
        assert all(r.signal_rule_version == outcome.signal_rule_version for r in outcome.backtest)

    def test_wer_kein_kandidat_ist_bekommt_keine(self) -> None:
        """Wie Chartauswertung und Fundamentaldaten: nur fuer Kandidaten. Ueber
        die volle Watchliste zu rechnen waere ein Vielfaches an Arbeit fuer
        Aktien, ueber die kein Bericht entsteht."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("NIX"),),
            series_by_symbol={"NIX": make_series(_SERIES_LENGTH, candidate=False)},
        )
        use_case, *_ = _build_use_case(provider)

        (outcome,) = use_case.execute().outcomes

        assert outcome.result.status == ScreeningStatus.NOT_CANDIDATE
        assert outcome.backtest == ()

    def test_die_statistik_wird_mit_der_lauf_id_gespeichert(self) -> None:
        stock = make_stock("CAND")
        provider = FakeMarketDataProvider(
            stocks=(stock,),
            series_by_symbol={"CAND": make_series(_SERIES_LENGTH, candidate=True)},
        )
        backtests = FakeBacktestResultRepository()
        stocks_repo = FakeStockRepository()
        bars_repo = InMemoryIntradayBarRepository()
        runs_repo = FakeAnalysisRunRepository()
        results_repo = FakeScreeningResultRepository()
        errors_repo = FakeProcessingErrorRepository()

        def uow_factory() -> FakeUnitOfWork:
            return FakeUnitOfWork(
                stocks_repo, bars_repo, runs_repo, results_repo, errors_repo, backtests
            )

        summary = RunAnalysisUseCase(
            provider,
            FakeEarningsProvider(),
            FakeResearchProvider(),
            FakeTechnicalInterpreter(),
            FakeFundamentalDataProvider(),
            FakeAnalystRecommendationsProvider(),
            FakeOptionsDataProvider(),
            uow_factory,
            _PARAMS,
            _EARNINGS_PARAMS,
            _TECHNICAL_PARAMS,
            _BACKTEST_PARAMS,
            _SCORING_PARAMS,
            min_turning_points=0,
        ).execute()

        assert backtests.added, "Nichts gespeichert"
        assert {lauf for _, lauf in backtests.added} == {summary.run.id}
        # Die Episoden hinter den Kennzahlen, mit derselben Lauf-Bindung
        # (ADR 0061). Ob es welche gibt, entscheidet die Serie; dass sie
        # ohne Lauf-ID gespeichert wuerden, darf sie nicht entscheiden.
        assert all(lauf == summary.run.id for _, lauf in backtests.episodes)
        assert {e.stock_id for e, _ in backtests.episodes} <= {stock.id}

    def test_ohne_historie_im_fenster_bleibt_die_statistik_leer_und_der_lauf_heil(self) -> None:
        """Der eine dokumentierte Ausfall: Im Betrachtungsfenster liegt keine
        Kerze. Er darf das Screening-Ergebnis nicht kosten -- der Bericht
        weist Punkt 5 dann als Luecke aus (ADR 0038, Entscheidung 2)."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("ALT"),),
            series_by_symbol={"ALT": make_series(_SERIES_LENGTH, candidate=True)},
        )
        # Nullstunden-Fenster: Die Kerzen von 2024 liegen ausserhalb, obwohl
        # sie da sind. Genau der Fall, den compute_backtest meldet.
        use_case, *_ = _build_use_case(
            provider,
            backtest_params=BacktestParameters(
                horizons=(2,),
                minimum_sample_size=1,
                normal_confidence_sample_size=2,
                history_years=0,
            ),
        )

        summary = use_case.execute()

        assert not summary.errors, "Der fehlende Backtest hat die Aktie gekostet"
        (outcome,) = summary.outcomes
        assert outcome.result.status == ScreeningStatus.CANDIDATE
        assert outcome.backtest == ()
        assert outcome.technical is not None, "Die uebrigen Module liefen nicht weiter"


class TestBerichtImTageslauf:
    """ADR 0039: Je Kandidat ein Bericht, im selben Lauf und derselben
    Transaktion wie das Screening-Ergebnis."""

    def _lauf(self, *, kandidat: bool) -> tuple[FakeStockReportRepository, object]:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("SYM"),),
            series_by_symbol={"SYM": make_series(_SERIES_LENGTH, candidate=kandidat)},
        )
        berichte = FakeStockReportRepository()
        stocks_repo = FakeStockRepository()
        bars_repo = InMemoryIntradayBarRepository()
        runs_repo = FakeAnalysisRunRepository()
        results_repo = FakeScreeningResultRepository()
        errors_repo = FakeProcessingErrorRepository()

        def uow_factory() -> FakeUnitOfWork:
            return FakeUnitOfWork(
                stocks_repo,
                bars_repo,
                runs_repo,
                results_repo,
                errors_repo,
                stock_reports=berichte,
            )

        summary = RunAnalysisUseCase(
            provider,
            FakeEarningsProvider(),
            FakeResearchProvider(),
            FakeTechnicalInterpreter(),
            FakeFundamentalDataProvider(),
            FakeAnalystRecommendationsProvider(),
            FakeOptionsDataProvider(),
            uow_factory,
            _PARAMS,
            _EARNINGS_PARAMS,
            _TECHNICAL_PARAMS,
            _BACKTEST_PARAMS,
            _SCORING_PARAMS,
            min_turning_points=0,
            app_version="9.9.9",
        ).execute()
        return berichte, summary

    def test_ein_kandidat_bekommt_einen_bericht(self) -> None:
        berichte, summary = self._lauf(kandidat=True)

        (bericht,) = berichte.added
        assert bericht.symbol == "SYM"
        assert bericht.analysis_run_id == summary.run.id  # type: ignore[attr-defined]
        assert bericht.app_version == "9.9.9"
        assert bericht.report_schema_version == REPORT_SCHEMA_VERSION

    def test_die_scores_stehen_im_bericht_mit_ihrer_version(self) -> None:
        """Punkte 14 und 15 (Doc 10, Paragraph 6.12) -- und die
        Berechnungsversion daneben, wie Paragraph 8 sie verlangt."""
        berichte, _ = self._lauf(kandidat=True)

        (bericht,) = berichte.added

        assert bericht.swing_score is not None
        assert bericht.investment_score is not None
        assert bericht.scoring_version == "swing-1.3+long_term-1.0"

    def test_wer_kein_kandidat_ist_bekommt_keinen(self) -> None:
        """Berichtet wird ueber Kandidaten. Ein Bericht ueber eine Aktie, die
        das Screening nicht bestanden hat, waere ein Dokument ohne Anlass."""
        berichte, _ = self._lauf(kandidat=False)

        assert berichte.added == []

    def test_der_bericht_fuehrt_die_teilergebnisse_des_laufs(self) -> None:
        berichte, _ = self._lauf(kandidat=True)

        (bericht,) = berichte.added
        assert bericht.signals, "die Signalereignisse fehlen im Bericht"
        assert bericht.technical is not None
        assert bericht.backtest, "die Signalstatistik fehlt im Bericht"
        assert bericht.gaps, "ein Bericht ohne jede Luecke ist hier unmoeglich"


class TestBerichtBleibtAbgeleitet:
    """Der Bericht fuehrt zusammen, was schon gerechnet ist. Scheitert das
    Zusammenfuehren, darf es das deterministische Ergebnis nicht kosten
    (CLAUDE.md: Analysemodule sind entkoppelt)."""

    def test_ein_unerzeugbarer_bericht_kostet_das_screening_ergebnis_nicht(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def kaputt(*args: object, **kwargs: object) -> None:
            raise TypeError("Kein Weg, Decimal als Bericht zu schreiben")

        monkeypatch.setattr(run_analysis, "build_report", kaputt)

        provider = FakeMarketDataProvider(
            stocks=(make_stock("SYM"),),
            series_by_symbol={"SYM": make_series(_SERIES_LENGTH, candidate=True)},
        )
        berichte = FakeStockReportRepository()
        stocks_repo = FakeStockRepository()
        bars_repo = InMemoryIntradayBarRepository()
        runs_repo = FakeAnalysisRunRepository()
        results_repo = FakeScreeningResultRepository()
        errors_repo = FakeProcessingErrorRepository()

        def uow_factory() -> FakeUnitOfWork:
            return FakeUnitOfWork(
                stocks_repo, bars_repo, runs_repo, results_repo, errors_repo,
                stock_reports=berichte,
            )

        summary = RunAnalysisUseCase(
            provider,
            FakeEarningsProvider(),
            FakeResearchProvider(),
            FakeTechnicalInterpreter(),
            FakeFundamentalDataProvider(),
            FakeAnalystRecommendationsProvider(),
            FakeOptionsDataProvider(),
            uow_factory,
            _PARAMS,
            _EARNINGS_PARAMS,
            _TECHNICAL_PARAMS,
            _BACKTEST_PARAMS,
            _SCORING_PARAMS,
            min_turning_points=0,
        ).execute()

        assert not summary.errors, "der Bericht hat die Aktie in einen Fehler verwandelt"
        (outcome,) = summary.outcomes
        assert outcome.result.status == ScreeningStatus.CANDIDATE
        assert outcome.technical is not None
        assert outcome.backtest, "die Signalstatistik ist mit verschwunden"
        assert berichte.added == [], "es sollte gar kein Bericht entstanden sein"


class TestErgebnismeldung:
    """ADR 0040: Die Kurzfassung geht nur raus, wenn ein Kanal hineingereicht
    wurde -- und ein unerreichbarer Kanal kostet den Lauf nicht."""

    class _Kanal:
        def __init__(self, fehler: Exception | None = None) -> None:
            self.gesendet: list[tuple[str, str]] = []
            self._fehler = fehler

        def send(self, subject: str, body: str) -> None:
            if self._fehler is not None:
                raise self._fehler
            self.gesendet.append((subject, body))

    def _lauf(
        self,
        *,
        kandidat: bool,
        kanal: _Kanal | None,
        ohne_kandidaten_melden: bool = False,
    ) -> None:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("SYM"),),
            series_by_symbol={"SYM": make_series(_SERIES_LENGTH, candidate=kandidat)},
        )
        use_case, *_ = _build_use_case(
            provider,
            notifier=kanal,
            notify_without_candidates=ohne_kandidaten_melden,
        )
        use_case.execute()

    def test_ohne_kanal_passiert_nichts(self) -> None:
        """Ein manuelles 'cli screen' soll keine Push-Nachricht ausloesen."""
        self._lauf(kandidat=True, kanal=None)

    def test_mit_kandidat_geht_die_meldung_raus(self) -> None:
        kanal = self._Kanal()
        self._lauf(kandidat=True, kanal=kanal)

        (betreff, text) = kanal.gesendet[0]
        assert "1 Kandidat(en)" in betreff
        assert "SYM" in text

    def test_ohne_kandidat_schweigt_der_kanal(self) -> None:
        """Doc 10, Paragraph 6.13: ob ein leerer Lauf gemeldet wird, ist
        konfigurierbar -- und der Standard ist Schweigen."""
        kanal = self._Kanal()
        self._lauf(kandidat=False, kanal=kanal)

        assert kanal.gesendet == []

    def test_mit_schalter_wird_auch_ein_leerer_lauf_gemeldet(self) -> None:
        kanal = self._Kanal()
        self._lauf(kandidat=False, kanal=kanal, ohne_kandidaten_melden=True)

        (betreff, _) = kanal.gesendet[0]
        assert "0 Kandidat(en)" in betreff

    def test_ein_unerreichbarer_kanal_kostet_den_lauf_nicht(self) -> None:
        """Der Kanal ist eine Systemgrenze (ADR 0024). Das Ergebnis steht zu
        diesem Zeitpunkt bereits in der Datenbank."""
        kanal = self._Kanal(fehler=NotifierError("Telegram nicht erreichbar"))

        self._lauf(kandidat=True, kanal=kanal)  # darf nicht werfen


class TestMeldeschwelle:
    """ADR 0081: gemeldet wird ab der Schwelle, gespeichert wird jeder."""

    class _Kanal:
        def __init__(self) -> None:
            self.gesendet: list[tuple[str, str]] = []

        def send(self, subject: str, body: str) -> None:
            self.gesendet.append((subject, body))

    @staticmethod
    def _provider(**serien: CandleSeries) -> FakeMarketDataProvider:
        return FakeMarketDataProvider(
            stocks=tuple(make_stock(symbol) for symbol in serien), series_by_symbol=serien
        )

    def test_unter_der_schwelle_wird_voll_analysiert_aber_nicht_gemeldet(self) -> None:
        kanal = self._Kanal()
        use_case, _, _, results_repo, _ = _build_use_case(
            self._provider(
                WENIG=make_rated_series(candidate=True, many_points=False),
                VIEL=make_rated_series(candidate=True, many_points=True),
            ),
            notifier=kanal,
            min_turning_points=3,
        )

        summary = use_case.execute()

        gespeichert = {o.stock.symbol: o for o in results_repo.added}
        assert summary.run.candidates_found == 2
        punkte = {s: o.turning_points.points for s, o in gespeichert.items() if o.turning_points}
        assert punkte == {"WENIG": 1, "VIEL": 4}
        wenig = gespeichert["WENIG"]
        assert wenig.technical is not None
        assert wenig.earnings is not None
        assert wenig.recommendation is not None
        ((betreff, text),) = kanal.gesendet
        assert "1 Kandidat(en) ab 3 Punkten" in betreff
        assert "VIEL" in text
        assert "WENIG" not in text
        assert "Nur gespeichert, unter 3 Punkten: 1" in text

    def test_nur_kandidaten_unter_der_schwelle_gelten_als_leerer_lauf(self) -> None:
        serie = make_rated_series(candidate=True, many_points=False)
        stumm, laut = self._Kanal(), self._Kanal()

        for kanal, auch_leer in ((stumm, False), (laut, True)):
            use_case, *_ = _build_use_case(
                self._provider(WENIG=serie),
                notifier=kanal,
                notify_without_candidates=auch_leer,
                min_turning_points=3,
            )
            use_case.execute()

        assert stumm.gesendet == []
        ((betreff, _),) = laut.gesendet
        assert "0 Kandidat(en) ab 3 Punkten" in betreff

    def test_wer_kein_kandidat_ist_bekommt_keine_punkte(self) -> None:
        use_case, _, _, results_repo, _ = _build_use_case(
            self._provider(SYM=make_rated_series(candidate=False, many_points=True))
        )

        use_case.execute()

        (ergebnis,) = results_repo.added
        assert ergebnis.turning_points is None


class TestNachpruefungUnterDerSperre:
    """ADR 0081: Ein nicht gemeldeter Kandidat sperrt sich nicht selbst."""

    @staticmethod
    def _vorgestern(punkte: int) -> StockScreeningOutcome:
        return StockScreeningOutcome(
            analysis_run_id=uuid.uuid4(),
            stock=make_stock("SYM"),
            result=ScreeningResult(status=ScreeningStatus.CANDIDATE),
            decision_candle_index=0,
            evaluated_at=datetime.now(UTC) - timedelta(days=2),
            signal_rule_version=SIGNAL_RULE_VERSION,
            turning_points=TurningPointsRating("wende-punkte-1.0", punkte, None, 3),
        )

    def _lauf(
        self, frueher: int, serie: CandleSeries | None
    ) -> tuple[AnalysisRunSummary, FakeEarningsProvider, Kerzenvorrat, list[str]]:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("SYM"),),
            series_by_symbol={"SYM": serie} if serie is not None else {},
            error_symbols=frozenset() if serie is not None else frozenset({"SYM"}),
        )
        earnings_provider = FakeEarningsProvider()
        vorrat = Kerzenvorrat()
        use_case, _, runs_repo, results_repo, _ = _build_use_case(
            provider,
            earnings_provider,
            repeat_suppression=RepeatSuppressionParameters(window_days=7),
            min_turning_points=3,
            kerzenvorrat=vorrat,
        )
        results_repo.added.append(self._vorgestern(frueher))
        summary = use_case.execute()
        gespeichert = runs_repo.get(summary.run.id)
        assert gespeichert is not None
        assert gespeichert.number_of_stocks == summary.run.number_of_stocks
        return summary, earnings_provider, vorrat, [o.stock.symbol for o in results_repo.added]

    def test_erreicht_er_jetzt_die_schwelle_wird_er_voll_analysiert(self) -> None:
        summary, earnings, _, zeilen = self._lauf(
            1, make_rated_series(candidate=True, many_points=True)
        )

        (ergebnis,) = summary.outcomes
        assert ergebnis.belongs_in_notification
        assert ergebnis.technical is not None
        assert len(earnings.calls) == 1
        assert zeilen == ["SYM", "SYM"]
        assert summary.run.number_of_stocks == 1

    @pytest.mark.parametrize(
        "kandidat", [pytest.param(True, id="zu wenig Punkte"), pytest.param(False, id="keiner")]
    )
    def test_sonst_bleibt_er_gesperrt_und_hinterlaesst_nichts(self, kandidat: bool) -> None:
        serie = make_rated_series(candidate=kandidat, many_points=not kandidat)

        summary, earnings, vorrat, zeilen = self._lauf(1, serie)

        assert summary.outcomes == () and summary.errors == ()
        assert summary.run.number_of_stocks == 0
        assert zeilen == ["SYM"], "keine neue Zeile -- die Sperre verlaengert sich nicht"
        assert earnings.calls == [], "kein Anbieter wird gefragt"
        # Der Export zeichnet auch fuer ihn einen Chart (ADR 0072).
        assert vorrat.hole("SYM") is serie

    def test_ein_gemeldeter_bleibt_vollstaendig_gesperrt(self) -> None:
        summary, _, vorrat, zeilen = self._lauf(
            3, make_rated_series(candidate=True, many_points=True)
        )

        assert summary.outcomes == ()
        assert zeilen == ["SYM"]
        assert vorrat.hole("SYM") is None, "nicht einmal die Kerzen werden geladen"

    def test_eine_gescheiterte_nachpruefung_ist_ein_fehler(self) -> None:
        summary, _, _, _ = self._lauf(1, None)

        assert [f.stock_symbol for f in summary.errors] == ["SYM"]
        assert summary.run.number_of_stocks == 1


class TestGetrennteAgentenPools:
    """R9: Eine haengende Recherche darf keine Einordnung aufhalten.

    Vor ADR 0037 teilten sich beide Agenten vier Plaetze. Ein realer
    Recherche-Aufruf dauert rund 15 Minuten (Messung 2026-08-24) und darf bis
    zu 900 Sekunden laufen -- solange belegte er einen der vier Plaetze,
    waehrend die Einordnungen warteten, die Sekunden brauchen.
    """

    _EARNINGS_CLEAR = NextEarningsDate(
        date=date(2024, 3, 1), source="fake", retrieved_at=datetime.now(UTC)
    )

    def test_haengende_recherche_haelt_die_einordnungen_nicht_auf(self) -> None:
        symbole = ("AAA", "BBB", "CCC", "DDD", "EEE")
        stocks = tuple(make_stock(symbol) for symbol in symbole)
        freigabe = threading.Event()
        alle_eingeordnet = threading.Event()

        class BlockierenderResearchProvider(FakeResearchProvider):
            def research(self, stock: Stock) -> ResearchReport:
                # Haelt so lange, bis der Test die Einordnungen gesehen hat.
                # Reichlich laenger als dessen eigene Wartezeit, damit bei
                # einem Fehlschlag die Zusicherung des Tests meldet und nicht
                # dieses Doppel.
                freigabe.wait(timeout=60.0)
                return super().research(stock)

        class ZaehlenderInterpreter(FakeTechnicalInterpreter):
            def interpret(self, stock: Stock, snapshot: TechnicalSnapshot) -> TechnicalAssessment:
                ergebnis = super().interpret(stock, snapshot)
                if len(self.calls) == len(symbole):
                    alle_eingeordnet.set()
                return ergebnis

        provider = FakeMarketDataProvider(
            stocks=stocks,
            series_by_symbol={
                s.symbol: make_series(_SERIES_LENGTH, candidate=True) for s in stocks
            },
        )
        interpreter = ZaehlenderInterpreter()
        use_case, *_ = _build_use_case(
            provider,
            FakeEarningsProvider(next_by_symbol={s.symbol: self._EARNINGS_CLEAR for s in stocks}),
            BlockierenderResearchProvider(),
            interpreter,
            # Ein Recherche-Platz, zwei Einordnungsplaetze.
            #
            # Fuenf Symbole, nicht drei: Der alte gemeinsame Pool hatte vier
            # Plaetze, und die Auftraege wechseln sich je Aktie ab
            # (Recherche, Einordnung, Recherche, ...). Drei blockierende
            # Recherchen lassen dort immer einen Platz frei, ueber den alle
            # Einordnungen doch noch durchkommen -- der Test waere gruen
            # geblieben. Erst ab fuenf sind alle vier Plaetze belegt.
            agent_concurrency=AgentConcurrency(research=1, technical=2),
        )

        lauf = ThreadPoolExecutor(max_workers=1)
        try:
            future = lauf.submit(use_case.execute)
            fertig = alle_eingeordnet.wait(timeout=10.0)
            # Zum Messzeitpunkt festhalten: Nach der Freigabe laufen die
            # Einordnungen ohnehin durch, und die Meldung waere irrefuehrend.
            eingeordnet = len(interpreter.calls)
            noch_blockiert = not future.done()
            freigabe.set()
            summary = future.result(timeout=30.0)
        finally:
            freigabe.set()
            lauf.shutdown(wait=True)

        assert fertig, (
            "Die Einordnungen liefen nicht durch, waehrend die Recherche haengt "
            f"-- nur {eingeordnet} von {len(symbole)}"
        )
        assert noch_blockiert, "Der Lauf war schon fertig; die Recherche hat gar nicht blockiert"
        assert sorted(interpreter.calls) == list(symbole)
        assert all(o.research is not None for o in summary.outcomes)


class TestVollstaendigesScheiternAllerAktien:
    def test_scheitern_aller_aktien_nach_screeningbeginn_fuehrt_zu_failed(self) -> None:
        stocks = (make_stock("A"), make_stock("B"))
        provider = FakeMarketDataProvider(
            stocks=stocks, series_by_symbol={}, error_symbols=frozenset({"A", "B"})
        )
        use_case, *_ = _build_use_case(provider)

        summary = use_case.execute()

        assert summary.run.status == RunStatus.FAILED
        assert not summary.outcomes
        assert len(summary.errors) == 2


class TestVeralteteDaten:
    """Ein Teilausfall beim Abruf darf keine Analyse auf altem Stand ergeben.

    Die Kerzenreihe kennt keinen Bezug zur Gegenwart: ``len(series) - 1``
    liefert die juengste vorhandene Kerze, gleich ob sie von heute oder von
    vorletzter Woche ist. Reisst die Verbindung zur TWS mitten im Abruf ab,
    sind einige Aktien frisch und die uebrigen alt -- und ohne Pruefung
    entstuende fuer die alten ein sauber aussehendes NOT_CANDIDATE.
    """

    def _lauf(self, erwartet: datetime | None) -> object:
        reihe = make_series(_SERIES_LENGTH, candidate=False)
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),), series_by_symbol={"AAA": reihe}
        )
        stocks_repo = FakeStockRepository()
        bars_repo = InMemoryIntradayBarRepository()
        runs_repo = FakeAnalysisRunRepository()
        results_repo = FakeScreeningResultRepository()
        errors_repo = FakeProcessingErrorRepository()

        def uow_factory() -> FakeUnitOfWork:
            return FakeUnitOfWork(stocks_repo, bars_repo, runs_repo, results_repo, errors_repo)

        return RunAnalysisUseCase(
            provider,
            FakeEarningsProvider(),
            FakeResearchProvider(),
            FakeTechnicalInterpreter(),
            FakeFundamentalDataProvider(),
            FakeAnalystRecommendationsProvider(),
            FakeOptionsDataProvider(),
            uow_factory,
            _PARAMS,
            _EARNINGS_PARAMS,
            _TECHNICAL_PARAMS,
            _BACKTEST_PARAMS,
            _SCORING_PARAMS,
            min_turning_points=0,
            expected_last_candle=erwartet,
        ).execute()

    @staticmethod
    def _letzte_kerze() -> datetime:
        reihe = make_series(_SERIES_LENGTH, candidate=False)
        return reihe.candle(len(reihe) - 1).timestamp

    def test_die_erwartete_kerze_laesst_den_lauf_durch(self) -> None:
        bericht = self._lauf(self._letzte_kerze())

        assert len(bericht.outcomes) == 1  # type: ignore[attr-defined]
        assert bericht.errors == ()  # type: ignore[attr-defined]

    def test_eine_abweichende_kerze_wird_als_fehler_gefuehrt(self) -> None:
        """Statt auf altem Stand gescreent zu werden."""
        bericht = self._lauf(self._letzte_kerze() + timedelta(minutes=195))

        assert bericht.outcomes == ()  # type: ignore[attr-defined]
        assert len(bericht.errors) == 1  # type: ignore[attr-defined]
        assert "fehlen die Daten" in bericht.errors[0].message  # type: ignore[attr-defined]

    def test_ein_teilausfall_schlaegt_auf_die_vollstaendigkeit_durch(self) -> None:
        """Woran der Dispatcher erkennt, dass der Abend nichts geworden ist.

        Der Lauf selbst wirft nicht -- er meldet je Aktie einen Fehler. Erst
        diese Kennzahl macht aus 'eine von zwei' ein Signal, das der
        Dispatcher auswerten kann.
        """
        veraltet = self._letzte_kerze() + timedelta(minutes=195)

        assert self._lauf(veraltet).completion_ratio == 0.0  # type: ignore[attr-defined]
        assert self._lauf(self._letzte_kerze()).completion_ratio == 1.0  # type: ignore[attr-defined]

    def test_ohne_erwartung_wird_nicht_geprueft(self) -> None:
        """Der manuelle Lauf: Dort entscheidet der Mensch, welchen Stand er
        sieht."""
        bericht = self._lauf(None)

        assert len(bericht.outcomes) == 1  # type: ignore[attr-defined]
        assert bericht.errors == ()  # type: ignore[attr-defined]


class TestGesperrteReihe:
    """Eine Reihe, die der Backfill nicht fortsetzen durfte (ADR 0075)."""

    @staticmethod
    def _provider() -> FakeMarketDataProvider:
        reihe = make_series(_SERIES_LENGTH, candidate=True)
        return FakeMarketDataProvider(
            stocks=(make_stock("APH"), make_stock("BBB")),
            series_by_symbol={"APH": reihe, "BBB": reihe},
        )

    def test_sie_faellt_mit_dem_grund_des_backfills_heraus(self) -> None:
        """Und nicht als 'fehlen die Daten' -- das schickte auf die Suche nach
        einem Ausfall der TWS."""
        use_case, *_, errors_repo = _build_use_case(
            self._provider(), gesperrte_reihen={"APH": "stimmt nicht mehr mit IBKR ueberein"}
        )

        summary = use_case.execute()

        assert [outcome.stock.symbol for outcome in summary.outcomes] == ["BBB"]
        assert [(fehler.stock_symbol, fehler.message) for fehler in errors_repo.added] == [
            ("APH", "stimmt nicht mehr mit IBKR ueberein")
        ]

    def test_im_verzahnten_lauf_wird_erst_nach_dem_warten_gefragt(self) -> None:
        """Beim Bau des Use Case ist die Sammlung noch leer; gefuellt wird sie
        vom Backfill, waehrend die Analyse auf die Aktie wartet."""
        gesperrt: dict[str, str] = {}

        class SperrtBeimWarten(Bereitschaft):
            def warte_auf(self, symbol: str) -> bool:
                if symbol == "APH":
                    gesperrt["APH"] = "neu bereinigt"
                return False

        bereitschaft = SperrtBeimWarten()
        bereitschaft.beende()
        use_case, *_ = _build_use_case(
            self._provider(), bereitschaft=bereitschaft, gesperrte_reihen=gesperrt
        )

        summary = use_case.execute()

        assert [fehler.message for fehler in summary.errors] == ["neu bereinigt"]


class _MitschreibenderKanal:
    """Haelt fest, was gesendet wurde."""

    def __init__(self) -> None:
        self.gesendet: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> None:
        self.gesendet.append((subject, body))


class _FakeDashboardPublisher:
    """Zaehlt Aufrufe und scheitert auf Wunsch."""

    def __init__(self, fehler: Exception | None = None) -> None:
        self.aufrufe = 0
        self._fehler = fehler

    def publish(self) -> None:
        self.aufrufe += 1
        if self._fehler is not None:
            raise self._fehler


class TestDashboardExport:
    """Der Snapshot fuer das Dashboard ausserhalb des Servers (ADR 0060).

    Die eine Zusage, auf die es hier ankommt: Ein Export, der nicht
    schreiben kann, macht aus einem erledigten Lauf keinen gescheiterten.
    Das Ergebnis steht zu diesem Zeitpunkt bereits in der Datenbank.
    """

    def _lauf(
        self,
        publisher: DashboardPublisher | None,
        notifier: Notifier | None = None,
    ) -> AnalysisRunSummary:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider, notifier=notifier, dashboard_publisher=publisher
        )
        return use_case.execute()

    def test_der_snapshot_wird_nach_dem_lauf_geschrieben(self) -> None:
        publisher = _FakeDashboardPublisher()
        self._lauf(publisher)
        assert publisher.aufrufe == 1

    def test_ohne_publisher_geschieht_nichts(self) -> None:
        """Ein manuelles ``cli screen`` exportiert nicht."""
        summary = self._lauf(None)
        assert summary.run.status is RunStatus.COMPLETED

    def test_ein_gescheiterter_export_laesst_den_lauf_gelten(self) -> None:
        publisher = _FakeDashboardPublisher(DashboardPublisherError("kein Platz"))
        summary = self._lauf(publisher)
        assert summary.run.status is RunStatus.COMPLETED
        assert summary.run.error_message is None

    def test_ein_unerwarteter_fehler_laesst_den_lauf_ebenfalls_gelten(self) -> None:
        """Auch alles, was der Port nicht zugesagt hat.

        Die Alternative waere, dass ein Programmierfehler im Exporter einen
        vollstaendig gerechneten Tageslauf als gescheitert ausweist.
        """
        publisher = _FakeDashboardPublisher(RuntimeError("unerwartet"))
        summary = self._lauf(publisher)
        assert summary.run.status is RunStatus.COMPLETED

    def test_ein_fehlschlag_wird_gemeldet(self) -> None:
        """Ein Dashboard, das stillschweigend auf gestrigen Zahlen stehen
        bleibt, waere der gefaehrlichere Ausgang."""
        kanal = _MitschreibenderKanal()
        publisher = _FakeDashboardPublisher(DashboardPublisherError("kein Platz"))
        self._lauf(publisher, notifier=kanal)
        betreffe = [betreff for betreff, _ in kanal.gesendet]
        assert "Dashboard nicht aktualisiert" in betreffe

    def test_die_meldung_nennt_keine_inhalte(self) -> None:
        """ADR 0040: Der Kanal traegt keine Ergebnisse."""
        kanal = _MitschreibenderKanal()
        publisher = _FakeDashboardPublisher(DashboardPublisherError("kein Platz"))
        self._lauf(publisher, notifier=kanal)
        text = next(
            text
            for betreff, text in kanal.gesendet
            if betreff == "Dashboard nicht aktualisiert"
        )
        assert "AAA" not in text

    def test_ein_gelungener_export_meldet_nichts(self) -> None:
        kanal = _MitschreibenderKanal()
        self._lauf(_FakeDashboardPublisher(), notifier=kanal)
        assert "Dashboard nicht aktualisiert" not in [betreff for betreff, _ in kanal.gesendet]

    def test_ohne_kanal_faellt_der_hinweis_aus_und_nichts_bricht(self) -> None:
        publisher = _FakeDashboardPublisher(DashboardPublisherError("kein Platz"))
        summary = self._lauf(publisher, notifier=None)
        assert summary.run.status is RunStatus.COMPLETED

    def test_ein_unerreichbarer_kanal_haelt_den_lauf_nicht_an(self) -> None:
        """Zwei ineinander verschachtelte Systemgrenzen, und keine von beiden
        haelt den Lauf an."""

        class StummerKanal:
            def send(self, subject: str, body: str) -> None:
                raise NotifierError("Kanal weg")

        publisher = _FakeDashboardPublisher(DashboardPublisherError("kein Platz"))
        summary = self._lauf(publisher, notifier=StummerKanal())
        assert summary.run.status is RunStatus.COMPLETED


class TestDreiAusgaengeDreiMeldungen:
    """Der Upload kennt drei Ausgaenge, und sie sagen Verschiedenes
    (ADR 0060, E4).

    Ein gemeinsamer Text waere in zwei von drei Faellen falsch: Beim
    Schreibfehler steht auf dem Server dasselbe wie draussen, beim
    Upload-Fehler ist der Server voraus, und beim Befund zu den
    Vorschau-Adressen ist alles hinausgegangen -- nur eben zu sichtbar.
    """

    def _melde(self, fehler: Exception) -> tuple[str, str]:
        kanal = _MitschreibenderKanal()
        TestDashboardExport()._lauf(_FakeDashboardPublisher(fehler), notifier=kanal)
        return next(
            (betreff, text)
            for betreff, text in kanal.gesendet
            if betreff.startswith("Dashboard")
        )

    def test_nicht_geschrieben(self) -> None:
        betreff, text = self._melde(DashboardPublisherError("kein Platz"))
        assert betreff == "Dashboard nicht aktualisiert"
        assert "nicht geschrieben" in text

    def test_geschrieben_aber_nicht_gesendet(self) -> None:
        betreff, text = self._melde(DashboardUploadError("Leitung weg"))
        assert betreff == "Dashboard nicht gesendet"
        assert "geschrieben" in text
        assert "nicht zum Anbieter gesendet" in text

    def test_gesendet_aber_vorschauen_aktiv(self) -> None:
        betreff, text = self._melde(DashboardPreviewUrlError("b2c2-name.konto.workers.dev"))
        assert betreff == "Dashboard: Vorschau-Adressen aktiv"
        assert "angekommen" in text
        assert "Aeltere Fassungen" in text

    def test_die_drei_texte_sind_verschieden(self) -> None:
        """Sonst haette die Unterscheidung keinen Zweck."""
        texte = {
            self._melde(fehler)[1]
            for fehler in (
                DashboardPublisherError("kein Platz"),
                DashboardUploadError("Leitung weg"),
                DashboardPreviewUrlError("eine Adresse"),
            )
        }
        assert len(texte) == 3

    def test_keiner_der_drei_nennt_die_adresse_des_dashboards(self) -> None:
        """ADR 0040 und E6: kein Inhalt, kein Link, kein Worker-Name."""
        for fehler in (
            DashboardUploadError("Leitung weg"),
            DashboardPreviewUrlError("b2c2-name.konto-subdomain.workers.dev"),
        ):
            _, text = self._melde(fehler)
            assert "workers.dev" not in text
            assert "http" not in text

    def test_ein_upload_fehler_laesst_den_lauf_gelten(self) -> None:
        """Dieselbe Zusage wie beim Schreibfehler: Das Ergebnis steht zu
        diesem Zeitpunkt bereits in der Datenbank."""
        for fehler in (
            DashboardUploadError("Leitung weg"),
            DashboardPreviewUrlError("eine Adresse"),
        ):
            summary = TestDashboardExport()._lauf(_FakeDashboardPublisher(fehler))
            assert summary.run.status is RunStatus.COMPLETED
            assert summary.run.error_message is None



class TestLaufzeitmessung:
    """Der Lauf sagt selbst, wo seine Zeit geblieben ist.

    Bis hierher war die einzige ableitbare Zahl ``completed_at`` minus
    ``started_at`` -- ein Wert fuer alles zusammen. Welcher der drei
    Abschnitte die Zeit verbraucht, stand nirgends.
    """

    def _zeilen(self, ausgabe: str) -> dict[str, dict[str, object]]:
        zeilen = [json.loads(z) for z in ausgabe.splitlines() if z.strip().startswith("{")]
        gemessene = [z for z in zeilen if "duration_ms" in z]
        return {str(z["event"]): z for z in gemessene}

    def test_jede_phase_meldet_ihre_dauer_genau_einmal(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"), make_stock("BBB")),
            series_by_symbol={
                "AAA": make_series(_SERIES_LENGTH, candidate=True),
                "BBB": make_series(_SERIES_LENGTH, candidate=False),
            },
        )
        use_case, *_ = _build_use_case(provider)
        configure_logging(LoggingConfig(level="INFO", format="json"))

        use_case.execute()

        nach_ereignis = self._zeilen(capsys.readouterr().out)

        for phase in ("phase_1_screening", "phase_2_agenten", "phase_3_persistenz"):
            assert phase in nach_ereignis, f"{phase} fehlt"
        assert nach_ereignis["phase_1_screening"]["aktien"] == 2
        assert nach_ereignis["phase_1_screening"]["kandidaten"] == 1
        assert nach_ereignis["phase_3_persistenz"]["aktien"] == 2

    def test_die_kerzenserie_wird_je_aktie_gemessen(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Der Verdacht, dem diese Messung gilt: Das Laden und Aggregieren
        des Bestands laeuft fuer **jede** Aktie, nicht nur fuer Kandidaten."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"), make_stock("BBB")),
            series_by_symbol={
                "AAA": make_series(_SERIES_LENGTH, candidate=True),
                "BBB": make_series(_SERIES_LENGTH, candidate=False),
            },
        )
        use_case, *_ = _build_use_case(provider)
        configure_logging(LoggingConfig(level="INFO", format="json"))

        use_case.execute()

        zeilen = [json.loads(z) for z in capsys.readouterr().out.splitlines() if z.strip()]
        kerzen = [z for z in zeilen if z.get("event") == "kerzenserie"]

        # ``symbol`` und nicht ``stock_symbol``: Letzteres gehoert dem
        # Korrelationskontext und wuerde als ``extra_stock_symbol``
        # umbenannt -- ein Feld, das niemand sucht.
        assert {str(z["symbol"]) for z in kerzen} == {"AAA", "BBB"}

    def test_meldung_und_export_werden_getrennt_gemessen(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Beide liegen **hinter** ``completed_at`` und sind aus der
        Datenbank allein nicht voneinander zu trennen."""
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider,
            notifier=_MitschreibenderKanal(),
            dashboard_publisher=_FakeDashboardPublisher(),
        )
        configure_logging(LoggingConfig(level="INFO", format="json"))

        use_case.execute()

        nach_ereignis = self._zeilen(capsys.readouterr().out)

        assert "meldung" in nach_ereignis
        assert "dashboard_export" in nach_ereignis


class TestVerzahnungAendertNichts:
    """Die Verzahnung verlagert Arbeit, sie ändert sie nicht (ADR 0069).

    Der Backfill wird nicht schneller -- er darf es nicht, IBKR begrenzt die
    Rate. Beschleunigt wird, was währenddessen stillstand. Das Ergebnis muss
    davon unberührt bleiben, und zwar ziffernweise.
    """

    @staticmethod
    def _provider() -> FakeMarketDataProvider:
        return FakeMarketDataProvider(
            stocks=(make_stock("AAA"), make_stock("BBB"), make_stock("CCC")),
            series_by_symbol={
                "AAA": make_series(_SERIES_LENGTH, candidate=True),
                "BBB": make_series(_SERIES_LENGTH, candidate=False),
                "CCC": make_series(_SERIES_LENGTH, candidate=True),
            },
        )

    @staticmethod
    def _fertige_bereitschaft(*symbole: str) -> Bereitschaft:
        """Ein Backfill, der schon durch ist -- der Normalfall am Ende."""
        bereitschaft = Bereitschaft()
        for symbol in symbole:
            bereitschaft.melde(symbol)
        bereitschaft.beende()
        return bereitschaft

    def test_dieselben_ergebnisse_mit_und_ohne_wartestelle(self) -> None:
        ohne, *_ = _build_use_case(self._provider())
        mit, *_ = _build_use_case(
            self._provider(),
            bereitschaft=self._fertige_bereitschaft("AAA", "BBB", "CCC"),
        )

        seriell = ohne.execute()
        verzahnt = mit.execute()

        assert [o.stock.symbol for o in seriell.outcomes] == [
            o.stock.symbol for o in verzahnt.outcomes
        ]
        assert [o.result.status for o in seriell.outcomes] == [
            o.result.status for o in verzahnt.outcomes
        ]
        assert seriell.run.candidates_found == verzahnt.run.candidates_found
        assert not seriell.errors and not verzahnt.errors

    def test_die_optionsanalyse_laeuft_weiterhin_fuer_jeden_kandidaten(self) -> None:
        """Sie ist nur an eine andere Stelle gewandert (Phase 1b), nicht
        entfallen -- und sie bekommt dieselben Eingaben."""
        optionen = FakeOptionsDataProvider()
        use_case, *_ = _build_use_case(
            self._provider(),
            options_provider=optionen,
            bereitschaft=self._fertige_bereitschaft("AAA", "BBB", "CCC"),
        )

        zusammenfassung = use_case.execute()

        mit_optionen = [o.stock.symbol for o in zusammenfassung.outcomes if o.options is not None]
        assert mit_optionen == ["AAA", "CCC"]

    def test_die_reihenfolge_bleibt_die_der_watchlist(self) -> None:
        """Zugesichert in ADR 0069, Punkt 5."""
        use_case, *_ = _build_use_case(
            self._provider(),
            bereitschaft=self._fertige_bereitschaft("AAA", "BBB", "CCC"),
        )

        zusammenfassung = use_case.execute()

        assert [o.stock.symbol for o in zusammenfassung.outcomes] == ["AAA", "BBB", "CCC"]

    def test_ein_nie_gemeldetes_symbol_haelt_den_lauf_nicht_auf(self) -> None:
        """Der Backfill hat es nicht mehr geschafft. Gerechnet wird trotzdem
        -- auf dem Bestand, den es gibt; ob der aktuell genug ist,
        entscheidet die Prüfung der erwarteten Kerze."""
        bereitschaft = Bereitschaft()
        bereitschaft.melde("AAA")
        bereitschaft.beende()  # BBB und CCC kommen nie
        use_case, *_ = _build_use_case(self._provider(), bereitschaft=bereitschaft)

        zusammenfassung = use_case.execute()

        assert len(zusammenfassung.outcomes) == 3

    def test_vor_der_optionsanalyse_wird_das_ende_abgewartet(self) -> None:
        """Die entscheidende Reihenfolge (ADR 0069, Punkt 2): Die
        Optionsanalyse benutzt dieselbe TWS-Verbindung wie der Backfill, und
        die ist an den Thread gebunden, der sie aufgebaut hat."""

        class MitschreibendeBereitschaft(Bereitschaft):
            def __init__(self) -> None:
                super().__init__()
                self.abfolge: list[str] = []

            def warte_auf_ende(self) -> None:
                self.abfolge.append("ende-abgewartet")
                super().warte_auf_ende()

        bereitschaft = MitschreibendeBereitschaft()
        for symbol in ("AAA", "BBB", "CCC"):
            bereitschaft.melde(symbol)
        bereitschaft.beende()

        class MitschreibenderOptionsanbieter(FakeOptionsDataProvider):
            def options(
                self,
                stock: Stock,
                *,
                price: float,
                as_of: date,
                zones: Sequence[PriceZone] = (),
                next_earnings_date: date | None = None,
            ) -> OptionsAnalysis:
                bereitschaft.abfolge.append(f"optionen:{stock.symbol}")
                return super().options(
                    stock,
                    price=price,
                    as_of=as_of,
                    zones=zones,
                    next_earnings_date=next_earnings_date,
                )

        use_case, *_ = _build_use_case(
            self._provider(),
            options_provider=MitschreibenderOptionsanbieter(),
            bereitschaft=bereitschaft,
        )

        use_case.execute()

        assert bereitschaft.abfolge[0] == "ende-abgewartet"
        assert bereitschaft.abfolge[1:] == ["optionen:AAA", "optionen:CCC"]


class TestVerzahnungMitEchtemThread:
    """Die Wartephase wirklich durchlaufen, nicht nur ihren Ausgang prüfen.

    Die Tests darüber arbeiten mit einer Wartestelle, die schon fertig ist --
    sie belegen das Ergebnis, aber nie, dass zwischen Melder und Wartendem
    tatsächlich etwas passiert. Hier meldet ein Thread verzögert, während
    die Analyse läuft.
    """

    FRIST = 20.0
    """Sekunden, nach denen der Lauf als hängend gilt."""

    @staticmethod
    def _provider() -> FakeMarketDataProvider:
        symbole = [f"S{nummer:02d}" for nummer in range(12)]
        return FakeMarketDataProvider(
            stocks=tuple(make_stock(symbol) for symbol in symbole),
            series_by_symbol={
                symbol: make_series(_SERIES_LENGTH, candidate=nummer % 4 == 0)
                for nummer, symbol in enumerate(symbole)
            },
        )

    def _lauf_mit_meldendem_thread(
        self, verzoegerung: float, *, nur_die_ersten: int | None = None
    ) -> AnalysisRunSummary:
        provider = self._provider()
        symbole = [stock.symbol for stock in provider.list_stocks()]
        bereitschaft = Bereitschaft()
        use_case, *_ = _build_use_case(provider, bereitschaft=bereitschaft)

        def melde_nacheinander() -> None:
            try:
                for symbol in symbole[:nur_die_ersten]:
                    time.sleep(verzoegerung)
                    bereitschaft.melde(symbol)
            finally:
                bereitschaft.beende()

        faden = threading.Thread(target=melde_nacheinander, daemon=True)
        faden.start()
        try:
            return use_case.execute()
        finally:
            faden.join(self.FRIST)
            assert not faden.is_alive(), "der meldende Thread haengt"

    def test_der_lauf_kommt_durch_und_liefert_alles(self) -> None:
        zusammenfassung = self._lauf_mit_meldendem_thread(verzoegerung=0.01)

        assert len(zusammenfassung.outcomes) == 12
        assert not zusammenfassung.errors
        assert [o.stock.symbol for o in zusammenfassung.outcomes] == [
            f"S{nummer:02d}" for nummer in range(12)
        ]

    def test_dasselbe_ergebnis_wie_ohne_wartestelle(self) -> None:
        """**Der Test, auf den es fachlich ankommt.** Die Verzahnung
        verlagert Arbeit, sie ändert sie nicht."""
        ohne, *_ = _build_use_case(self._provider())

        seriell = ohne.execute()
        verzahnt = self._lauf_mit_meldendem_thread(verzoegerung=0.01)

        assert [(o.stock.symbol, o.result.status) for o in seriell.outcomes] == [
            (o.stock.symbol, o.result.status) for o in verzahnt.outcomes
        ]
        assert seriell.run.candidates_found == verzahnt.run.candidates_found

    def test_ein_abbrechender_backfill_haelt_den_lauf_nicht_auf(self) -> None:
        """Nach dem Abbruch kommen keine Meldungen mehr. Gerechnet wird
        trotzdem -- auf dem Bestand, den es gibt."""
        zusammenfassung = self._lauf_mit_meldendem_thread(
            verzoegerung=0.01, nur_die_ersten=3
        )

        assert len(zusammenfassung.outcomes) == 12


class TestKerzenvorratFuellen:
    """Was die Analyse rechnet, bekommt der Export (ADR 0072)."""

    def test_die_gerechneten_serien_landen_im_vorrat(self) -> None:
        aktien = (make_stock("AAPL"), make_stock("MSFT"))
        reihen = {aktie.symbol: make_series(300, candidate=False) for aktie in aktien}
        provider = FakeMarketDataProvider(aktien, reihen)
        vorrat = Kerzenvorrat()
        use_case, *_ = _build_use_case(provider, kerzenvorrat=vorrat)

        use_case.execute()

        assert vorrat.hole("AAPL") is reihen["AAPL"]
        assert vorrat.hole("MSFT") is reihen["MSFT"]

    def test_eine_gescheiterte_aktie_kommt_nicht_hinein(self) -> None:
        """Ohne Serie kein Eintrag -- der Export rechnet sie dann selbst,
        statt einen Platzhalter zu zeichnen."""
        aktien = (make_stock("AAPL"), make_stock("MSFT"))
        reihen = {aktie.symbol: make_series(300, candidate=False) for aktie in aktien}
        provider = FakeMarketDataProvider(aktien, reihen, error_symbols=frozenset({"MSFT"}))
        vorrat = Kerzenvorrat()
        use_case, *_ = _build_use_case(provider, kerzenvorrat=vorrat)

        use_case.execute()

        assert vorrat.hole("AAPL") is reihen["AAPL"]
        assert vorrat.hole("MSFT") is None

    def test_ohne_vorrat_laeuft_alles_wie_bisher(self) -> None:
        aktien = (make_stock("AAPL"),)
        reihen = {"AAPL": make_series(300, candidate=False)}
        use_case, *_ = _build_use_case(FakeMarketDataProvider(aktien, reihen))

        zusammenfassung = use_case.execute()

        assert len(zusammenfassung.outcomes) == 1


class _HaengenderPublisher:
    """Ein Export, der nicht zurueckkommt -- wie am 2026-09-23."""

    def __init__(self) -> None:
        self.angefangen = threading.Event()
        self.freigeben = threading.Event()

    def publish(self) -> None:
        self.angefangen.set()
        self.freigeben.wait(timeout=30)


class TestExportZeitgrenze:
    """Kein einzelner Schritt darf einen fertigen Lauf verschlucken (ADR 0073).

    Am 2026-09-23 blieb der Lauf auf ``running``, hielt seine Sperre -- und
    weil die Ueberfaelligkeitsmeldung innerhalb dieser Sperre laeuft, meldete
    sechs Handelstage lang niemand etwas.
    """

    def _lauf(self, publisher: object, grenze: float | None) -> AnalysisRunSummary:
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider,
            dashboard_publisher=publisher,  # type: ignore[arg-type]
            export_zeitgrenze=grenze,
        )
        return use_case.execute()

    def test_der_lauf_gilt_trotz_ueberschrittener_grenze(self) -> None:
        publisher = _HaengenderPublisher()
        try:
            begonnen = time.monotonic()
            summary = self._lauf(publisher, 0.05)
            gedauert = time.monotonic() - begonnen
            assert publisher.angefangen.is_set()
            # **Die eigentliche Zusage**: Der Lauf kehrt zurueck, waehrend der
            # Export noch laeuft. Ohne diese Schranke bestuende der Test auch
            # dann, wenn gar keine Grenze griffe -- der Export kaeme nach
            # seinen dreissig Sekunden ja von selbst zurueck.
            assert gedauert < 5.0
            assert not publisher.freigeben.is_set()
            assert summary.run.status is RunStatus.COMPLETED
            assert summary.run.error_message is None
        finally:
            publisher.freigeben.set()

    def test_die_ueberschreitung_wird_gemeldet(self) -> None:
        """Stillschweigen waere der gefaehrlichere Ausgang -- dieselbe Regel
        wie fuer die uebrigen drei Ausgaenge des Exports (ADR 0060, E4)."""
        publisher = _HaengenderPublisher()
        notifier = _MitschreibenderKanal()
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider,
            notifier=notifier,
            dashboard_publisher=publisher,
            export_zeitgrenze=0.05,
        )
        try:
            use_case.execute()
        finally:
            publisher.freigeben.set()

        betreffe = [betreff for betreff, _ in notifier.gesendet]
        assert any("dauert zu lange" in betreff for betreff in betreffe)

    def test_ohne_grenze_wird_unbegrenzt_gewartet(self) -> None:
        """Der Weg zurueck, ohne Deployment: ``None`` ist das Verhalten von
        vorher."""
        publisher = _FakeDashboardPublisher()
        summary = self._lauf(publisher, None)
        assert publisher.aufrufe == 1
        assert summary.run.status is RunStatus.COMPLETED

    def test_ein_fehler_faellt_weiter_in_seinen_eigenen_ausgang(self) -> None:
        """Die Grenze packt Fehler nicht ein -- sonst landete ein
        Upload-Fehler in der falschen Meldung."""
        publisher = _FakeDashboardPublisher(DashboardUploadError("kein Netz"))
        notifier = _MitschreibenderKanal()
        provider = FakeMarketDataProvider(
            stocks=(make_stock("AAA"),),
            series_by_symbol={"AAA": make_series(_SERIES_LENGTH, candidate=True)},
        )
        use_case, *_ = _build_use_case(
            provider,
            notifier=notifier,
            dashboard_publisher=publisher,
            export_zeitgrenze=30.0,
        )
        use_case.execute()

        betreffe = [betreff for betreff, _ in notifier.gesendet]
        assert any("nicht gesendet" in betreff for betreff in betreffe)
