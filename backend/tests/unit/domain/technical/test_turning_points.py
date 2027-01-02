"""Tests der Wende-Punkte (ADR 0080, ADR 0081)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ai_trading_analyst.domain.screening import Candle, CandleSeries, IndicatorValues
from ai_trading_analyst.domain.technical.snapshot import average_true_range
from ai_trading_analyst.domain.technical.turning_points import (
    ATR_LENGTH,
    TURNING_POINTS_VERSION,
    TurningPoints,
    TurningPointsRating,
    is_below_threshold,
    rate_turning_points,
    turning_points_at,
)

RUHIG = IndicatorValues(rsi=50.0, rsi_ma=50.0, ema5=99.0, ema20=100.0)


def reihe(
    schluesse: list[float], indikatoren: dict[int, IndicatorValues] | None = None
) -> CandleSeries:
    """Kerzen ohne Docht: Hoch und Tief sind der Schlusskurs."""
    beginn = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
    return CandleSeries(
        candles=tuple(
            Candle(beginn + timedelta(hours=i), i % 2 + 1, c, c, c, c, 1.0)
            for i, c in enumerate(schluesse)
        ),
        indicators=tuple((indikatoren or {}).get(i, RUHIG) for i in range(len(schluesse))),
    )


GEFALLEN = [100.0] * 40 + [100.0 - i for i in range(1, 21)] + [81.0, 82.0]
"""Faellt von 100 auf 80 und dreht um zwei: 62 Kerzen, Entscheidung an 61."""
ATR_ZWEI: list[float | None] = [2.0] * len(GEFALLEN)


class TestMerkmale:
    def test_rueckgang_platz_und_bewegung_an_einem_nachgerechneten_verlauf(self) -> None:
        punkte = turning_points_at(reihe(GEFALLEN), ATR_ZWEI, 61)

        assert punkte is not None
        assert punkte.decline_atr == pytest.approx((100 - 80) / 2)
        assert punkte.room_atr == pytest.approx((100 - 82) / 2)
        # Ab Kerze 31: 18 Punkte Weg netto, 22 Einzelschritte zu je einem.
        assert punkte.efficiency == pytest.approx(18 / 22)

    def test_der_tiefste_rsi_kommt_aus_den_letzten_zwoelf_kerzen(self) -> None:
        tief = replace(RUHIG, rsi=20.0)

        gerade_noch = turning_points_at(reihe(GEFALLEN, {50: tief}), ATR_ZWEI, 61)
        zu_alt = turning_points_at(reihe(GEFALLEN, {49: tief}), ATR_ZWEI, 61)

        assert gerade_noch is not None and gerade_noch.lowest_rsi == 20.0
        assert zu_alt is not None and zu_alt.lowest_rsi == 50.0

    def test_spaetere_kerzen_aendern_nichts(self) -> None:
        """Look-ahead-Verbot: Was nach der Entscheidung kommt, war an ihr
        nicht bekannt."""
        spaeter = [*GEFALLEN, 500.0, 1.0]
        atr: list[float | None] = [*ATR_ZWEI, 99.0, 99.0]

        assert turning_points_at(reihe(spaeter), atr, 61) == turning_points_at(
            reihe(GEFALLEN), ATR_ZWEI, 61
        )

    def test_ein_stehender_kurs_ist_keine_zuegige_bewegung(self) -> None:
        punkte = turning_points_at(reihe([100.0] * 60), [1.0] * 60, 59)

        assert punkte is not None and punkte.efficiency == 0.0

    @pytest.mark.parametrize(
        ("indikatoren", "atr", "index"),
        [
            pytest.param({}, ATR_ZWEI, 58, id="zu wenig Kerzen"),
            pytest.param({}, [None] * 62, 61, id="keine ATR"),
            pytest.param({61: replace(RUHIG, rsi_ma=None)}, ATR_ZWEI, 61, id="kein RSI-Mittel"),
            pytest.param({55: replace(RUHIG, rsi=None)}, ATR_ZWEI, 61, id="Loch im RSI"),
        ],
    )
    def test_ein_fehlender_wert_ergibt_keine_punktzahl(
        self, indikatoren: dict[int, IndicatorValues], atr: list[float | None], index: int
    ) -> None:
        assert turning_points_at(reihe(GEFALLEN, indikatoren), atr, index) is None


class TestPunktzahl:
    KEINER = TurningPoints(
        lowest_rsi=35.0, decline_atr=7.49, rsi_lead=9.99, room_atr=4.99, efficiency=0.149
    )

    def test_knapp_daneben_ist_kein_punkt(self) -> None:
        assert self.KEINER.points == 0

    @pytest.mark.parametrize(
        ("feld", "wert"),
        [
            ("lowest_rsi", 34.99),
            ("decline_atr", 7.5),
            ("rsi_lead", 10.0),
            ("room_atr", 5.0),
            ("efficiency", 0.15),
        ],
    )
    def test_jede_schwelle_bringt_genau_einen_punkt(self, feld: str, wert: float) -> None:
        assert replace(self.KEINER, **{feld: wert}).points == 1

    def test_alle_fuenf(self) -> None:
        assert TurningPoints(20.0, 12.0, 15.0, 8.0, 0.5).points == 5


class TestMeldeschwelle:
    """Die eine Regel fuer Meldung, Sperre und Dashboard (ADR 0081)."""

    @pytest.mark.parametrize(
        ("punkte", "schwelle", "darunter"),
        [
            pytest.param(2, 3, True, id="knapp darunter"),
            pytest.param(3, 3, False, id="genau erreicht"),
            pytest.param(0, 0, False, id="Schwelle null meldet alle"),
            pytest.param(None, 3, False, id="unbekannt ist nicht niedrig"),
            pytest.param(None, None, False, id="Zeile vor ADR 0081"),
        ],
    )
    def test_die_regel(self, punkte: int | None, schwelle: int | None, darunter: bool) -> None:
        assert is_below_threshold(punkte, schwelle) is darunter

    def test_die_punkte_des_laufs_sind_die_der_messung(self) -> None:
        """Dieselbe Rechnung wie ``measure-puts`` -- sonst gaelte die
        gemessene Schwelle nicht fuer das, was der Lauf meldet."""
        series = reihe(GEFALLEN)
        gemessen = turning_points_at(series, average_true_range(series.candles, ATR_LENGTH), 61)

        bewertung = rate_turning_points(series, 61, notification_threshold=3)

        assert gemessen is not None
        assert bewertung == TurningPointsRating(
            version=TURNING_POINTS_VERSION,
            points=gemessen.points,
            features=gemessen,
            notification_threshold=3,
        )

    def test_ohne_historie_ist_die_punktzahl_unbekannt(self) -> None:
        bewertung = rate_turning_points(reihe([100.0] * 20), 19, notification_threshold=3)

        assert bewertung.points is None and bewertung.features is None
        assert not bewertung.below_threshold

    def test_die_gespeicherte_punktzahl_gilt(self) -> None:
        """Auch wenn die Merkmale mit den heutigen Schwellen etwas anderes
        ergaeben."""
        alle_fuenf = TurningPoints(20.0, 12.0, 15.0, 8.0, 0.5)
        frueher = TurningPointsRating("wende-punkte-0.9", 2, alle_fuenf, 3)

        assert frueher.below_threshold
