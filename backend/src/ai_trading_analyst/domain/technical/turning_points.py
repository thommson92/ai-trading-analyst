"""Wende-Punkte (ADR 0080, ADR 0081).

Sie beschreiben die **Lage** an einer Entscheidungskerze: Wie weit ist der
Kurs gefallen, und dreht er? Gerechnet wird nur mit Kerzen bis einschliesslich
der Entscheidungskerze.

Im Tageslauf entscheiden sie allein darueber, ob ein Kandidat in der Meldung
steht. Ob eine Aktie Kandidat ist, entscheidet weiter ``domain.screening``.

Die Schwellen der Merkmale sind an acht Monaten abgelesen und bewusst
Konstanten, keine Konfiguration: Der Messplan legt sie vor der Messung fest.
Wer sie aendert, braucht neue Daten, ein neues ADR und eine neue Version.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from ai_trading_analyst.domain.screening import CandleSeries

from .snapshot import average_true_range

TURNING_POINTS_VERSION = "wende-punkte-1.0"
"""Steigt, wenn sich ein Merkmal oder seine Schwelle aendert."""

MAX_TURNING_POINTS = 5

ATR_LENGTH = 14

_RSI_TIEF_KERZEN = 12
_HOCH_KERZEN = 60
_TIEF_KERZEN = 20
_EFFIZIENZ_KERZEN = 30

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


def is_below_threshold(points: int | None, threshold: int | None) -> bool:
    """Bleibt ein Kandidat mit dieser Punktzahl aus der Meldung (ADR 0081)?

    Die eine Regel fuer Meldung, Wiederholsperre und Dashboard. Eine
    unbekannte Punktzahl ist keine niedrige, und ohne Schwelle -- Zeilen vor
    ADR 0081 -- wurde jeder Kandidat gemeldet.
    """
    return points is not None and threshold is not None and points < threshold


@dataclass(frozen=True, slots=True)
class TurningPointsRating:
    """Die Punkte eines Kandidaten, wie ein Lauf sie festgehalten hat.

    ``points`` steht neben den Merkmalen, obwohl es aus ihnen folgt: Beim
    Lesen gilt die gespeicherte Zahl und nicht, was die Schwellen von heute
    aus den alten Merkmalen machten.
    """

    version: str
    points: int | None
    """``None``, wenn ein Merkmal fehlt -- unbekannt, nicht null."""
    features: TurningPoints | None
    notification_threshold: int
    """Die Meldeschwelle dieses Laufs."""

    @property
    def below_threshold(self) -> bool:
        return is_below_threshold(self.points, self.notification_threshold)


def rate_turning_points(
    series: CandleSeries, index: int, *, notification_threshold: int
) -> TurningPointsRating:
    """Die Punkte an ``index``, gemessen an der Meldeschwelle des Laufs."""
    merkmale = turning_points_at(
        series, average_true_range(series.candles, ATR_LENGTH), index
    )
    return TurningPointsRating(
        version=TURNING_POINTS_VERSION,
        points=merkmale.points if merkmale is not None else None,
        features=merkmale,
        notification_threshold=notification_threshold,
    )
