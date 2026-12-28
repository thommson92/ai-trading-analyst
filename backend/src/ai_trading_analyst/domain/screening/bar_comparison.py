"""Stehen Bestand und Anbieter noch auf demselben Preisniveau? (ADR 0075)

IBKR bereinigt Splits zum **Abrufzeitpunkt**. Dieselbe historische Bar hat
deshalb vor und nach einem Split verschiedene Schlusskurse -- und genau daran
laesst sich eine Neubereinigung beweisen statt vermuten.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from .candle_aggregation import IntradayBar


@dataclass(frozen=True, slots=True)
class CloseDeviation:
    """Ein Zeitpunkt, zu dem Bestand und Anbieter verschiedene Kurse nennen."""

    start: datetime
    stored: float
    delivered: float

    @property
    def ratio(self) -> float:
        return self.stored / self.delivered


@dataclass(frozen=True, slots=True)
class BarComparison:
    """Der Abgleich zweier Barfolgen ueber ihre gemeinsamen Zeitstempel."""

    common: int
    deviations: tuple[CloseDeviation, ...]
    """Nach Zeit aufsteigend."""

    def describe_deviations(self) -> str:
        """Anzahl, Zeitraum und Verhaeltnis -- mehr braucht die Diagnose nicht.

        Ein Split trifft **alle** gemeinsamen Bars vor seinem Stichtag mit
        einem Verhaeltnis weitab von eins, eine Nachkorrektur einzelne mit
        einem Verhaeltnis nahe eins. Eingeordnet wird das hier bewusst nicht:
        Dafuer braeuchte es eine Schwelle.
        """
        verhaeltnisse = [abweichung.ratio for abweichung in self.deviations]
        return (
            f"{len(self.deviations)} von {self.common} gemeinsamen Bars mit anderem "
            f"Schlusskurs, {self.deviations[0].start.isoformat()} bis "
            f"{self.deviations[-1].start.isoformat()}, gespeichert/geliefert "
            f"{min(verhaeltnisse):.4f} bis {max(verhaeltnisse):.4f}"
        )


def compare_closes(
    stored: Sequence[IntradayBar], delivered: Sequence[IntradayBar]
) -> BarComparison:
    """Vergleicht die Schlusskurse gleicher Zeitstempel, exakt.

    **Ohne Toleranz.** Beide Zahlen stammen aus derselben Quelle, und die
    Datenbank gibt ``double precision`` unveraendert zurueck. Eine Toleranz
    waere die Schwelle, die dieser Vergleich gerade ersetzt.

    **Nur der Schlusskurs.** Das Volumen aendert der Anbieter auch ohne Split
    nachtraeglich; es truege nichts zum Nachweis bei.
    """
    geliefert = {bar.start: bar.close for bar in delivered}
    gemeinsam = sorted(
        (bar for bar in stored if bar.start in geliefert), key=lambda bar: bar.start
    )
    return BarComparison(
        common=len(gemeinsam),
        deviations=tuple(
            CloseDeviation(start=bar.start, stored=bar.close, delivered=geliefert[bar.start])
            for bar in gemeinsam
            if bar.close != geliefert[bar.start]
        ),
    )
