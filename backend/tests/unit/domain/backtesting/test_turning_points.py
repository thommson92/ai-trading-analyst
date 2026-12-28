"""Tests der Wende-Punkte und der Blickformel (ADR 0080)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ai_trading_analyst.domain.backtesting.turning_points import (
    TurningPoints,
    look_score,
    turning_points_at,
)
from ai_trading_analyst.domain.screening import Candle, CandleSeries, IndicatorValues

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


class TestBlickformel:
    MITTEL = TurningPoints(
        lowest_rsi=37.5555, decline_atr=0.0, rsi_lead=7.2724, room_atr=4.7830, efficiency=0.1223
    )

    @staticmethod
    def _score(indikatoren: dict[int, IndicatorValues], punkte: TurningPoints) -> float | None:
        return look_score(reihe([100.0] * 62, indikatoren), [1.0] * 62, 61, punkte)

    def test_an_den_mittelwerten_bleiben_konstante_dauer_und_abstand(self) -> None:
        """Alle vier uebergebenen Merkmale stehen auf ihrem Mittel und tragen
        nichts bei. Es bleiben die Dauer (62 Kerzen, begrenzt durch die
        Reihe) und der Abstand null zum EMA 20."""
        dauer = 0.1765 * (62 - 19.1437) / 19.8096
        abstand = 1.0841 * (0 - 0.5337) / 0.6555

        assert self._score({}, self.MITTEL) == pytest.approx(-0.8041 + dauer + abstand)

    @pytest.mark.parametrize(
        ("feld", "streuung", "gewicht"),
        [
            ("rsi_lead", 6.7426, 0.7827),
            ("lowest_rsi", 6.8489, -0.4245),
            ("room_atr", 2.9611, 0.3402),
            ("efficiency", 0.0889, 0.5148),
        ],
    )
    def test_eine_streuung_mehr_bringt_genau_das_gewicht(
        self, feld: str, streuung: float, gewicht: float
    ) -> None:
        hoeher = replace(self.MITTEL, **{feld: getattr(self.MITTEL, feld) + streuung})
        vorher, nachher = self._score({}, self.MITTEL), self._score({}, hoeher)

        assert vorher is not None and nachher is not None
        assert nachher - vorher == pytest.approx(gewicht)

    def test_der_abstand_zum_ema20_zaehlt_in_atr(self) -> None:
        naeher = self._score({61: replace(RUHIG, ema20=99.5)}, self.MITTEL)
        auf = self._score({}, self.MITTEL)

        assert naeher is not None and auf is not None
        assert naeher - auf == pytest.approx(1.0841 * 0.5 / 0.6555)

    def test_ausreisser_sind_auf_drei_streuungen_begrenzt(self) -> None:
        weit = self._score({}, replace(self.MITTEL, room_atr=100.0))
        noch_weiter = self._score({}, replace(self.MITTEL, room_atr=1000.0))

        assert weit is not None and weit == noch_weiter

    def test_die_dauer_endet_vor_einer_frischen_kreuzung(self) -> None:
        darueber = replace(RUHIG, ema5=101.0)
        frisch = dict.fromkeys(range(56, 62), darueber)
        alt = dict.fromkeys(range(55, 62), darueber)
        kurz_davor = {**frisch, 53: darueber}

        lang = self._score(frisch, self.MITTEL)
        null = self._score(alt, self.MITTEL)
        zwei = self._score(kurz_davor, self.MITTEL)

        assert lang is not None and null is not None and zwei is not None
        assert lang - null == pytest.approx(0.1765 * 56 / 19.8096)
        assert zwei - null == pytest.approx(0.1765 * 2 / 19.8096)

    def test_ohne_durchschnitt_gibt_es_keinen_wert(self) -> None:
        assert self._score({61: replace(RUHIG, ema20=None)}, self.MITTEL) is None
