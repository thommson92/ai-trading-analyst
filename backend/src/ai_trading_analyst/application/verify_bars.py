"""Den Bestand gegen den Anbieter pruefen, ohne etwas zu aendern (ADR 0075).

Der Backfill vergleicht nur die Ueberlappung von ein bis zwei Handelstagen.
Das genuegt, um einen Split am Tag danach zu bemerken -- aber nicht, um eine
Reihe zu finden, in der er **schon** steckt: Sobald neue Bars auf dem neuen
Niveau liegen, stimmt die Ueberlappung wieder, und der Bruch liegt weiter
hinten.

Dieselbe Frage ueber einen laengeren Zeitraum findet ihn. Geholt wird der
konfigurierte Standardzeitraum, eine Anfrage je Aktie. Er reicht hinter den
ersten Abruf des Bestands zurueck, und nur seitdem kann ein Bruch entstanden
sein -- die Herleitung steht im ADR.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ai_trading_analyst.domain.analysis import ContractSpec, HistoricalBarSource, UnitOfWork
from ai_trading_analyst.domain.screening import BarComparison, compare_closes
from ai_trading_analyst.observability.logging_setup import get_logger

_logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class SymbolVerification:
    """Genau eines von beiden ist gesetzt: Vergleich oder Fehler."""

    symbol: str
    comparison: BarComparison | None = None
    error: str | None = None

    @property
    def deviates(self) -> bool:
        return self.comparison is not None and bool(self.comparison.deviations)

    @property
    def unverifiable(self) -> bool:
        """Kein gemeinsamer Bar -- das ist ausdruecklich **kein** Bestanden."""
        return self.comparison is not None and self.comparison.common == 0


class VerifyBarsUseCase:
    def __init__(
        self, bar_source: HistoricalBarSource, uow_factory: Callable[[], UnitOfWork]
    ) -> None:
        self._bar_source = bar_source
        self._uow_factory = uow_factory

    def execute(
        self,
        contracts: Sequence[ContractSpec],
        on_progress: Callable[[int, int, SymbolVerification], None] | None = None,
    ) -> tuple[SymbolVerification, ...]:
        ergebnisse: list[SymbolVerification] = []
        for index, contract in enumerate(contracts, start=1):
            try:
                ergebnis = self._verify_one(contract)
            except Exception as error:  # Systemgrenze: eine Aktie, nicht der Lauf
                _logger.warning("%s: %s -- %s", contract.symbol, type(error).__name__, error)
                ergebnis = SymbolVerification(
                    symbol=contract.symbol, error=f"{type(error).__name__}: {error}"
                )
            ergebnisse.append(ergebnis)
            if on_progress is not None:
                on_progress(index, len(contracts), ergebnis)
        return tuple(ergebnisse)

    def _verify_one(self, contract: ContractSpec) -> SymbolVerification:
        geliefert = self._bar_source.fetch_intraday_bars(contract)
        if not geliefert:
            return SymbolVerification(contract.symbol, BarComparison(common=0, deviations=()))
        with self._uow_factory() as uow:
            gespeichert = uow.intraday_bars.list_since(
                contract.symbol, min(bar.start for bar in geliefert)
            )
        return SymbolVerification(contract.symbol, compare_closes(gespeichert, geliefert))
