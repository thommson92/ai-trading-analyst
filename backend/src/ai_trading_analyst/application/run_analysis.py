"""Anwendungsfall: manuell gestarteter Analyse-Lauf (Sprint 1B).

Reine Orchestrierung. Enthaelt keine Signalformeln -- die Kandidatenpruefung
laeuft ausschliesslich ueber ``ai_trading_analyst.domain.screening.evaluate_candidate``
(Doc 10, Paragraph 9).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from ai_trading_analyst.application.bereitschaft import Bereitschaft
from ai_trading_analyst.application.kerzenvorrat import Kerzenvorrat
from ai_trading_analyst.domain.analysis import (
    AnalysisRun,
    AnalysisRunSummary,
    AnalystRecommendationsFormatError,
    AnalystRecommendationsProvider,
    AnalystRecommendationsProviderError,
    EarningsProvider,
    EarningsProviderError,
    FundamentalDataProvider,
    FundamentalDataProviderError,
    MarketDataProvider,
    MarketDataProviderError,
    OptionsDataProvider,
    OptionsDataProviderError,
    RepeatSuppressionParameters,
    ResearchProvider,
    ResearchProviderError,
    RunStatus,
    Stock,
    StockProcessingError,
    StockScreeningOutcome,
    TechnicalInterpreter,
    TechnicalInterpreterError,
    UnitOfWork,
    suppression_window,
)
from ai_trading_analyst.domain.analysts import (
    AnalystRecommendations,
    AnalystRecommendationStatus,
)
from ai_trading_analyst.domain.backtesting import (
    BacktestComputation,
    BacktestParameters,
    compute_backtest,
)
from ai_trading_analyst.domain.earnings import (
    EarningsFilterParameters,
    EarningsFilterResult,
    EarningsFilterStatus,
    evaluate_earnings_filter,
)
from ai_trading_analyst.domain.fundamentals import FundamentalSnapshot
from ai_trading_analyst.domain.options import OptionsAnalysis
from ai_trading_analyst.domain.report import (
    StockReport,
    as_document,
    build_report,
    render_notification,
)
from ai_trading_analyst.domain.research import ResearchReport, ResearchStatus
from ai_trading_analyst.domain.scheduling import (
    DashboardExportTimeoutError,
    DashboardPreviewUrlError,
    DashboardPublisher,
    DashboardPublisherError,
    DashboardUploadError,
    Notifier,
    NotifierError,
)
from ai_trading_analyst.domain.scoring import (
    RecommendationResult,
    ScoreResult,
    ScoringParameters,
    compute_long_term_score,
    compute_swing_score,
    derive_recommendation,
)
from ai_trading_analyst.domain.screening import (
    SIGNAL_RULE_VERSION,
    CandidateRuleParameters,
    CandleSeries,
    ScreeningResult,
    ScreeningStatus,
    evaluate_candidate,
)
from ai_trading_analyst.domain.technical import (
    TechnicalAnalysisParameters,
    TechnicalAssessment,
    TechnicalAssessmentStatus,
    TechnicalSnapshot,
    TurningPointsRating,
    compute_technical_snapshot,
    rate_turning_points,
)
from ai_trading_analyst.observability.logging_setup import get_logger
from ai_trading_analyst.observability.secret_redaction import redact_registered
from ai_trading_analyst.observability.timing import gemessen

_logger = get_logger(__name__)

_EXPORT_NICHT_GESCHRIEBEN = (
    "Dashboard nicht aktualisiert",
    "Der Lauf ist abgeschlossen, der Snapshot fuer das Dashboard "
    "nicht geschrieben. Der bisherige Stand bleibt unveraendert; "
    "Einzelheiten stehen im Protokoll des Servers.",
)

_Agentenart = Literal["research", "technical"]
"""Diskriminator der beiden Auftragsarten in der nebenlaeufigen Phase.

Ein ``Literal`` und kein freier ``str``: mypy prueft damit jede Aufrufstelle.
Ein Tippfehler landete sonst im ``else``-Zweig und wiese ein
Research-Ergebnis dem Feld der Einordnung zu.
"""

@dataclass(frozen=True, slots=True)
class AgentConcurrency:
    """Wie viele Modellaufrufe je Agent gleichzeitig laufen duerfen.

    **Je Agent ein eigener Pool** (ADR 0037, Risiko R9). Vorher teilten sich
    beide vier Plaetze; eine haengende Recherche belegte bis zu
    ``research.request_timeout_seconds`` (900 s) einen davon, waehrend die
    Einordnungen warteten -- die bei einem realen Lauf Sekunden dauern.

    Eine Obergrenze braucht es trotzdem je Pool: Jeder Aufruf ist unabhaengig
    (kein gemeinsamer veraenderlicher Zustand ausser dem laut Anthropic-SDK
    threadsicheren HTTP-Client), aber unbegrenzte Nebenlaeufigkeit wuerde bei
    vielen Kandidaten ebenso viele teure Gespraeche gleichzeitig auslösen,
    statt die Wartezeit je Aufruf zu verkuerzen.
    """

    research: int = 2
    technical: int = 4

    def fuer(self, art: _Agentenart) -> int:
        return self.research if art == "research" else self.technical


@dataclass
class _PreparedOutcome:
    """Ergebnis der schnellen, sequentiellen Screening-/Earnings-Phase einer
    Aktie -- Research (Netzwerk, mehrere Sekunden bis Minuten) und
    Persistenz folgen erst danach, siehe ``RunAnalysisUseCase.execute``."""

    stock: Stock
    series: CandleSeries
    """Die Kerzenreihe, auf der alles steht.

    Bleibt bis zum Ende von Phase 1b erhalten: Die Optionsanalyse braucht
    Kurs und Datum der Entscheidungskerze, und sie laeuft erst hinter dem
    Backfill (ADR 0069).
    """
    result: ScreeningResult
    decision_index: int
    evaluated_at: datetime
    turning_points: TurningPointsRating | None
    technical: TechnicalSnapshot | None
    fundamentals: FundamentalSnapshot | None
    analysts: AnalystRecommendations | None
    earnings: EarningsFilterResult | None
    options: OptionsAnalysis | None
    backtest: BacktestComputation
    needs_research: bool
    research: ResearchReport | None = None
    technical_assessment: TechnicalAssessment | None = None


@dataclass
class _PreparedError:
    stock: Stock
    exc: Exception


_PreparedItem = _PreparedOutcome | _PreparedError


@dataclass
class _StillSuppressed:
    """Ein nachgeprueftes Symbol, das die Meldeschwelle weiter nicht erreicht
    (ADR 0081). Es hinterlaesst keine Zeile; die Kerzenserie geht trotzdem in
    den Vorrat fuer den Export."""

    stock: Stock
    series: CandleSeries


class StaleDataError(RuntimeError):
    """Fuer diese Aktie fehlen die Daten des laufenden Handelstages.

    Kein Defekt, sondern ein Teilausfall beim Abruf. Die Aktie wird als
    Verarbeitungsfehler gefuehrt statt auf altem Stand gescreent.
    """


class BlockedSeriesError(RuntimeError):
    """Die gespeicherte Kursreihe dieser Aktie laesst sich nicht fortsetzen.

    Der Backfill hat festgestellt, dass Bestand und Anbieter nicht mehr auf
    demselben Preisniveau stehen (ADR 0075). Ohne diese Unterscheidung fiele
    die Aktie als ``StaleDataError`` heraus -- richtig, aber mit dem falschen
    Grund, und niemand holte die Reihe neu.
    """


class RunAnalysisUseCase:
    """Bezieht Aktien ueber einen ``MarketDataProvider``, screent jede Aktie
    mit dem freigegebenen Domain-Screener und persistiert das Ergebnis.

    Fehler bei einer einzelnen Aktie werden isoliert: sie fuehren nicht dazu,
    dass der gesamte Lauf abbricht, sondern werden als
    ``StockProcessingError`` erfasst. Scheitert bereits die Aktienliste
    selbst, wird der Lauf als Ganzes ``FAILED``, ohne dass das Screening
    ueberhaupt beginnt.

    Der Earnings-Filter (Doc 10, Paragraph 6.5) laeuft ausschliesslich fuer
    Aktien, die der Screener als ``CANDIDATE`` einstuft. Ein Ausfall des
    Earnings-Anbieters ist kein Verarbeitungsfehler der Aktie -- er ergibt
    ``EarningsFilterStatus.UNKNOWN`` und die Aktie bleibt ein normales
    Ergebnis, statt in ``StockProcessingError`` zu landen (ADR 0017: die
    technische Analyse laeuft unabhaengig vom Earnings-Filter weiter).

    Die deterministische Chartauswertung (Doc 10, Paragraph 6.8) laeuft
    ebenfalls nur fuer Kandidaten, aber **vor** dem Earnings-Filter und
    unabhaengig von dessen Ergebnis: Sie rechnet allein auf der bereits
    geholten Kerzenserie und kann deshalb gar nicht an einer externen Quelle
    scheitern. Reicht die Historie nicht, ist ihr Ergebnis
    ``TechnicalStatus.INSUFFICIENT_DATA`` -- kein Verarbeitungsfehler der
    Aktie.

    Der Research Agent (Doc 10, Paragraph 6.7; ADR 0021, ADR 0023) laeuft
    danach, ausschliesslich fuer Aktien, die zusaetzlich den Earnings-Filter
    mit ``EARNINGS_CLEAR`` bestanden haben. Ein Ausfall des
    Research-Anbieters ist wie beim Earnings-Filter kein Verarbeitungsfehler
    der Aktie -- er ergibt ``ResearchStatus.UNAVAILABLE`` statt eines
    ``StockProcessingError`` (CLAUDE.md: Research darf die technische
    Analyse und das Backtesting nie blockieren).
    """

    def __init__(
        self,
        market_data_provider: MarketDataProvider,
        earnings_provider: EarningsProvider,
        research_provider: ResearchProvider,
        technical_interpreter: TechnicalInterpreter,
        fundamental_data_provider: FundamentalDataProvider,
        analyst_recommendations_provider: AnalystRecommendationsProvider,
        options_data_provider: OptionsDataProvider,
        uow_factory: Callable[[], UnitOfWork],
        candidate_rule_params: CandidateRuleParameters,
        earnings_filter_params: EarningsFilterParameters,
        technical_params: TechnicalAnalysisParameters,
        backtest_params: BacktestParameters,
        scoring_params: ScoringParameters,
        # Ohne Vorgabewert: Fiele die Angabe im Tageslauf weg, meldete er
        # still wieder jeden Kandidaten (ADR 0081).
        min_turning_points: int,
        expected_last_candle: datetime | None = None,
        agent_concurrency: AgentConcurrency | None = None,
        app_version: str = "",
        notifier: Notifier | None = None,
        notify_without_candidates: bool = False,
        market_timezone: str = "America/New_York",
        repeat_suppression: RepeatSuppressionParameters | None = None,
        dashboard_publisher: DashboardPublisher | None = None,
        dashboard_url: str | None = None,
        bereitschaft: Bereitschaft | None = None,
        kerzenvorrat: Kerzenvorrat | None = None,
        export_zeitgrenze: float | None = None,
        gesperrte_reihen: Mapping[str, str] | None = None,
    ) -> None:
        self._market_data_provider = market_data_provider
        # **None heisst: der Backfill ist schon durch** (ADR 0069). So laeuft
        # 'cli screen' unveraendert, und der verzahnte Tageslauf reicht die
        # Wartestelle herein.
        self._bereitschaft = bereitschaft
        self._earnings_provider = earnings_provider
        self._research_provider = research_provider
        self._technical_interpreter = technical_interpreter
        self._fundamental_data_provider = fundamental_data_provider
        self._analyst_recommendations_provider = analyst_recommendations_provider
        self._options_data_provider = options_data_provider
        self._uow_factory = uow_factory
        self._candidate_rule_params = candidate_rule_params
        self._earnings_filter_params = earnings_filter_params
        self._technical_params = technical_params
        self._backtest_params = backtest_params
        self._scoring_params = scoring_params
        self._expected_last_candle = expected_last_candle
        self._agent_concurrency = agent_concurrency or AgentConcurrency()
        self._app_version = app_version
        self._notifier = notifier
        self._notify_without_candidates = notify_without_candidates
        self._market_timezone = market_timezone
        self._dashboard_publisher = dashboard_publisher
        self._kerzenvorrat = kerzenvorrat
        """Wohin die gerechneten Kerzenserien gehen, damit der Export sie
        nicht ein zweites Mal ableitet (ADR 0072). ``None`` heisst: Er
        rechnet sie selbst, wie bisher."""
        self._export_zeitgrenze = export_zeitgrenze
        """Wie lange auf den Exportschritt gewartet wird (ADR 0073).
        ``None`` heisst: unbegrenzt, wie bisher."""
        self._gesperrte_reihen = gesperrte_reihen if gesperrte_reihen is not None else {}
        """Symbol auf Grund: Reihen, die der Backfill dieses Laufs nicht
        fortsetzen durfte (ADR 0075). Im verzahnten Tageslauf fuellt sie sich
        **waehrend** der Analyse -- deshalb wird erst hinter der Wartestelle
        hineingesehen, und deshalb wird hier nicht kopiert."""
        self._dashboard_url = dashboard_url
        self._repeat_suppression = repeat_suppression
        """``None`` heisst Sperre aus -- fuer manuelle Aufrufer und Tests,
        die keinen Bestand kennen. Der Tageslauf reicht die konfigurierten
        Parameter herein (ADR 0054)."""
        self._min_turning_points = min_turning_points
        """Ab wie vielen Wende-Punkten ein Kandidat gemeldet wird (ADR 0081).
        ``0`` meldet jeden."""

    def _require_expected_candle(self, series: CandleSeries, decision_index: int) -> None:
        """Ist die juengste Kerze die, um die es geht?

        Ohne diese Pruefung entscheidet allein ``len(series) - 1``, und die
        Kerzenreihe kennt keinen Bezug zur Gegenwart. Eine Aktie, deren
        Bestand vor drei Tagen endet, ergaebe damit ein sauber aussehendes
        CANDIDATE oder NOT_CANDIDATE, an dem nichts auf das Alter hinweist --
        genau die Analyse, die aussieht wie die heutige und es nicht ist.

        Der Fall entsteht im automatischen Lauf leicht: Reisst die Verbindung
        zur TWS mitten im Abruf ab, sind einige Aktien frisch und die
        uebrigen von gestern.

        Ohne ``expected_last_candle`` (manueller Lauf, Backtesting) wird nicht
        geprueft -- dort entscheidet der Mensch, welchen Stand er sieht.
        """
        if self._expected_last_candle is None:
            return
        vorhanden = series.candle(decision_index).timestamp
        if vorhanden != self._expected_last_candle:
            raise StaleDataError(
                f"Die juengste Kerze ist {vorhanden.isoformat()}, erwartet wurde "
                f"{self._expected_last_candle.isoformat()}. Fuer diese Aktie fehlen "
                "die Daten des laufenden Handelstages."
            )

    def _ohne_kuerzlich_gemeldete(
        self, stocks: Sequence[Stock], started_at: datetime
    ) -> tuple[Sequence[Stock], frozenset[str]]:
        """Die Wiederholsperre (ADR 0054): kuerzlich voll analysierte Symbole
        verlassen den Lauf, bevor irgendetwas fuer sie gerechnet wird.

        Der zweite Wert nennt die Symbole, deren letzte Analyse unter der
        Meldeschwelle blieb (ADR 0081). Sie bleiben im Lauf, aber nur zur
        Nachpruefung: ``_prepare_stock`` nimmt sie heraus, solange sie die
        Schwelle nicht erreichen. Sonst kaeme eine Aktie, die heute einen und
        uebermorgen drei Punkte hat, nie in die Meldung.

        Der Anker ist die letzte volle Analyse; ein hier unterdruecktes
        Wiederauftreten erzeugt keine neue Analysezeile und verlaengert die
        Sperre deshalb nicht. Die Bars gesperrter Titel fuehrt der Backfill
        weiter nach -- der Ausschluss sitzt bewusst hier und nicht an der
        Watchlist. Das Fenster zaehlt in Kalendertagen der Boersenzeit und
        klammert den laufenden Handelstag aus: Ein Wiederholungslauf
        desselben Tages sieht die Zeilen eines abgebrochenen Laufs nicht
        als Sperre.
        """
        if self._repeat_suppression is None:
            return stocks, frozenset()
        # Vom gespeicherten Startzeitpunkt des Laufs, nicht von jetzt: Genau
        # daraus rekonstruiert die Laufansicht die Sperre spaeter (ADR 0062),
        # und beide sollen dasselbe Fenster sehen -- auch wenn der Abruf der
        # Watchlist ueber Mitternacht dauerte.
        heute = started_at.astimezone(ZoneInfo(self._market_timezone))
        fenster = suppression_window(heute, self._repeat_suppression)
        if fenster is None:
            return stocks, frozenset()
        seit, bis = fenster

        with self._uow_factory() as uow:
            juengste = uow.screening_results.latest_candidate_analyses(since=seit, until=bis)

        nachzupruefen = frozenset(
            symbol for symbol, anker in juengste.items() if anker.below_threshold
        )
        gesperrt = [
            stock
            for stock in stocks
            if stock.symbol in juengste and stock.symbol not in nachzupruefen
        ]
        gesperrte_symbole = {stock.symbol for stock in gesperrt}
        verbleibend = [stock for stock in stocks if stock.symbol not in gesperrte_symbole]
        for stock in gesperrt:
            _logger.info(
                "Wiederholsperre: %s wird uebersprungen -- zuletzt voll analysiert am %s",
                stock.symbol,
                juengste[stock.symbol].evaluated_at.isoformat(),
            )
        if gesperrt:
            _logger.info(
                "Wiederholsperre: %d von %d Symbolen uebersprungen (Fenster %d Tage)",
                len(gesperrt),
                len(stocks),
                self._repeat_suppression.window_days,
            )
        return verbleibend, nachzupruefen

    def execute(self) -> AnalysisRunSummary:
        run = AnalysisRun(id=uuid4(), status=RunStatus.RUNNING, started_at=datetime.now(UTC))
        with self._uow_factory() as uow:
            uow.analysis_runs.add(run)
            uow.commit()

        try:
            stocks = self._market_data_provider.list_stocks()
        except MarketDataProviderError as exc:
            run.status = RunStatus.FAILED
            run.completed_at = datetime.now(UTC)
            # Geschwaerzt schon beim Speichern und nicht erst im Protokoll:
            # Dieses Feld verlaesst das System ueber die Web-API und steht
            # damit jedem im eigenen Netz offen (ADR 0044, ADR 0053). Die
            # Senke faengt nur, was protokolliert wird.
            run.error_message = redact_registered(str(exc))
            with self._uow_factory() as uow:
                uow.analysis_runs.update(run)
                uow.commit()
            return AnalysisRunSummary(run=run)

        stocks, nachzupruefen = self._ohne_kuerzlich_gemeldete(stocks, run.started_at)

        # Die GEFILTERTE Zahl (ADR 0054): Der Laufdatensatz beschreibt, was
        # der Lauf gerechnet hat -- completion_ratio, Meldungstext und die
        # Zeilenzahl in screening_results bleiben damit konsistent.
        run.number_of_stocks = len(stocks)
        run.status = RunStatus.SCREENING
        with self._uow_factory() as uow:
            uow.analysis_runs.update(run)
            uow.commit()

        # Phase 1 (sequentiell, schnell): Screening und Earnings-Filter je
        # Aktie. Phase 2 (nebenlaeufig): die deutlich langsameren
        # Research-Aufrufe fuer alle Kandidaten mit EARNINGS_CLEAR auf
        # einmal. Phase 3 (sequentiell): Persistenz in der urspruenglichen
        # Aktienreihenfolge -- fuer Aufrufer wie CLI/Frontend bleibt die
        # Reihenfolge von ``outcomes``/``errors`` unveraendert, unabhaengig
        # davon, welche Recherche zuerst fertig wurde.
        with gemessen(_logger, "phase_1_screening", aktien=len(stocks)) as messwerte:
            screened = [
                self._prepare_stock(stock, nur_ab_schwelle=stock.symbol in nachzupruefen)
                for stock in stocks
            ]
            messwerte["kandidaten"] = sum(
                1
                for item in screened
                if isinstance(item, _PreparedOutcome)
                and item.result.status == ScreeningStatus.CANDIDATE
            )

        # **Hier und nicht spaeter** (ADR 0072): Der Export zeichnet gleich
        # je Aktie einen Chart und leitete dafuer dieselbe Serie ein zweites
        # Mal ab -- aus denselben Bars, mit denselben Parametern, zum selben
        # Ergebnis. Die Serien haelt der Lauf ohnehin bis zum Schluss, weil
        # Phase 1b Kurs und Datum der Entscheidungskerze daraus nimmt; der
        # Vorrat verweist auf dieselben Objekte und kostet keinen Speicher.
        if self._kerzenvorrat is not None:
            for item in screened:
                if not isinstance(item, _PreparedError):
                    self._kerzenvorrat.lege_ab(item.stock.symbol, item.series)

        prepared = [item for item in screened if not isinstance(item, _StillSuppressed)]
        if len(prepared) < len(screened):
            # Wer nachgeprueft und nicht wieder aufgenommen wurde, gilt weiter
            # als gesperrt und zaehlt deshalb nicht als gerechnet (ADR 0081).
            run.number_of_stocks = len(prepared)
            _logger.info(
                "Wiederholsperre: %d nicht gemeldete Symbole nachgeprueft, %d bleiben unter "
                "der Meldeschwelle",
                sum(1 for stock in stocks if stock.symbol in nachzupruefen),
                len(screened) - len(prepared),
            )

        with gemessen(_logger, "phase_1b_optionen") as messwerte:
            messwerte["kandidaten"] = self._evaluate_options_for_candidates(prepared)

        with gemessen(_logger, "phase_2_agenten"):
            self._run_agents_concurrently(prepared)

        outcomes: list[StockScreeningOutcome] = []
        errors: list[StockProcessingError] = []

        with gemessen(_logger, "phase_3_persistenz", aktien=len(prepared)):
            for item in prepared:
                if isinstance(item, _PreparedError):
                    errors.append(self._persist_error(run, item.stock, item.exc))
                    continue
                try:
                    outcomes.append(self._persist_outcome(run, item))
                except Exception as exc:  # Fehlerisolation je Aktie (Doc 10)
                    errors.append(self._persist_error(run, item.stock, exc))

        run.candidates_found = sum(
            1 for outcome in outcomes if outcome.result.status == ScreeningStatus.CANDIDATE
        )
        run.completed_at = datetime.now(UTC)
        if not errors:
            run.status = RunStatus.COMPLETED
        elif outcomes:
            run.status = RunStatus.PARTIALLY_COMPLETED
        else:
            run.status = RunStatus.FAILED

        with self._uow_factory() as uow:
            uow.analysis_runs.update(run)
            uow.commit()

        summary = AnalysisRunSummary(run=run, outcomes=tuple(outcomes), errors=tuple(errors))
        # **Beide ausserhalb von ``completed_at``** und deshalb aus der
        # Datenbank allein nicht voneinander zu trennen: Der Laufdatensatz
        # gilt oben bereits als abgeschlossen (ADR 0024, ADR 0060).
        with gemessen(_logger, "meldung"):
            self._notify(summary)
        with gemessen(_logger, "dashboard_export"):
            self._publish_dashboard()
        return summary

    def _notify(self, summary: AnalysisRunSummary) -> None:
        """Die kompakte Zusammenfassung an den Kanal (ADR 0040).

        Nur wenn ein Notifier hineingereicht wurde -- der Tageslauf tut das,
        ein manuelles ``cli screen`` nicht. Ein unerreichbarer Kanal darf den
        Lauf nicht nachtraeglich scheitern lassen (ADR 0024): Er ist eine
        Systemgrenze, und das Ergebnis steht zu diesem Zeitpunkt bereits in
        der Datenbank.
        """
        if self._notifier is None:
            return
        zu_melden = any(outcome.belongs_in_notification for outcome in summary.outcomes)
        if not zu_melden and not self._notify_without_candidates:
            return
        try:
            # Auch das Rendern gehoert hinein: Der Docstring sagt, dass der
            # Kanal den Lauf nicht nachtraeglich scheitern laesst, und das
            # Ergebnis steht zu diesem Zeitpunkt bereits in der Datenbank.
            betreff, text = render_notification(
                summary,
                timezone=self._market_timezone,
                dashboard_url=self._dashboard_url,
                min_turning_points=self._min_turning_points,
            )
            self._notifier.send(betreff, text)
        except NotifierError as error:
            _logger.error("Ergebnismeldung ging nicht raus: %s", error)
        except Exception:
            _logger.exception("Ergebnismeldung liess sich nicht erzeugen")

    def _publish_dashboard(self) -> None:
        """Der Snapshot fuer das Dashboard ausserhalb des Servers (ADR 0060).

        **Nach der Meldung und mit derselben Isolation wie sie.** Der Lauf ist
        an dieser Stelle fertig und sein Ergebnis steht in der Datenbank; ein
        Export, der nicht schreiben kann, darf daraus keinen gescheiterten
        Lauf machen. Er meldet sich stattdessen -- ein Dashboard, das
        stillschweigend auf gestrigen Zahlen stehen bleibt, waere der
        gefaehrlichere Ausgang.

        Die zweite Nachricht ist Absicht und keine Verdopplung: Die
        Ergebnismeldung ist zu diesem Zeitpunkt bereits raus, und sie
        nachtraeglich zu aendern hiesse, sie zurueckzuhalten, bis der Export
        durch ist. Sie enthaelt keine Inhalte (ADR 0040), nur den Hinweis.

        **Drei Ausgaenge, drei Meldungen** (ADR 0060, E4). Sie sagen
        verschiedene Dinge, und ein gemeinsamer Text waere in zwei von drei
        Faellen falsch: Beim Schreibfehler steht auf dem Server dasselbe wie
        draussen, beim Upload-Fehler ist der Server voraus, und beim Befund
        zu den Vorschau-Adressen ist alles hinausgegangen -- nur eben zu
        sichtbar.
        """
        if self._dashboard_publisher is None:
            return
        try:
            self._sende_snapshot()
        except DashboardExportTimeoutError as error:
            _logger.error("Dashboard-Export nicht abgewartet: %s", error)
            self._melde_exportfehler(
                "Dashboard-Export dauert zu lange",
                "Der Lauf ist abgeschlossen und gemeldet. Der Export lief noch, als seine "
                "Zeitgrenze ablief, und wurde nicht abgewartet. Ob er noch durchgekommen "
                "ist, ist nicht bekannt -- das Dashboard zeigt entweder den neuen oder "
                "den vorigen Stand. Ein Export von Hand ist bis zu einer Stunde lang "
                "gesperrt; so lange braucht die liegengebliebene Sperrdatei, bis sie "
                "verfaellt.",
            )
        except DashboardPreviewUrlError as error:
            _logger.error("Dashboard gesendet, Vorschau-Adressen aktiv: %s", error)
            self._melde_exportfehler(
                "Dashboard: Vorschau-Adressen aktiv",
                "Der Snapshot ist beim Anbieter angekommen, aber es wurden "
                "Vorschau-Adressen vergeben. Aeltere Fassungen waeren darueber "
                "erreichbar. Einzelheiten stehen im Protokoll des Servers.",
            )
        except DashboardUploadError as error:
            _logger.error("Dashboard geschrieben, nicht gesendet: %s", error)
            self._melde_exportfehler(
                "Dashboard nicht gesendet",
                "Der Lauf ist abgeschlossen und der Snapshot geschrieben, aber "
                "nicht zum Anbieter gesendet. Draussen steht weiter der vorige "
                "Stand; Einzelheiten stehen im Protokoll des Servers.",
            )
        except DashboardPublisherError as error:
            _logger.error("Dashboard nicht aktualisiert: %s", error)
            self._melde_exportfehler(*_EXPORT_NICHT_GESCHRIEBEN)
        except Exception:
            _logger.exception("Dashboard-Export abgebrochen")
            self._melde_exportfehler(*_EXPORT_NICHT_GESCHRIEBEN)

    def _sende_snapshot(self) -> None:
        """Der Exportschritt -- aber nicht laenger als seine Zeitgrenze (ADR 0073).

        **Die Grenze sitzt an der Naht und nicht im Mechanismus.** Der Schritt
        besteht aus mehreren Teilen -- den Datenbaum rechnen, ihn schreiben,
        die Oberflaeche bauen, alles hochladen --, und Bau wie Upload haben
        ihre eigenen Fristen. Was keine der beiden abdeckt, ist das Rechnen,
        und genau dort ist es am 2026-09-23 stehen geblieben. Eine Grenze um
        den ganzen Schritt deckt alle vier ab, ohne durch jeden einzelnen
        hindurchgereicht zu werden.

        **Der Faden wird abgehaengt, nicht abgebrochen**, und das ist hier
        ungefaehrlich: Der Schreiber legt jede Datei erst vollstaendig
        daneben und schiebt sie dann an ihren Platz (``os.replace``) -- ein
        halb geschriebener Baum entsteht nicht. Die Zustandsdatei schreibt er
        erst ganz am Ende, ein falscher Stand kann also nicht zurueckbleiben.
        Die Sperrdatei des Exports verfaellt von selbst. Kommt der Faden doch
        noch durch, ist das Ergebnis vollstaendig und richtig -- nur hat es
        niemand mehr abgewartet.

        **Warum ueberhaupt gewartet und nicht abgebrochen wird:** Der Lauf
        ist an dieser Stelle fertig, sein Ergebnis steht in der Datenbank und
        ist gemeldet. Was hier noch schiefgeht, darf ihn nicht nachtraeglich
        scheitern lassen -- dieselbe Regel wie fuer die uebrigen drei
        Ausgaenge. Der Unterschied ist nur, dass dieser hier den Lauf nicht
        bloss scheitern lassen, sondern ihn *anhalten* koennte: Am
        2026-09-23 blieb er auf ``running``, hielt seine Sperre, und weil die
        Ueberfaelligkeitsmeldung innerhalb dieser Sperre laeuft, meldete sechs
        Handelstage lang niemand etwas.
        """
        if self._dashboard_publisher is None:  # pragma: no cover -- oben geprueft
            return
        if self._export_zeitgrenze is None:
            self._dashboard_publisher.publish()
            return

        veroeffentlicher = self._dashboard_publisher
        gescheitert: list[BaseException] = []

        def sende() -> None:
            try:
                veroeffentlicher.publish()
            except BaseException as fehler:
                gescheitert.append(fehler)

        faden = threading.Thread(target=sende, name="dashboard-export", daemon=True)
        faden.start()
        faden.join(self._export_zeitgrenze)
        if faden.is_alive():
            raise DashboardExportTimeoutError(
                f"Der Dashboard-Export laeuft seit {self._export_zeitgrenze:.0f} s "
                "und wird nicht laenger abgewartet."
            )
        if gescheitert:
            # Unveraendert weitergereicht: Die vier Ausgaenge oben
            # unterscheiden nach Fehlerart, und ein eingepackter Fehler
            # fiele in den falschen.
            raise gescheitert[0]

    def _melde_exportfehler(self, betreff: str, text: str) -> None:
        """Der Hinweis auf einen Snapshot, der nicht ankam.

        Auch hier gilt, was fuer die Ergebnismeldung gilt: Ein
        unerreichbarer Kanal darf den Lauf nicht scheitern lassen. Zwei
        ineinander verschachtelte Systemgrenzen, und keine von beiden haelt
        den Lauf an.

        Betreff und Text kommen von aussen, weil die Lage ueber sie
        entscheidet -- **keiner der drei nennt Inhalte oder einen Link**
        (ADR 0040), und keiner nennt die Adresse des Dashboards.
        """
        if self._notifier is None:
            return
        try:
            self._notifier.send(betreff, text)
        except NotifierError as error:
            _logger.error("Hinweis auf den Exportfehler ging nicht raus: %s", error)
        except Exception:
            # Auch alles, was der Kanal nicht zugesagt hat. Die Zusage lautet,
            # dass keine der beiden Systemgrenzen den Lauf anhaelt -- sie darf
            # nicht an der Disziplin eines Adapters haengen, der heute sauber
            # einhuellt und morgen vielleicht nicht mehr.
            _logger.exception("Hinweis auf den Exportfehler liess sich nicht senden")

    def _prepare_stock(
        self, stock: Stock, *, nur_ab_schwelle: bool = False
    ) -> _PreparedItem | _StillSuppressed:
        """Screening und Earnings-Filter fuer eine Aktie -- ohne Research
        (folgt nebenlaeufig in ``_run_agents_concurrently``) und ohne
        Persistenz (folgt sequentiell in ``_persist_outcome``).

        ``nur_ab_schwelle`` ist die Nachpruefung unter der Wiederholsperre
        (ADR 0081): Ohne Kandidat ab der Meldeschwelle endet sie, bevor ein
        Anbieter gefragt wird."""
        try:
            if self._bereitschaft is not None:
                # Der Backfill legt die Bars dieses Symbols gerade erst ab.
                # Kommt es nicht mehr, wird trotzdem gerechnet -- auf dem
                # Bestand, den es gibt. Ob der aktuell genug ist, entscheidet
                # ``_require_expected_candle`` eine Zeile weiter.
                self._bereitschaft.warte_auf(stock.symbol)
            sperrgrund = self._gesperrte_reihen.get(stock.symbol)
            if sperrgrund is not None:
                raise BlockedSeriesError(sperrgrund)
            with gemessen(_logger, "kerzenserie", symbol=stock.symbol):
                series = self._market_data_provider.get_candle_series(stock)
            decision_index = len(series) - 1
            self._require_expected_candle(series, decision_index)
            result = evaluate_candidate(series, decision_index, self._candidate_rule_params)
            evaluated_at = datetime.now(UTC)

            turning_points: TurningPointsRating | None = None
            if result.status == ScreeningStatus.CANDIDATE:
                turning_points = rate_turning_points(
                    series, decision_index, notification_threshold=self._min_turning_points
                )
            if nur_ab_schwelle and (turning_points is None or turning_points.below_threshold):
                return _StillSuppressed(stock=stock, series=series)

            technical: TechnicalSnapshot | None = None
            fundamentals: FundamentalSnapshot | None = None
            analysts: AnalystRecommendations | None = None
            earnings: EarningsFilterResult | None = None
            backtest = BacktestComputation(results=(), episodes=())
            needs_research = False
            if result.status == ScreeningStatus.CANDIDATE:
                # Bewusst vor dem Earnings-Filter und unabhaengig von dessen
                # Ergebnis: Die Chartauswertung rechnet ausschliesslich auf
                # der ohnehin geholten Kerzenserie. Sie hinter den Filter zu
                # haengen wuerde sie ohne Not von einer externen Quelle
                # abhaengig machen, die ausfallen kann (CLAUDE.md:
                # Analysemodule sind entkoppelt).
                technical = compute_technical_snapshot(
                    series, decision_index, self._technical_params, evaluated_at
                )
                # Aus demselben Grund und auf derselben Kerzenserie: Der
                # Backtest rechnet ohne Netz (ADR 0038).
                backtest = self._evaluate_backtest(stock, series, evaluated_at)
                # Der Kurs der letzten **abgeschlossenen** Kerze, genau der,
                # auf dem Screening und Chartauswertung stehen (ADR 0035,
                # Entscheidung 2). Das Fundamentalmodul beschafft keinen
                # eigenen und leitet keinen ab.
                fundamentals = self._evaluate_fundamentals(
                    stock, series.candles[decision_index].close
                )
                # Ebenfalls unabhaengig vom Earnings-Filter und vom Research
                # Agent: Berichtspunkt 9 soll auch dann stehen, wenn die
                # Recherche ausgefallen ist (ADR 0043).
                analysts = self._evaluate_analyst_recommendations(stock, evaluated_at)
                earnings = self._evaluate_earnings(
                    stock, series.candles[decision_index].timestamp.date(), evaluated_at
                )
                # **Die Optionsanalyse folgt erst danach** (ADR 0069):
                # Sie ist der einzige Teil dieser Schleife, der die TWS
                # anfasst, und sie benutzt dieselbe Verbindung wie der
                # Backfill. Solange der laeuft, wuerde jeder Wechsel
                # zwischen beiden Threads die Verbindung verwerfen und neu
                # aufbauen.
                needs_research = earnings.status == EarningsFilterStatus.EARNINGS_CLEAR

            return _PreparedOutcome(
                stock=stock,
                series=series,
                result=result,
                decision_index=decision_index,
                evaluated_at=evaluated_at,
                turning_points=turning_points,
                technical=technical,
                fundamentals=fundamentals,
                analysts=analysts,
                earnings=earnings,
                # Phase 1b traegt sie nach, hinter dem Backfill (ADR 0069).
                options=None,
                backtest=backtest,
                needs_research=needs_research,
            )
        except Exception as exc:  # Fehlerisolation je Aktie (Doc 10)
            return _PreparedError(stock=stock, exc=exc)

    def _evaluate_options_for_candidates(self, prepared: list[_PreparedItem]) -> int:
        """Phase 1b: die Optionsanalyse aller Kandidaten, hinter dem Backfill.

        **Erst wenn der Backfill die TWS-Verbindung freigegeben hat**
        (ADR 0069, Punkt 2). Die Analyse kann vor ihm fertig sein -- sie
        ueberspringt die Titel der Wiederholsperre, er fuehrt sie bewusst
        weiter nach (ADR 0054).

        Die Eingaben sind dieselben wie zuvor: der Kurs der letzten
        abgeschlossenen Kerze, die deterministisch ermittelten Zonen und der
        naechste Berichtstermin -- alle drei als optionale Eingabe, keine
        davon hier ermittelt (CLAUDE.md, die drei gerichteten Kopplungen).
        Nur der Zeitpunkt des Abrufs hat sich verschoben.
        """
        if self._bereitschaft is not None:
            self._bereitschaft.warte_auf_ende()

        anzahl = 0
        for stelle, item in enumerate(prepared):
            if not isinstance(item, _PreparedOutcome):
                continue
            if item.result.status != ScreeningStatus.CANDIDATE:
                continue
            anzahl += 1
            kerze = item.series.candles[item.decision_index]
            try:
                item.options = self._evaluate_options(
                    item.stock,
                    price=kerze.close,
                    as_of=kerze.timestamp.date(),
                    technical=item.technical,
                    earnings=item.earnings,
                )
            except Exception as exc:  # Fehlerisolation je Aktie (Doc 10)
                # **Die Aktie wird zum Fehler, nicht nur zur Warnung.** Ein
                # Ausfall des Anbieters ist bereits in ``_evaluate_options``
                # gefangen und ergibt dort ein fehlendes Feld; was bis
                # hierher durchkommt, ist ein Programmfehler und soll
                # sichtbar werden. Genau so verhielt es sich, solange die
                # Optionsanalyse noch in ``_prepare_stock`` stand -- die
                # Verschiebung nach Phase 1b (ADR 0069) darf daran nichts
                # aendern.
                prepared[stelle] = _PreparedError(stock=item.stock, exc=exc)
        return anzahl

    def _run_agents_concurrently(self, prepared: list[_PreparedItem]) -> None:
        """Phase 2: die langsamen Modellaufrufe, alle auf einmal.

        **Je Agent ein eigener Pool** (ADR 0037, Risiko R9). Bei einem
        gemeinsamen Pool belegte eine haengende Recherche bis zu
        ``research.request_timeout_seconds`` (900 s) einen der vier Plaetze,
        waehrend die Einordnungen warteten -- die Sekunden dauern. Ein realer
        Recherche-Aufruf braucht rund 15 Minuten (Messung 2026-08-24), die
        Grenze war also nicht theoretisch.

        Zugewiesen wird ausschliesslich im Hauptthread aus ``as_completed``
        heraus -- die Arbeiter schreiben nichts.
        """
        auftraege: list[tuple[_PreparedOutcome, _Agentenart]] = []
        for item in prepared:
            if not isinstance(item, _PreparedOutcome):
                continue
            if item.needs_research:
                auftraege.append((item, "research"))
            # Anders als Research haengt die Einordnung an keinem anderen
            # Modul: Sie laeuft fuer jeden Kandidaten mit auswertbarer
            # Chartlage, auch bei nahem Earnings-Termin (CLAUDE.md:
            # Analysemodule sind entkoppelt; ADR 0026).
            if item.technical is not None:
                auftraege.append((item, "technical"))

        if not auftraege:
            return

        nach_art: dict[_Agentenart, list[_PreparedOutcome]] = {"research": [], "technical": []}
        for item, art in auftraege:
            nach_art[art].append(item)

        # ExitStack statt geschachtelter with-Bloecke: Beide Pools muessen
        # offen sein, waehrend ``as_completed`` ueber die Auftraege beider
        # laeuft. Geschachtelt liefe der aeussere Pool sonst leer, bis der
        # innere fertig ist -- genau die Serialisierung, die R9 beseitigt.
        with contextlib.ExitStack() as stack:
            futures: dict[
                concurrent.futures.Future[ResearchReport | TechnicalAssessment],
                tuple[_PreparedOutcome, _Agentenart],
            ] = {}
            for art, posten in nach_art.items():
                if not posten:
                    continue
                executor = stack.enter_context(
                    concurrent.futures.ThreadPoolExecutor(
                        max_workers=min(self._agent_concurrency.fuer(art), len(posten)),
                        thread_name_prefix=f"agent-{art}",
                    )
                )
                for item in posten:
                    futures[executor.submit(self._agent_result, item, art)] = (item, art)

            for future in concurrent.futures.as_completed(futures):
                item, art = futures[future]
                try:
                    self._assign_agent_result(item, art, future.result())
                except Exception:
                    # ``_agent_result`` faengt bereits alles ab; hier bliebe
                    # nur ein Ausfall des Executors selbst. Auch der darf das
                    # Screening-Ergebnis nicht kosten.
                    _logger.exception(
                        "Nebenlaeufiger Agentenlauf (%s) fuer %s ist ausgefallen",
                        art,
                        item.stock.symbol,
                    )
                    self._assign_agent_result(
                        item, art, self._unavailable_result(item, art, "provider_error")
                    )

    def _agent_result(
        self, item: _PreparedOutcome, art: _Agentenart
    ) -> ResearchReport | TechnicalAssessment:
        """Laeuft im Arbeitsthread und **liefert** nur -- er schreibt nichts.

        Die Zuweisung bleibt dem Hauptthread vorbehalten
        (``_assign_agent_result``). Bei zwei Auftragsarten je Aktie schrieben
        sonst zwei Threads in dasselbe Objekt; dass sie verschiedene Felder
        traefen, waere eine Zusicherung, die man beim naechsten Agenten
        vergisst.
        """
        if art == "research":
            return self._evaluate_research(item.stock, item.evaluated_at)
        assert item.technical is not None
        return self._evaluate_technical_assessment(item.stock, item.technical, item.evaluated_at)

    @staticmethod
    def _assign_agent_result(
        item: _PreparedOutcome,
        art: _Agentenart,
        ergebnis: ResearchReport | TechnicalAssessment,
    ) -> None:
        if isinstance(ergebnis, ResearchReport):
            item.research = ergebnis
        else:
            item.technical_assessment = ergebnis

    def _unavailable_result(
        self, item: _PreparedOutcome, art: _Agentenart, reason: str
    ) -> ResearchReport | TechnicalAssessment:
        if art == "research":
            return self._unavailable_research(item.evaluated_at, reason)
        return self._unavailable_assessment(item.evaluated_at, reason, item.technical)

    def _bewertung(
        self, item: _PreparedOutcome
    ) -> tuple[ScoreResult | None, ScoreResult | None, RecommendationResult | None]:
        """Beide Scores und die Empfehlungsstufe aus dem, was schon gerechnet
        ist (Doc 09; ADR 0041, ADR 0046).

        **Nur fuer Kandidaten** -- ueber die uebrigen wird nicht berichtet,
        und ein Score fuer eine Aktie, die kein Kandidat ist, beantwortete
        eine Frage, die niemand gestellt hat.

        Ohne Fehlerisolation und ohne Netz: Das ist reine Rechnung auf
        bereits vorliegenden Werten. Eine fehlende Eingabe ergibt eine
        fehlende Komponente, keine Ausnahme -- und unterhalb der
        Mindestabdeckung ``INSUFFICIENT_DATA`` statt einer Zahl.
        """
        if item.result.status is not ScreeningStatus.CANDIDATE:
            return None, None, None
        swing = compute_swing_score(
            item.result,
            backtest=item.backtest.results,
            assessment=item.technical_assessment,
            analysts=item.analysts,
            options=item.options,
            parameters=self._scoring_params,
        )
        investment = compute_long_term_score(item.fundamentals, parameters=self._scoring_params)
        empfehlung = derive_recommendation(
            swing=swing,
            investment=investment,
            false_signal_risk=(
                item.technical_assessment.false_signal_risk
                if item.technical_assessment is not None
                else None
            ),
            earnings_status=item.earnings.status if item.earnings is not None else None,
            parameters=self._scoring_params,
        )
        return swing, investment, empfehlung

    def _persist_outcome(self, run: AnalysisRun, item: _PreparedOutcome) -> StockScreeningOutcome:
        swing_score, investment_score, empfehlung = self._bewertung(item)
        outcome = StockScreeningOutcome(
            analysis_run_id=run.id,
            stock=item.stock,
            result=item.result,
            decision_candle_index=item.decision_index,
            evaluated_at=item.evaluated_at,
            signal_rule_version=SIGNAL_RULE_VERSION,
            turning_points=item.turning_points,
            technical=item.technical,
            fundamentals=item.fundamentals,
            analysts=item.analysts,
            technical_assessment=item.technical_assessment,
            earnings=item.earnings,
            options=item.options,
            research=item.research,
            backtest=item.backtest.results,
            swing_score=swing_score,
            investment_score=investment_score,
            recommendation=empfehlung,
        )
        bericht = self._build_report(outcome)
        with self._uow_factory() as uow:
            uow.stocks.add(item.stock)
            uow.screening_results.add(outcome)
            # In derselben Transaktion wie das Screening-Ergebnis: Beide
            # gehoeren zu demselben Lauf und derselben Kerze, eines ohne das
            # andere waere ein halber Datensatz (ADR 0038).
            for backtest_result in item.backtest.results:
                uow.backtest_results.add(backtest_result, run.id)
            # Die Episoden hinter den Kennzahlen, in derselben Transaktion
            # und aus derselben Rechnung (ADR 0061).
            uow.backtest_results.add_episodes(item.backtest.episodes, run.id)
            if bericht is not None:
                uow.stock_reports.add(bericht)
            uow.commit()
        return outcome

    def _build_report(self, outcome: StockScreeningOutcome) -> StockReport | None:
        """Der Bericht zu einem Kandidaten -- oder ``None``.

        Nur fuer Kandidaten (ADR 0039): Ueber sie wird berichtet, ueber die
        uebrigen nicht. Ein Lauf ohne Kandidaten hinterlaesst keine Berichte;
        gespeichert wird er trotzdem, in ``analysis_runs``.

        **Ausserhalb der Transaktion und mit eigener Fehlerisolation.** Der
        Bericht ist ein abgeleitetes Artefakt: Er fuehrt zusammen, was schon
        gerechnet ist. Scheitert das Zusammenfuehren -- etwa weil ein
        Teilergebnis ein Feld traegt, das die Dokumenterzeugung nicht kennt --,
        darf das nicht das deterministische Screening-Ergebnis kosten, das
        daneben steht. Es waere genau die Kopplung, die CLAUDE.md ausschliesst.
        """
        if outcome.result.status != ScreeningStatus.CANDIDATE:
            return None
        try:
            bericht = build_report(
                outcome, created_at=datetime.now(UTC), app_version=self._app_version
            )
            # Eine Vorprobe, deren Ergebnis verworfen wird: Das Repository
            # bildet das Dokument selbst, aber erst **innerhalb** der
            # Transaktion -- ein Fehler dabei risse das Screening-Ergebnis mit.
            # Hier faellt er vorher auf und kostet nur den Bericht. Der Preis
            # ist ein zweiter Durchlauf je Kandidat.
            as_document(bericht)
        except Exception:
            _logger.exception(
                "Bericht fuer %s liess sich nicht erzeugen -- das Screening-Ergebnis "
                "bleibt davon unberuehrt",
                outcome.stock.symbol,
            )
            return None
        return bericht

    def _persist_error(
        self, run: AnalysisRun, stock: Stock, exc: Exception
    ) -> StockProcessingError:
        error = StockProcessingError(
            analysis_run_id=run.id,
            stock_symbol=stock.symbol,
            message=redact_registered(str(exc)),
            occurred_at=datetime.now(UTC),
        )
        with self._uow_factory() as uow:
            uow.processing_errors.add(error)
            uow.commit()
        return error

    def _evaluate_backtest(
        self, stock: Stock, series: CandleSeries, evaluated_at: datetime
    ) -> BacktestComputation:
        """Die historische Signalstatistik einer bereits qualifizierten Aktie
        (Doc 10, Paragraph 7; ADR 0038).

        Reine Domain-Rechnung auf der schon geladenen Kerzenserie -- kein
        Netz, keine externe Quelle.

        Gefangen wird ausschliesslich der eine dokumentierte Fall: Im
        Betrachtungsfenster liegt keine Kerze, dann gibt es keine Statistik
        und der Bericht weist Punkt 5 als Luecke aus. Jeder andere Fehler
        waere ein Programmfehler und schlaegt bewusst in die Fehlerisolation
        je Aktie durch, statt still zu verschwinden.
        """
        try:
            with gemessen(_logger, "backtest", symbol=stock.symbol):
                return compute_backtest(
                    series,
                    stock_id=stock.id,
                    candidate_params=self._candidate_rule_params,
                    backtest_params=self._backtest_params,
                    signal_rule_version=SIGNAL_RULE_VERSION,
                    evaluated_at=evaluated_at,
                )
        except ValueError as error:
            _logger.warning(
                "Keine historische Signalstatistik fuer %s: %s", stock.symbol, error
            )
            return BacktestComputation(results=(), episodes=())

    def _evaluate_fundamentals(self, stock: Stock, price: float) -> FundamentalSnapshot | None:
        """Die Fundamentalkennzahlen einer bereits qualifizierten Aktie.

        Der Ausfall wird **hier** gefangen und nicht im umgebenden
        Fehlerisolations-Block. Der Unterschied ist der ganze Zweck der
        Methode: Dort wuerde eine Ausnahme die Aktie als Ganzes in einen
        ``StockProcessingError`` verschieben und Screening, Chartauswertung
        und Earnings-Filter gleich mit wegwerfen. Ein nicht erreichbares
        EDGAR ist aber ein normaler Betriebszustand (ADR 0035, Entscheidung
        3; Muster ``_evaluate_earnings``).

        Es entsteht dann kein Ersatzwert und kein Platzhalter -- das Feld
        bleibt leer.
        """
        try:
            with gemessen(_logger, "fundamentaldaten", symbol=stock.symbol):
                return self._fundamental_data_provider.fundamentals(stock, price=price)
        except FundamentalDataProviderError as error:
            _logger.warning("Fundamentaldaten fuer %s nicht verfuegbar: %s", stock.symbol, error)
            return None

    def _evaluate_options(
        self,
        stock: Stock,
        *,
        price: float,
        as_of: date,
        technical: TechnicalSnapshot | None,
        earnings: EarningsFilterResult | None,
    ) -> OptionsAnalysis | None:
        """Die Put-Vorschlaege einer bereits qualifizierten Aktie (ADR 0048).

        Fehlerbehandlung nach dem Muster ``_evaluate_fundamentals``: Ein
        Ausfall wird **hier** gefangen und nicht im umgebenden
        Fehlerisolations-Block. Eine nicht angemeldete TWS ist ein normaler
        Betriebszustand (ADR 0014, E2); dort verschoebe sie die Aktie als
        Ganzes in einen ``StockProcessingError`` und wuerfe Screening,
        Chartauswertung und Backtest gleich mit weg.

        ``price`` ist der Schluss der letzten **abgeschlossenen** Kerze --
        derselbe, auf dem Screening, Chartauswertung und Fundamentalbewertung
        stehen. Die Optionsanalyse beschafft keinen eigenen.

        Zonen und Earnings-Termin sind die beiden **optionalen, nicht
        blockierenden** Eingaben (CLAUDE.md, erste und dritte gerichtete
        Kopplung). Fehlt eines von beidem, bleiben genau die davon
        abhaengigen Felder leer.
        """
        try:
            with gemessen(_logger, "optionsanalyse", symbol=stock.symbol):
                return self._options_data_provider.options(
                    stock,
                    price=price,
                    as_of=as_of,
                    zones=technical.zones if technical is not None else (),
                    next_earnings_date=(
                        earnings.next_earnings_date if earnings is not None else None
                    ),
                )
        except OptionsDataProviderError as error:
            _logger.warning("Optionsdaten fuer %s nicht verfuegbar: %s", stock.symbol, error)
            return None

    def _evaluate_analyst_recommendations(
        self, stock: Stock, evaluated_at: datetime
    ) -> AnalystRecommendations:
        """Die Analystenempfehlungen einer bereits qualifizierten Aktie.

        Fehlerbehandlung nach dem Muster ``_evaluate_earnings``: Ein Ausfall
        des Anbieters wird **hier** abgefangen und nicht im umgebenden
        Fehlerisolations-Block. Dort verschoebe er die Aktie als Ganzes in
        einen ``StockProcessingError`` und wuerfe Screening, Chartauswertung
        und Backtest gleich mit weg.

        Anders als ``_evaluate_fundamentals`` gibt diese Methode nie ``None``
        zurueck: Ein Ausfall ist ``UNAVAILABLE`` mit Grund. "Nicht abgefragt"
        und "abgefragt, keine Antwort" sind verschiedene Aussagen, und der
        Bericht soll sie unterscheiden koennen (ADR 0043).
        """
        try:
            with gemessen(_logger, "analystenvoten", symbol=stock.symbol):
                return self._analyst_recommendations_provider.recommendations(stock)
        except AnalystRecommendationsFormatError as error:
            # Der Anbieter war erreichbar, seine Antwort aber nicht lesbar.
            # Ein eigener Grund, weil das etwas anderes ueber die Datenlage
            # sagt als ein Ausfall -- dieselbe Unterscheidung wie beim
            # Earnings-Filter.
            _logger.warning(
                "Analystenempfehlungen fuer %s nicht auswertbar: %s", stock.symbol, error
            )
            return AnalystRecommendations(
                status=AnalystRecommendationStatus.UNAVAILABLE,
                evaluated_at=evaluated_at,
                reason="invalid_data",
            )
        except AnalystRecommendationsProviderError as error:
            _logger.warning(
                "Analystenempfehlungen fuer %s nicht verfuegbar: %s", stock.symbol, error
            )
            return AnalystRecommendations(
                status=AnalystRecommendationStatus.UNAVAILABLE,
                evaluated_at=evaluated_at,
                reason="provider_error",
            )

    def _evaluate_earnings(
        self, stock: Stock, as_of: date, evaluated_at: datetime
    ) -> EarningsFilterResult:
        """Wertet den Earnings-Filter fuer eine bereits qualifizierte Aktie aus.

        Ein Ausfall des Anbieters wird hier abgefangen, nicht im aufrufenden
        Fehlerisolations-Block: Er soll ``EarningsFilterStatus.UNKNOWN``
        ergeben, nicht die Aktie als Ganzes in ``StockProcessingError``
        verschieben (ADR 0017).
        """
        try:
            with gemessen(_logger, "earnings_termin", symbol=stock.symbol):
                next_earnings = self._earnings_provider.next_earnings_date(stock)
        except EarningsProviderError as error:
            _logger.warning("Earnings-Termin fuer %s nicht verfuegbar: %s", stock.symbol, error)
            return EarningsFilterResult(
                status=EarningsFilterStatus.UNKNOWN,
                evaluated_at=evaluated_at,
                reason="provider_error",
            )

        try:
            return evaluate_earnings_filter(
                next_earnings, as_of, self._earnings_filter_params, evaluated_at
            )
        except ValueError as exc:
            # Der Anbieter selbst ist erreichbar, seine Antwort aber nicht
            # plausibel auswertbar (z. B. ein Termin vor der Entscheidungskerze).
            # Das ist ein Datenproblem der Quelle, kein Ausfall -- dieselbe
            # Einstufung wie ein Ausfall (ADR 0017), aber mit eigenem Grund.
            _logger.warning(
                "Earnings-Termin fuer %s konnte nicht ausgewertet werden: %s",
                stock.symbol,
                exc,
            )
            return EarningsFilterResult(
                status=EarningsFilterStatus.UNKNOWN,
                evaluated_at=evaluated_at,
                reason="invalid_data",
            )

    def _evaluate_research(self, stock: Stock, evaluated_at: datetime) -> ResearchReport:
        """Wertet den Research Agent fuer eine bereits qualifizierte Aktie aus.

        Fehlerbehandlung nach dem Muster ``_evaluate_earnings``: Ein Ausfall
        des Anbieters wird hier abgefangen, nicht im aufrufenden
        Fehlerisolations-Block -- er soll ``ResearchStatus.UNAVAILABLE``
        ergeben, nicht die Aktie als Ganzes in ``StockProcessingError``
        verschieben (CLAUDE.md, Doc 10: Research darf die technische Analyse
        nie blockieren).

        Anders als bei ``_evaluate_earnings`` uebernimmt ein erfolgreicher
        Bericht **nicht** das uebergebene ``evaluated_at``: Der Anbieter
        stempelt seinen eigenen, tatsaechlichen Bearbeitungszeitpunkt --
        Research ist ein mehrere Gespraechsrunden langer, nebenlaeufig zu
        anderen Aktien laufender Vorgang (siehe
        ``RunAnalysisUseCase._run_agents_concurrently``), keine
        Momentaufnahme wie der Earnings-Filter. ``evaluated_at`` wird nur im
        Fehlerfall unten verwendet, wo kein eigener Zeitpunkt vom Anbieter
        vorliegt.
        """
        try:
            return self._research_provider.research(stock)
        except ResearchProviderError as exc:
            _logger.warning("Research fuer %s konnte nicht abgerufen werden: %s", stock.symbol, exc)
            return self._unavailable_research(evaluated_at, "provider_error")
        except Exception as exc:
            # Ein Anbieter, der entgegen seinem Vertrag eine rohe Exception
            # wirft, darf das fertige Screening-Ergebnis nicht mitreissen --
            # das waere genau die Kopplung, die CLAUDE.md ausschliesst
            # ("Faellt Research aus, bleiben technische Analyse und
            # Backtesting vollstaendig"). Deshalb hier abgefangen und nicht
            # erst in der Fehlerisolation je Aktie, die die ganze Aktie
            # verwerfen wuerde.
            _logger.exception(
                "Research-Anbieter hat fuer %s eine unerwartete Ausnahme geworfen (%s)",
                stock.symbol,
                type(exc).__name__,
            )
            return self._unavailable_research(evaluated_at, "provider_contract_violation")

    def _evaluate_technical_assessment(
        self, stock: Stock, snapshot: TechnicalSnapshot, evaluated_at: datetime
    ) -> TechnicalAssessment:
        """Die KI-Einordnung einer Aktie, nie blockierend.

        Spiegelt ``_evaluate_research`` Zeile fuer Zeile: Faellt der Anbieter
        aus, entsteht ein ``UNAVAILABLE``-Ergebnis statt einer Ausnahme. Der
        deterministische Snapshot ist zu diesem Zeitpunkt laengst fertig
        gerechnet und bleibt vollstaendig erhalten (CLAUDE.md: Analysemodule
        sind entkoppelt).
        """
        try:
            return self._technical_interpreter.interpret(stock, snapshot)
        except TechnicalInterpreterError as exc:
            _logger.warning("Einordnung fuer %s nicht verfuegbar: %s", stock.symbol, exc)
            return self._unavailable_assessment(evaluated_at, "provider_error", snapshot)
        except Exception as exc:
            # Ein Anbieter, der entgegen seinem Vertrag eine rohe Exception
            # wirft, darf das fertige Screening-Ergebnis nicht mitreissen
            # (ADR 0023, derselbe Befund beim Research Agent).
            _logger.exception(
                "Anbieter des Technical Agent hat fuer %s eine unerwartete Ausnahme geworfen: %s",
                stock.symbol,
                exc,
            )
            return self._unavailable_assessment(
                evaluated_at, "provider_contract_violation", snapshot
            )

    def _unavailable_assessment(
        self,
        evaluated_at: datetime,
        reason: str,
        snapshot: TechnicalSnapshot | None = None,
    ) -> TechnicalAssessment:
        return TechnicalAssessment(
            status=TechnicalAssessmentStatus.UNAVAILABLE,
            evaluated_at=evaluated_at,
            model=None,
            prompt_version=None,
            interpreted_analysis_version=(None if snapshot is None else snapshot.analysis_version),
            reason=reason,
        )

    def _unavailable_research(self, evaluated_at: datetime, reason: str) -> ResearchReport:
        return ResearchReport(
            status=ResearchStatus.UNAVAILABLE,
            evaluated_at=evaluated_at,
            model=None,
            prompt_version=None,
            reason=reason,
        )
