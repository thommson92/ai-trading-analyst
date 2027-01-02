"""Stehen Bestand und Anbieter noch auf demselben Preisniveau? (ADR 0075)

IBKR bereinigt Splits zum **Abrufzeitpunkt**. Dieselbe historische Bar hat
deshalb vor und nach einem Split verschiedene Schlusskurse -- und genau daran
laesst sich eine Neubereinigung beweisen statt vermuten.

Ein **einzelner** abweichender Schlusskurs beweist dagegen nichts: IBKR
korrigiert Bars auch ohne Split nachtraeglich, um Bruchteile eines Promilles.
Der Unterschied liegt nicht in der Groesse, sondern im Muster. Ein Split trifft
jeden Bar vor seinem Stichtag, eine Nachkorrektur einzelne.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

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
    deviations: tuple[CloseDeviation, ...] = ()
    """Nach Zeit aufsteigend."""
    rebased_days: tuple[date, ...] = ()
    """Handelstage, an denen **jeder** gelieferte Bar gespeichert ist und
    abweicht, aufsteigend."""

    @property
    def rebased(self) -> bool:
        """Steht der Bestand auf einem anderen Preisniveau als die Antwort?

        Der gewoehnliche Nachweis ist ein ganzer abweichender Handelstag. Der
        zweite gilt fuer gekuerzte Antworten: Beginnt eine erst am juengsten,
        angebrochenen Tag des Bestands, ist kein ganzer Tag gemeinsam --
        weichen dann **alle** gemeinsamen Bars ab, ist das dasselbe Muster.
        """
        return bool(self.rebased_days) or 0 < self.common == len(self.deviations)

    @property
    def largest_deviation(self) -> float:
        """Die groesste relative Abweichung eines Schlusskurses, 0 ohne Befund."""
        return max((abs(abweichung.ratio - 1) for abweichung in self.deviations), default=0.0)

    def describe_deviations(self) -> str:
        """Alle abweichenden Bars: Anzahl, Zeitraum und Verhaeltnis."""
        return (
            f"{len(self.deviations)} von {self.common} gemeinsamen Bars mit anderem "
            f"Schlusskurs, {self.deviations[0].start.isoformat()} bis "
            f"{self.deviations[-1].start.isoformat()}, {_verhaeltnis(self.deviations)}"
        )

    def describe_rebasing(self) -> str:
        """Die durchgehend abweichenden Handelstage und ihr Verhaeltnis -- bei
        einem Split der Splitfaktor. Ohne ganzen Tag die abweichenden Bars."""
        if not self.rebased_days:
            return self.describe_deviations()
        tage = set(self.rebased_days)
        betroffen = [item for item in self.deviations if _handelstag(item.start) in tage]
        return (
            f"{len(self.rebased_days)} Handelstag(e) mit durchgehend anderem Schlusskurs, "
            f"{self.rebased_days[0].isoformat()} bis {self.rebased_days[-1].isoformat()}, "
            f"{_verhaeltnis(betroffen)}"
        )


def _verhaeltnis(abweichungen: Sequence[CloseDeviation]) -> str:
    verhaeltnisse = [abweichung.ratio for abweichung in abweichungen]
    return f"gespeichert/geliefert {min(verhaeltnisse):.4f} bis {max(verhaeltnisse):.4f}"


def _handelstag(start: datetime) -> date:
    """In UTC gezaehlt -- regulaere US-Handelszeiten liegen ganzjaehrig am
    selben UTC-Datum."""
    return start.astimezone(UTC).date()


def compare_closes(
    stored: Sequence[IntradayBar], delivered: Sequence[IntradayBar]
) -> BarComparison:
    """Vergleicht die Schlusskurse gleicher Zeitstempel.

    **Ohne Toleranz.** Ob zwei Kurse abweichen, entscheidet Gleichheit; ob das
    eine Neubereinigung ist, entscheidet das Muster (``rebased``). Eine Zahl, ab
    der eine Abweichung zaehlt, gibt es nirgends.

    **Ganz ist ein Tag nur, wenn jeder gelieferte Bar auch gespeichert ist.**
    Der juengste Tag des Bestands ist meist angebrochen, nach einem Abruf von
    Hand mitunter mit einem einzigen Bar. Zaehlte er, machte schon dessen
    Nachkorrektur einen "ganzen Tag" aus.

    **Nur der Schlusskurs.** Das Volumen aendert der Anbieter auch ohne Split
    nachtraeglich; es truege nichts zum Nachweis bei.
    """
    geliefert = {bar.start: bar.close for bar in delivered}
    gemeinsam = sorted(
        (bar for bar in stored if bar.start in geliefert), key=lambda bar: bar.start
    )
    abweichungen = tuple(
        CloseDeviation(start=bar.start, stored=bar.close, delivered=geliefert[bar.start])
        for bar in gemeinsam
        if bar.close != geliefert[bar.start]
    )
    abweichend = {abweichung.start for abweichung in abweichungen}
    nicht_durchgehend = {
        _handelstag(start) for start in geliefert if start not in abweichend
    }
    return BarComparison(
        common=len(gemeinsam),
        deviations=abweichungen,
        rebased_days=tuple(
            sorted({_handelstag(start) for start in abweichend} - nicht_durchgehend)
        ),
    )
