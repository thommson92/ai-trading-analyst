"""Wende-Punkte und Blickformel (ADR 0080).

Beides beschreibt die **Lage** an einer Entscheidungskerze: Wie weit ist der
Kurs gefallen, und dreht er? Gerechnet wird nur mit Kerzen bis einschliesslich
der Entscheidungskerze.

Die Schwellen sind an acht Monaten abgelesen und bewusst Konstanten, keine
Konfiguration: Der Messplan legt sie vor der Messung fest. Wer sie aendert,
braucht neue Daten und ein neues ADR.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from ai_trading_analyst.domain.screening import CandleSeries

ATR_LENGTH = 14

_RSI_TIEF_KERZEN = 12
_HOCH_KERZEN = 60
_TIEF_KERZEN = 20
_EFFIZIENZ_KERZEN = 30
_KREUZUNG_KERZEN = 6

_RSI_TIEF_UNTER = 35.0
_RUECKGANG_AB = 7.5
_RSI_VORSPRUNG_AB = 10.0
_PLATZ_AB = 5.0
_EFFIZIENZ_AB = 0.15


@dataclass(frozen=True, slots=True)
class TurningPoints:
    """Die fuenf Merkmale und die Punktzahl daraus."""

    lowest_rsi: float
    decline_atr: float
    """Hoechstes Hoch der letzten 60 minus tiefstes Tief der letzten 20
    Kerzen, in ATR."""
    rsi_lead: float
    """RSI minus RSI-Durchschnitt."""
    room_atr: float
    """Hoechstes Hoch der letzten 60 Kerzen minus Schlusskurs, in ATR."""
    efficiency: float
    """Zurueckgelegte Strecke gegen Summe der Einzelschritte: 1 heisst
    geradlinig, 0 heisst hin und her."""

    @property
    def strong_decline(self) -> bool:
        return self.decline_atr >= _RUECKGANG_AB

    @property
    def points(self) -> int:
        return sum(
            (
                self.lowest_rsi < _RSI_TIEF_UNTER,
                self.strong_decline,
                self.rsi_lead >= _RSI_VORSPRUNG_AB,
                self.room_atr >= _PLATZ_AB,
                self.efficiency >= _EFFIZIENZ_AB,
            )
        )


def turning_points_at(
    series: CandleSeries, atr: Sequence[float | None], index: int
) -> TurningPoints | None:
    """Die Merkmale an ``index`` -- oder ``None``, sobald eines fehlt.

    Ein fehlendes Merkmal macht die Punktzahl unbekannt und nicht niedriger:
    Null Punkte sind eine Aussage ueber die Aktie, fehlende Historie ist eine
    ueber den Bestand.
    """
    if index < _HOCH_KERZEN - 1:
        return None
    spanne = atr[index]
    werte = series.indicator(index)
    rsi_fenster = [
        series.indicator(i).rsi for i in range(index - _RSI_TIEF_KERZEN + 1, index + 1)
    ]
    rsi_werte = [wert for wert in rsi_fenster if wert is not None]
    if (
        spanne is None
        or spanne <= 0.0
        or werte.rsi is None
        or werte.rsi_ma is None
        or len(rsi_werte) < _RSI_TIEF_KERZEN
    ):
        return None

    hoch = max(series.candle(i).high for i in range(index - _HOCH_KERZEN + 1, index + 1))
    tief = min(series.candle(i).low for i in range(index - _TIEF_KERZEN + 1, index + 1))
    schluss = series.candle(index).close
    return TurningPoints(
        lowest_rsi=min(rsi_werte),
        decline_atr=(hoch - tief) / spanne,
        rsi_lead=werte.rsi - werte.rsi_ma,
        room_atr=(hoch - schluss) / spanne,
        efficiency=_efficiency(series, index),
    )


def _efficiency(series: CandleSeries, index: int) -> float:
    schluesse = [series.candle(i).close for i in range(index - _EFFIZIENZ_KERZEN, index + 1)]
    weg = sum(abs(spaeter - frueher) for frueher, spaeter in pairwise(schluesse))
    if weg == 0.0:
        # Kein Schritt, also auch keine zuegige Bewegung -- kein Ersatzwert.
        return 0.0
    return abs(schluesse[-1] - schluesse[0]) / weg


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
