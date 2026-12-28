"""Eine Kursreihe neu holen und ersetzen (ADR 0075).

Der einzige Weg, auf dem gespeicherte Bars verschwinden. Geprueft wird deshalb
vor allem, wann er es **nicht** tut.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from ai_trading_analyst.application.refetch_bars import RefetchBarsUseCase, SymbolRefetch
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

JETZT = datetime(2026, 12, 28, 20, 0, tzinfo=UTC)
APH = ContractSpec(symbol="APH", primary_exchange="NYSE")


def bar(tage_zurueck: int, close: float = 80.0) -> IntradayBar:
    return IntradayBar(
        start=JETZT - timedelta(days=tage_zurueck),
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1.0,
    )


class TagesQuelle:
    """Ein Anbieter mit einem Bar je Tag, ``tiefe`` Tage zurueck.

    ``scheitert_ab`` laesst den n-ten Abruf ausfallen, ``leer_ab`` ihn leer
    antworten -- so sieht bei IBKR auch eine Zeitueberschreitung aus.
    ``fehlende_tage`` kommen in keiner Antwort vor.
    """

    def __init__(
        self,
        tiefe: int,
        *,
        scheitert_ab: int | None = None,
        leer_ab: int | None = None,
        fehlende_tage: range = range(0),
    ) -> None:
        self._tiefe = tiefe
        self._fehlende_tage = fehlende_tage
        self._scheitert_ab = scheitert_ab
        self._leer_ab = leer_ab
        self.calls: list[tuple[ContractSpec, datetime | None]] = []

    def fetch_window(
        self, contract: ContractSpec, end: datetime | None, days: int
    ) -> Sequence[IntradayBar]:
        self.calls.append((contract, end))
        if self._scheitert_ab is not None and len(self.calls) >= self._scheitert_ab:
            raise MarketDataProviderError("Verbindung zur TWS verloren")
        if self._leer_ab is not None and len(self.calls) >= self._leer_ab:
            return ()
        ende = end or JETZT
        kandidaten = [
            bar(tage) for tage in range(self._tiefe, 0, -1) if tage not in self._fehlende_tage
        ]
        return [b for b in kandidaten if b.start <= ende][-days:]

    def close(self) -> None:
        pass


def hole(
    quelle: TagesQuelle, bestand: Sequence[IntradayBar] = (), jahre: int = 1
) -> tuple[SymbolRefetch, InMemoryIntradayBarRepository]:
    repo = InMemoryIntradayBarRepository()
    repo.add_all("APH", bestand)

    def uow_factory() -> FakeUnitOfWork:
        return FakeUnitOfWork(
            FakeStockRepository(),
            repo,
            FakeAnalysisRunRepository(),
            FakeScreeningResultRepository(),
            FakeProcessingErrorRepository(),
        )

    (ergebnis,) = RefetchBarsUseCase(
        quelle, uow_factory, target_years=jahre, now=lambda: JETZT, window_trading_days=100
    ).execute((APH,))
    return ergebnis, repo


class TestErsetzen:
    def test_die_beschaedigte_reihe_steht_danach_auf_einem_niveau(self) -> None:
        beschaedigt = [bar(tage, 160.0) for tage in range(300, 100, -1)] + [
            bar(tage, 80.0) for tage in range(100, 0, -1)
        ]
        ergebnis, repo = hole(TagesQuelle(1_000), beschaedigt)

        assert {b.close for b in repo.list_for("APH")} == {80.0}
        assert not ergebnis.failed
        assert ergebnis.comparison is not None
        assert len(ergebnis.comparison.deviations) == 200

    def test_die_zieltiefe_wird_auch_ohne_bestand_erreicht(self) -> None:
        ergebnis, _ = hole(TagesQuelle(1_000))

        assert ergebnis.earliest is not None
        assert ergebnis.earliest <= JETZT - timedelta(days=365)

    def test_die_reihe_wird_nie_kuerzer_als_vorher(self) -> None:
        """Ein tieferer Bestand als ``history_years`` bleibt so tief."""
        ergebnis, _ = hole(TagesQuelle(1_000), [bar(900), bar(1)])

        assert ergebnis.earliest is not None
        assert ergebnis.earliest <= bar(900).start

    def test_die_fenster_schliessen_lueckenlos_aneinander_an(self) -> None:
        _, repo = hole(TagesQuelle(1_000), [bar(300)])

        starts = [b.start for b in repo.list_for("APH")]
        assert all(b - a == timedelta(days=1) for a, b in pairwise(starts))

    def test_eine_kurze_boersenhistorie_ist_kein_hindernis(self) -> None:
        """Neuemission: IBKR hat nicht mehr als der Bestand."""
        ergebnis, repo = hole(TagesQuelle(150), [bar(tage, 160.0) for tage in range(150, 0, -1)])

        assert not ergebnis.failed
        assert len(repo.list_for("APH")) == 150

    def test_verschwundene_bars_werden_gezaehlt(self) -> None:
        zwischen_zwei_tagen = IntradayBar(
            start=bar(50).start + timedelta(hours=3),
            open=1.0,
            high=1.0,
            low=1.0,
            close=1.0,
            volume=1.0,
        )
        ergebnis, _ = hole(TagesQuelle(400), [bar(60), zwischen_zwei_tagen, bar(1)])

        assert ergebnis.dropped_bars == 1

    def test_es_wird_das_papier_aus_der_watchlist_angefragt(self) -> None:
        quelle = TagesQuelle(400)
        hole(quelle)

        assert {contract.primary_exchange for contract, _ in quelle.calls} == {"NYSE"}


class TestNichtErsetzen:
    ALT = tuple(bar(tage, 160.0) for tage in range(300, 0, -1))

    def _unveraendert(self, quelle: TagesQuelle) -> SymbolRefetch:
        ergebnis, repo = hole(quelle, self.ALT)
        assert tuple(repo.list_for("APH")) == self.ALT
        assert ergebnis.failed
        return ergebnis

    def test_ein_abriss_mitten_im_abruf_laesst_die_alte_reihe_stehen(self) -> None:
        """Eine halb ersetzte Reihe haette genau die zwei Niveaus, die der
        Handgriff beseitigen soll."""
        assert "Verbindung" in (self._unveraendert(TagesQuelle(1_000, scheitert_ab=3)).error or "")

    def test_eine_leere_antwort_ebenso(self) -> None:
        assert "keine Bars" in (self._unveraendert(TagesQuelle(1_000, leer_ab=1)).error or "")

    def test_eine_abgeschnittene_antwort_ebenso(self) -> None:
        """Leer heisst bei IBKR 'nichts mehr da' oder 'gerade nicht' -- beides
        darf die Historie nicht verkuerzen."""
        fehler = self._unveraendert(TagesQuelle(1_000, leer_ab=2)).error
        assert "Nichts ersetzt" in (fehler or "")

    def test_eine_reihe_die_frueher_endet_ebenso(self) -> None:
        fehler = self._unveraendert(TagesQuelle(1_000, fehlende_tage=range(1, 4))).error
        assert "Nichts ersetzt" in (fehler or "")

    def test_ein_loch_in_der_mitte_ebenso(self) -> None:
        """Anfang und Ende stimmen, dazwischen fehlen Wochen -- und kein
        spaeterer Lauf holte sie nach."""
        fehler = self._unveraendert(TagesQuelle(1_000, fehlende_tage=range(100, 144))).error
        assert "fehlen 44 Handelstage" in (fehler or "")
