"""Zwei Gruppen simulierter Put-Verkaeufe vergleichen (ADR 0080).

Der Anteil ueber dem Strike, der Anteil mit Gewinn und der Ertrag auf das
gebundene Kapital stehen nebeneinander. Keine der drei Zahlen ersetzt eine
andere, und nirgends entsteht eine gemeinsame "Erfolgsquote" (``CLAUDE.md``).
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from .options_trade import OptionTrade, TradeOutcome

REQUIRED_LEAD = 0.03
"""Mindestvorsprung im Anteil ueber dem Strike."""
JUDGED_YEARS = (2022, 2023, 2024, 2025)
REQUIRED_YEARS = 3
MINIMUM_TRADES_PER_YEAR = 30

_BLOCK_TAGE = 25
_ZIEHUNGEN = 1000
_BAND = (0.05, 0.95)


@dataclass(frozen=True, slots=True)
class GroupMetrics:
    trades: int
    above_strike: float
    """Anteil der Trades, die am Verfall ueber dem Strike enden."""
    win_rate: float
    """Anteil der Trades mit einem Ergebnis ueber null. Hoeher als
    ``above_strike``, weil die Praemie einen kleinen Rutsch auffaengt."""
    mean_return: float
    """Mittlerer Ertrag auf das gebundene Kapital, je Trade gerechnet."""


def ends_above_strike(trade: OptionTrade) -> bool:
    return trade.held_outcome is TradeOutcome.EXPIRED_WORTHLESS


def group_metrics(trades: Sequence[OptionTrade]) -> GroupMetrics | None:
    """``None`` fuer eine leere Gruppe: Ohne Trades gibt es keine Quote."""
    if not trades:
        return None
    return weighted_metrics([(1.0, trade) for trade in trades])


def weighted_metrics(trades: Sequence[tuple[float, OptionTrade]]) -> GroupMetrics | None:
    """Wie ``group_metrics``, mit Gewichten fuer anteilig gezaehlte Trades."""
    summe = sum(gewicht for gewicht, _ in trades)
    if summe <= 0.0:
        return None
    return GroupMetrics(
        trades=round(summe),
        above_strike=sum(g for g, t in trades if ends_above_strike(t)) / summe,
        win_rate=sum(g for g, t in trades if t.held_profit > 0.0) / summe,
        mean_return=sum(g * t.held_profit / t.capital_at_risk for g, t in trades) / summe,
    )


@dataclass(frozen=True, slots=True)
class GroupComparison:
    """Gruppe A gegen Gruppe B."""

    a: GroupMetrics
    b: GroupMetrics
    by_year: Mapping[int, tuple[GroupMetrics | None, GroupMetrics | None]]
    """Nach dem Jahr des Einstiegs."""
    same_day_lead: float | None
    """Vorsprung innerhalb desselben Tages. ``None``, wenn an keinem Tag beide
    Gruppen vertreten sind."""
    band: tuple[float, float]
    """5- bis 95-Prozent-Bereich des Vorsprungs aus zusammenhaengenden
    Bloecken von 25 Tagen mit Trades."""

    @property
    def lead(self) -> float:
        return self.a.above_strike - self.b.above_strike


@dataclass(frozen=True, slots=True)
class Verdict:
    """Die Bestehensgrenze aus ADR 0080, Festlegung 4 -- Bedingung fuer
    Bedingung, damit ein Nein sagt, woran es lag."""

    lead_reached: bool
    years_won: tuple[int, ...]
    worst_year_held: bool

    @property
    def passed(self) -> bool:
        return (
            self.lead_reached and len(self.years_won) >= REQUIRED_YEARS and self.worst_year_held
        )


def compare_groups(
    a: Sequence[OptionTrade], b: Sequence[OptionTrade]
) -> GroupComparison | None:
    """``None``, wenn eine der Gruppen leer ist."""
    kennzahlen_a, kennzahlen_b = group_metrics(a), group_metrics(b)
    if kennzahlen_a is None or kennzahlen_b is None:
        return None
    jahre_a, jahre_b = _nach(a, _jahr), _nach(b, _jahr)
    return GroupComparison(
        a=kennzahlen_a,
        b=kennzahlen_b,
        by_year={
            jahr: (group_metrics(jahre_a.get(jahr, [])), group_metrics(jahre_b.get(jahr, [])))
            for jahr in sorted(jahre_a.keys() | jahre_b.keys())
        },
        same_day_lead=_vorsprung_am_selben_tag(a, b),
        band=_schwankungsbreite(a, b),
    )


def judge(comparison: GroupComparison) -> Verdict:
    """Nur Jahre, in denen **beide** Gruppen genug Trades haben, zaehlen --
    fuer den Jahresvergleich wie fuer das schlechteste Jahr."""
    jahre: dict[int, tuple[GroupMetrics, GroupMetrics]] = {}
    for jahr in JUDGED_YEARS:
        a, b = comparison.by_year.get(jahr, (None, None))
        if a is None or b is None or min(a.trades, b.trades) < MINIMUM_TRADES_PER_YEAR:
            continue
        jahre[jahr] = (a, b)
    return Verdict(
        # Gerundet: 0,83 minus 0,80 liegt als Gleitkommazahl knapp unter 0,03.
        lead_reached=round(comparison.lead, 9) >= REQUIRED_LEAD,
        years_won=tuple(j for j, (a, b) in jahre.items() if a.above_strike > b.above_strike),
        worst_year_held=bool(jahre)
        and min(a.mean_return for a, _ in jahre.values())
        >= min(b.mean_return for _, b in jahre.values()),
    )


def select_best[T](
    items: Sequence[T], score: Callable[[T], float], count: int
) -> list[tuple[float, T]]:
    """Die ``count`` besten, Gleichrangige anteilig.

    Bei fuenf moeglichen Punkten sind Gleichstaende die Regel. Einen davon
    nach Alphabet oder Reihenfolge zu nehmen, machte aus einer
    Speicherreihenfolge ein Auswahlverfahren.
    """
    raenge: dict[float, list[T]] = _nach(items, score)
    ergebnis: list[tuple[float, T]] = []
    offen = float(count)
    for wert in sorted(raenge, reverse=True):
        if offen <= 0.0:
            break
        gleiche = raenge[wert]
        gewicht = min(1.0, offen / len(gleiche))
        ergebnis.extend((gewicht, eintrag) for eintrag in gleiche)
        offen -= gewicht * len(gleiche)
    return ergebnis


def _nach[T, K: Hashable](items: Sequence[T], key: Callable[[T], K]) -> dict[K, list[T]]:
    gruppen: dict[K, list[T]] = defaultdict(list)
    for eintrag in items:
        gruppen[key(eintrag)].append(eintrag)
    return dict(gruppen)


def _jahr(trade: OptionTrade) -> int:
    return trade.entry_date.year


@dataclass(slots=True)
class _Tag:
    """Trades und Treffer beider Gruppen an einem Tag."""

    a: int = 0
    a_treffer: int = 0
    b: int = 0
    b_treffer: int = 0


def _je_tag(a: Sequence[OptionTrade], b: Sequence[OptionTrade]) -> dict[date, _Tag]:
    tage: dict[date, _Tag] = defaultdict(_Tag)
    for trade in a:
        tage[trade.entry_date].a += 1
        tage[trade.entry_date].a_treffer += ends_above_strike(trade)
    for trade in b:
        tage[trade.entry_date].b += 1
        tage[trade.entry_date].b_treffer += ends_above_strike(trade)
    return tage


def _vorsprung_am_selben_tag(
    a: Sequence[OptionTrade], b: Sequence[OptionTrade]
) -> float | None:
    """Mittel der Tagesunterschiede. Ein Tag wiegt so viel, wie sein Vergleich
    traegt: 1 gegen 100 sagt kaum mehr als 1 gegen 10."""
    summe = gewichte = 0.0
    for tag in _je_tag(a, b).values():
        if not tag.a or not tag.b:
            continue
        gewicht = tag.a * tag.b / (tag.a + tag.b)
        summe += gewicht * (tag.a_treffer / tag.a - tag.b_treffer / tag.b)
        gewichte += gewicht
    return summe / gewichte if gewichte else None


def _schwankungsbreite(
    a: Sequence[OptionTrade], b: Sequence[OptionTrade]
) -> tuple[float, float]:
    """Ganze Bloecke statt einzelner Trades werden gezogen: Benachbarte Trades
    laufen durch dieselben Wochen und sind keine unabhaengigen Beobachtungen.

    Der Zufall ist fest verankert -- derselbe Bestand ergibt dieselbe Zahl.
    """
    nach_datum = _je_tag(a, b)
    tage = [nach_datum[datum] for datum in sorted(nach_datum)]
    bloecke = [tage[i : i + _BLOCK_TAGE] for i in range(0, len(tage), _BLOCK_TAGE)]
    summen = [
        (
            sum(tag.a for tag in block),
            sum(tag.a_treffer for tag in block),
            sum(tag.b for tag in block),
            sum(tag.b_treffer for tag in block),
        )
        for block in bloecke
    ]
    zufall = random.Random(0)
    vorspruenge = []
    for _ in range(_ZIEHUNGEN):
        ziehung = zufall.choices(summen, k=len(summen))
        n_a, treffer_a, n_b, treffer_b = (sum(spalte) for spalte in zip(*ziehung, strict=True))
        if n_a and n_b:
            vorspruenge.append(treffer_a / n_a - treffer_b / n_b)
    vorspruenge.sort()
    unten, oben = (vorspruenge[int(anteil * (len(vorspruenge) - 1))] for anteil in _BAND)
    return unten, oben
