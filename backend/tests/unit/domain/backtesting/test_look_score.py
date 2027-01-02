"""Tests der Blickformel (ADR 0080, Anhang)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ai_trading_analyst.domain.backtesting.look_score import look_score
from ai_trading_analyst.domain.screening import Candle, CandleSeries, IndicatorValues
from ai_trading_analyst.domain.technical import TurningPoints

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
