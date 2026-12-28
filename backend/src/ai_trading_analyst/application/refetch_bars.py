"""Eine Kursreihe vollstaendig neu holen und ersetzen (ADR 0075).

Der Handgriff nach einem Split: IBKR liefert die Vergangenheit danach auf
einem anderen Preisniveau, und die gespeicherte Reihe laesst sich nicht mehr
fortsetzen. Repariert wird sie nicht durch Umrechnen -- das erfaende Werte,
die kein Anbieter geliefert hat --, sondern durch einen neuen Abruf.

**Erst holen, dann ersetzen.** Anders als der Tiefen-Backfill legt dieser Job
nicht Fenster fuer Fenster ab: Er sammelt die ganze Reihe und tauscht sie in
einer Transaktion aus. Bricht der Abruf ab, steht die alte Reihe unveraendert
da -- eine halb ersetzte haette genau die zwei Preisniveaus, die er beseitigen
soll.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ai_trading_analyst.application.deepen_history import (
    FENSTERGROESSE_HANDELSTAGE,
    erforderliche_fenster,
)
from ai_trading_analyst.domain.analysis import (
    ContractSpec,
    HistoricalBarWindowSource,
    UnitOfWork,
)
from ai_trading_analyst.domain.screening import BarComparison, IntradayBar, compare_closes
from ai_trading_analyst.observability.logging_setup import get_logger

_logger = get_logger(__name__)


class IncompleteRefetchError(RuntimeError):
    """Die neue Reihe deckt den Zeitraum der alten nicht ab -- nichts ersetzt."""


@dataclass(frozen=True, slots=True)
class SymbolRefetch:
    """Was fuer eine Aktie herauskam. Mit ``error`` ist nichts veraendert."""

    symbol: str
    bars_before: int = 0
    bars_after: int = 0
    earliest: datetime | None = None
    latest: datetime | None = None
    comparison: BarComparison | None = None
    """Alte gegen neue Reihe -- der Beleg, was der Austausch bewirkt hat."""
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def dropped_bars(self) -> int:
        """Bisherige Zeitstempel, die die neue Reihe nicht mehr enthaelt."""
        return self.bars_before - self.comparison.common if self.comparison else 0


class RefetchBarsUseCase:
    def __init__(
        self,
        window_source: HistoricalBarWindowSource,
        uow_factory: Callable[[], UnitOfWork],
        target_years: int,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        window_trading_days: int = FENSTERGROESSE_HANDELSTAGE,
    ) -> None:
        self._window_source = window_source
        self._uow_factory = uow_factory
        self._target_years = target_years
        self._now = now
        self._window_days = window_trading_days

    def execute(
        self,
        contracts: Sequence[ContractSpec],
        on_progress: Callable[[SymbolRefetch], None] | None = None,
    ) -> tuple[SymbolRefetch, ...]:
        ergebnisse: list[SymbolRefetch] = []
        for contract in contracts:
            try:
                ergebnis = self._refetch_one(contract)
            except Exception as error:  # Systemgrenze: eine Aktie, nicht der Lauf
                _logger.warning("%s: %s -- %s", contract.symbol, type(error).__name__, error)
                ergebnis = SymbolRefetch(
                    symbol=contract.symbol, error=f"{type(error).__name__}: {error}"
                )
            ergebnisse.append(ergebnis)
            if on_progress is not None:
                on_progress(ergebnis)
        return tuple(ergebnisse)

    def _refetch_one(self, contract: ContractSpec) -> SymbolRefetch:
        symbol = contract.symbol
        with self._uow_factory() as uow:
            alt = uow.intraday_bars.list_for(symbol)

        ziel = self._now() - timedelta(days=self._target_years * 365)
        if alt:
            ziel = min(ziel, alt[0].start)
        neu = self._hole_bis(contract, ziel)
        _require_coverage(alt, neu)

        with self._uow_factory() as uow:
            gespeichert = uow.intraday_bars.replace_all(symbol, neu)
            uow.commit()
        return SymbolRefetch(
            symbol=symbol,
            bars_before=len(alt),
            bars_after=gespeichert,
            earliest=neu[0].start,
            latest=neu[-1].start,
            comparison=compare_closes(alt, neu),
        )

    def _hole_bis(self, contract: ContractSpec, ziel: datetime) -> Sequence[IntradayBar]:
        """Fenster fuer Fenster zurueck, bis ``ziel`` erreicht ist oder IBKR
        nichts Aelteres mehr hergibt. Aufsteigend und ohne Dubletten."""
        jahre = -(-(self._now() - ziel).days // 365)
        gesammelt: dict[datetime, IntradayBar] = {}
        rand: datetime | None = None
        for _ in range(erforderliche_fenster(jahre, self._window_days)):
            bars = self._window_source.fetch_window(contract, rand, self._window_days)
            vorher = min(gesammelt, default=None)
            gesammelt.update((bar.start, bar) for bar in bars)
            aeltester = min(gesammelt, default=None)
            if aeltester is None or aeltester == vorher or aeltester <= ziel:
                break
            # Eine Sekunde vor den aeltesten Bar, wie beim Tiefen-Backfill.
            rand = aeltester - timedelta(seconds=1)
        return tuple(gesammelt[start] for start in sorted(gesammelt))


def _require_coverage(alt: Sequence[IntradayBar], neu: Sequence[IntradayBar]) -> None:
    """Ein Austausch darf den Bestand nicht verkuerzen.

    Eine leere oder abgeschnittene Antwort ist bei IBKR kein Fehler, sondern
    sieht aus wie eine Antwort (ADR 0028). Ohne diese Pruefung waeren fuenf
    Jahre Historie durch das ersetzt, was gerade ankam.

    Verlangt wird **jeder Handelstag** des Bestands und nicht nur dessen
    Anfang und Ende: Die Reihe setzt sich aus mehreren Fenstern zusammen, und
    ein gekuerztes in der Mitte laesst die Raender unberuehrt.
    """
    if not neu:
        raise IncompleteRefetchError("IBKR hat keine Bars geliefert. Nichts ersetzt.")
    fehlend = sorted(_handelstage(alt) - _handelstage(neu))
    if fehlend:
        raise IncompleteRefetchError(
            f"In der neuen Reihe fehlen {len(fehlend)} Handelstage des Bestands, zwischen "
            f"{fehlend[0].isoformat()} und {fehlend[-1].isoformat()}. Nichts ersetzt."
        )


def _handelstage(bars: Sequence[IntradayBar]) -> set[date]:
    """In UTC gezaehlt -- regulaere US-Handelszeiten liegen immer am selben
    UTC-Datum (siehe ``missing_days``)."""
    return {bar.start.astimezone(UTC).date() for bar in bars}
