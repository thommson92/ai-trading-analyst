"""Trend und Schwankung an einem Entscheidungspunkt (ADR 0080, Nebenfragen).

Dieselben Groessen fuer die einzelne Aktie und fuer den S&P 500 -- deshalb
rechnet hier alles auf Kursreihen und nichts kennt ein Symbol.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import accumulate
from zoneinfo import ZoneInfo

from ai_trading_analyst.domain.options import daily_closes, realized_volatility
from ai_trading_analyst.domain.screening import CandleSeries

TREND_LENGTHS = (40, 100, 400)
"""Kerzen fuer den kurz-, mittel- und langfristigen Trend: rund 20, 50 und
200 Handelstage."""

_VOLA_TAGE = 20
_VERGLEICH_TAGE = 252


@dataclass(frozen=True, slots=True)
class MarketContext:
    """``None`` in einem Feld heisst: dafuer reicht die Historie nicht."""

    above_average: tuple[bool | None, bool | None, bool | None]
    """Schlusskurs ueber dem Durchschnitt, je Laenge aus ``TREND_LENGTHS``."""
    volatility_percentile: float | None
    """Anteil der letzten 252 Handelstage mit niedrigerer realisierter
    Volatilitaet, 0 bis 1."""


NO_CONTEXT = MarketContext((None, None, None), None)


class ContextSeries:
    """Beantwortet Trend und Schwankung fuer jede Kerze einer Reihe."""

    def __init__(self, series: CandleSeries, exchange_timezone: ZoneInfo) -> None:
        self._series = series
        self._zeitzone = exchange_timezone
        self._summen = [0.0, *accumulate(kerze.close for kerze in series.candles)]
        self._zeitpunkte = [kerze.timestamp for kerze in series.candles]
        self._tage, self._perzentile = _perzentile_je_tag(
            daily_closes(
                [(kerze.timestamp, kerze.close) for kerze in series.candles],
                timezone=exchange_timezone,
            )
        )

    def at(self, index: int) -> MarketContext:
        kurz, mittel, lang = (self._ueber_durchschnitt(index, n) for n in TREND_LENGTHS)
        return MarketContext((kurz, mittel, lang), self._perzentil_vor(index))

    def at_candle_of(self, series: CandleSeries, index: int) -> MarketContext:
        """Der Stand an derselben Kerze einer **anderen** Reihe.

        Gibt es sie hier nicht, ist der Stand unbekannt. Die naechstaeltere zu
        nehmen, waere ein stiller Ersatzwert.
        """
        gesucht = series.candle(index).timestamp
        position = bisect_left(self._zeitpunkte, gesucht)
        if position == len(self._zeitpunkte) or self._zeitpunkte[position] != gesucht:
            return NO_CONTEXT
        return self.at(position)

    def _ueber_durchschnitt(self, index: int, laenge: int) -> bool | None:
        if index + 1 < laenge:
            return None
        durchschnitt = (self._summen[index + 1] - self._summen[index + 1 - laenge]) / laenge
        return self._series.candle(index).close > durchschnitt

    def _perzentil_vor(self, index: int) -> float | None:
        """Der Wert des letzten Handelstags **vor** der Entscheidung.

        Der Tag der Entscheidung selbst zaehlt nicht mit -- sein Schlusskurs
        war zu diesem Zeitpunkt noch nicht bekannt.
        """
        tag = self._zeitpunkte[index].astimezone(self._zeitzone).date()
        position = bisect_left(self._tage, tag) - 1
        return self._perzentile[position] if position >= 0 else None


def _perzentile_je_tag(
    schluesse: Sequence[tuple[date, float]],
) -> tuple[list[date], list[float | None]]:
    kurse = [kurs for _, kurs in schluesse]
    volatilitaeten = [
        realized_volatility(kurse[i - _VOLA_TAGE : i + 1]) if i >= _VOLA_TAGE else None
        for i in range(len(kurse))
    ]
    perzentile: list[float | None] = []
    for i, heute in enumerate(volatilitaeten):
        fenster = [
            wert for wert in volatilitaeten[max(0, i - _VERGLEICH_TAGE) : i] if wert is not None
        ]
        if heute is None or len(fenster) < _VERGLEICH_TAGE:
            perzentile.append(None)
            continue
        fenster.sort()
        perzentile.append(bisect_left(fenster, heute) / len(fenster))
    return [tag for tag, _ in schluesse], perzentile
