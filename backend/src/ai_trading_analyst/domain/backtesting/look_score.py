"""Die Blickformel (ADR 0080, Anhang).

Nur fuer die Messung: Sie fragt, ob das Urteil des Projektinhabers ueber ein
Chartbild den Ausgang vorhersagt. Im Tageslauf kommt sie nicht vor.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ai_trading_analyst.domain.screening import CandleSeries
from ai_trading_analyst.domain.technical.turning_points import TurningPoints

_KREUZUNG_KERZEN = 6


@dataclass(frozen=True, slots=True)
class _Gewicht:
    mittel: float
    streuung: float
    gewicht: float

    def beitrag(self, wert: float) -> float:
        abstand = (wert - self.mittel) / self.streuung
        return self.gewicht * max(-_GRENZE, min(_GRENZE, abstand))


_GRENZE = 3.0
_KONSTANTE = -0.8041
_RSI_VORSPRUNG = _Gewicht(7.2724, 6.7426, 0.7827)
_RSI_TIEF = _Gewicht(37.5555, 6.8489, -0.4245)
_DAUER_UNTEN = _Gewicht(19.1437, 19.8096, 0.1765)
_ABSTAND_EMA20 = _Gewicht(0.5337, 0.6555, 1.0841)
_PLATZ = _Gewicht(4.7830, 2.9611, 0.3402)
_EFFIZIENZ = _Gewicht(0.1223, 0.0889, 0.5148)


def look_score(
    series: CandleSeries,
    atr: Sequence[float | None],
    index: int,
    turning_points: TurningPoints,
) -> float | None:
    """Bildet die Ja-/Nein-Urteile des Projektinhabers nach (ADR 0080, Anhang).

    Hoeher heisst: Das Bild aehnelt denen, zu denen er "ja" gesagt hat. Es ist
    **keine** Wahrscheinlichkeit fuer einen gelungenen Trade -- angepasst
    wurde die Formel an Urteile, nicht an Ausgaenge.
    """
    spanne = atr[index]
    ema20 = series.indicator(index).ema20
    dauer = _duration_below(series, index)
    if spanne is None or ema20 is None or dauer is None:
        return None
    return (
        _KONSTANTE
        + _RSI_VORSPRUNG.beitrag(turning_points.rsi_lead)
        + _RSI_TIEF.beitrag(turning_points.lowest_rsi)
        + _DAUER_UNTEN.beitrag(float(dauer))
        + _ABSTAND_EMA20.beitrag((series.candle(index).close - ema20) / spanne)
        + _PLATZ.beitrag(turning_points.room_atr)
        + _EFFIZIENZ.beitrag(turning_points.efficiency)
    )


def _below(series: CandleSeries, index: int) -> bool | None:
    werte = series.indicator(index)
    if werte.ema5 is None or werte.ema20 is None:
        return None
    return werte.ema5 <= werte.ema20


def _duration_below(series: CandleSeries, index: int) -> int | None:
    """Laenge der letzten Phase mit EMA 5 unter EMA 20, in Kerzen.

    Null, wenn der EMA 5 schon laenger als sechs Kerzen darueber liegt.
    """
    ende: int | None = None
    for i in range(index, index - _KREUZUNG_KERZEN - 1, -1):
        darunter = _below(series, i) if i >= 0 else None
        if darunter is None:
            return None
        if darunter:
            ende = i
            break
    if ende is None:
        return 0
    dauer = 0
    while ende - dauer >= 0 and _below(series, ende - dauer):
        dauer += 1
    return dauer
