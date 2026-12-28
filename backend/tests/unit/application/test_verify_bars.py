"""Der Bestand im Vergleich mit dem Anbieter, rein lesend (ADR 0075)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from ai_trading_analyst.application.verify_bars import SymbolVerification, VerifyBarsUseCase
from ai_trading_analyst.domain.analysis import ContractSpec, MarketDataProviderError
from ai_trading_analyst.domain.screening import IntradayBar
from tests.unit.application.conftest import (
    FakeAnalysisRunRepository,
    FakeProcessingErrorRepository,
    FakeScreeningResultRepository,
    FakeStockRepository,
    FakeUnitOfWork,
    InMemoryIntradayBarRepository,
)

BEGINN = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)


def reihe(*schlusskurse: float) -> list[IntradayBar]:
    return [
        IntradayBar(
            start=BEGINN + timedelta(days=tag),
            open=kurs,
            high=kurs,
            low=kurs,
            close=kurs,
            volume=1.0,
        )
        for tag, kurs in enumerate(schlusskurse)
    ]


class Anbieter:
    def __init__(self, bars: Mapping[str, Sequence[IntradayBar]]) -> None:
        self._bars = bars
        self.angefragt: list[int | None] = []

    def fetch_intraday_bars(
        self, contract: ContractSpec, days: int | None = None
    ) -> Sequence[IntradayBar]:
        self.angefragt.append(days)
        if contract.symbol not in self._bars:
            raise MarketDataProviderError("unbekannt")
        return self._bars[contract.symbol]

    def close(self) -> None:
        pass


def pruefe(
    bestand: Mapping[str, Sequence[IntradayBar]],
    anbieter: Anbieter,
    *symbole: str,
    zeitraum: int = 1,
) -> tuple[tuple[SymbolVerification, ...], InMemoryIntradayBarRepository]:
    repo = InMemoryIntradayBarRepository()
    for symbol, bars in bestand.items():
        repo.add_all(symbol, bars)

    def uow_factory() -> FakeUnitOfWork:
        return FakeUnitOfWork(
            FakeStockRepository(),
            repo,
            FakeAnalysisRunRepository(),
            FakeScreeningResultRepository(),
            FakeProcessingErrorRepository(),
        )

    ergebnisse = VerifyBarsUseCase(
        anbieter, uow_factory, default_days=zeitraum, now=lambda: BEGINN + timedelta(days=100)
    ).execute(
        [ContractSpec(symbol=symbol) for symbol in symbole]
    )
    return ergebnisse, repo


def test_ein_bruch_weit_hinter_der_ueberlappung_faellt_auf() -> None:
    """APH heute: Die juengsten Bars stimmen, die aelteren stehen doppelt so
    hoch. Der Abgleich im Backfill saehe nur die juengsten."""
    beschaedigt = reihe(160.0, 158.0, 80.0, 81.0)
    (ergebnis,), repo = pruefe(
        {"APH": beschaedigt}, Anbieter({"APH": reihe(80.0, 79.0, 80.0, 81.0)}), "APH"
    )

    assert ergebnis.deviates
    assert ergebnis.comparison is not None
    assert [a.start for a in ergebnis.comparison.deviations] == [
        BEGINN,
        BEGINN + timedelta(days=1),
    ]
    assert list(repo.list_for("APH")) == beschaedigt


def test_gefragt_wird_der_standardzeitraum() -> None:
    anbieter = Anbieter({"APH": reihe(1.0)})
    pruefe({"APH": reihe(1.0)}, anbieter, "APH")

    assert anbieter.angefragt == [None]


def test_eine_unversehrte_reihe_besteht() -> None:
    (ergebnis,), _ = pruefe({"APH": reihe(1.0, 2.0)}, Anbieter({"APH": reihe(1.0, 2.0)}), "APH")

    assert not ergebnis.deviates
    assert not ergebnis.unverifiable


def test_ohne_bestand_oder_antwort_gilt_nichts_als_bestanden() -> None:
    ergebnisse, _ = pruefe(
        {"LEER": reihe(1.0)}, Anbieter({"NEU": reihe(1.0), "LEER": ()}), "NEU", "LEER"
    )

    assert [ergebnis.unverifiable for ergebnis in ergebnisse] == [True, True]


def test_eine_gekuerzte_antwort_ist_kein_bestanden() -> None:
    """IBKR kuerzt ohne Hinweis. Kommt nur das Ende der Reihe, stimmt es auch
    bei einer beschaedigten ueberein."""
    (ergebnis,), _ = pruefe(
        {"APH": reihe(160.0, 158.0, 80.0, 81.0)},
        Anbieter({"APH": reihe(80.0, 79.0, 80.0, 81.0)[2:]}),
        "APH",
        zeitraum=365,
    )

    assert ergebnis.truncated
    assert ergebnis.unverifiable
    assert ergebnis.since == BEGINN + timedelta(days=2)


def test_eine_junge_notierung_gilt_nicht_als_gekuerzt() -> None:
    """Die Antwort ist kuerzer als gefragt, aber der Bestand auch."""
    (ergebnis,), _ = pruefe(
        {"NEU": reihe(1.0, 2.0)}, Anbieter({"NEU": reihe(1.0, 2.0)}), "NEU", zeitraum=365
    )

    assert not ergebnis.unverifiable


def test_eine_abweichung_wiegt_schwerer_als_die_kuerzung() -> None:
    (ergebnis,), _ = pruefe(
        {"APH": reihe(160.0, 158.0)}, Anbieter({"APH": reihe(80.0, 79.0)[1:]}), "APH", zeitraum=365
    )

    assert ergebnis.deviates
    assert not ergebnis.unverifiable


def test_ein_ausfall_beendet_die_pruefung_nicht() -> None:
    ergebnisse, _ = pruefe({"APH": reihe(1.0)}, Anbieter({"APH": reihe(1.0)}), "WEG", "APH")

    assert ergebnisse[0].error is not None
    assert ergebnisse[1].comparison is not None
