"""Tests zu Trend und Schwankung (ADR 0080, Nebenfragen)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ai_trading_analyst.domain.backtesting.market_context import (
    NO_CONTEXT,
    ContextSeries,
    VolatilityIndex,
    VolatilityIndexReading,
)
from ai_trading_analyst.domain.screening import Candle, CandleSeries, IndicatorValues

NEW_YORK = ZoneInfo("America/New_York")
LEER = IndicatorValues(None, None, None, None)


def reihe(schluesse: list[float], ohne: frozenset[int] = frozenset()) -> CandleSeries:
    """Zwei Kerzen je Kalendertag; ``ohne`` laesst einzelne weg."""
    beginn = datetime(2023, 1, 2, tzinfo=NEW_YORK)
    kerzen = tuple(
        Candle(
            (beginn + timedelta(days=i // 2)).replace(
                hour=(9, 12)[i % 2], minute=(30, 45)[i % 2]
            ),
            i % 2 + 1, c, c, c, c, 1.0,
        )
        for i, c in enumerate(schluesse)
        if i not in ohne
    )
    return CandleSeries(kerzen, (LEER,) * len(kerzen))


def zappelnd(ausschlaege: list[float]) -> list[float]:
    """Je Tag ein Schlusskurs, der um den angegebenen Ausschlag pendelt."""
    schluesse: list[float] = []
    for tag, ausschlag in enumerate(ausschlaege):
        schluesse += [100.0 + (ausschlag if tag % 2 else -ausschlag)] * 2
    return schluesse


class TestTrend:
    def test_drei_laengen_koennen_sich_widersprechen(self) -> None:
        """Langer Anstieg, dann ein Ruecksetzer: kurz unten, lang oben."""
        kurse = [100.0 + i for i in range(400)] + [430.0] * 20
        kontext = ContextSeries(reihe(kurse), NEW_YORK).at(419)

        assert kontext.above_average == (False, False, True)

    def test_zu_kurze_historie_bleibt_unbekannt(self) -> None:
        kontext = ContextSeries(reihe([100.0 + i for i in range(120)]), NEW_YORK)

        assert kontext.at(38).above_average == (None, None, None)
        assert kontext.at(39).above_average == (True, None, None)
        assert kontext.at(99).above_average == (True, True, None)


class TestSchwankung:
    def test_ein_ausbruch_steht_ganz_oben_und_ruhe_ganz_unten(self) -> None:
        tage = 300
        ausbruch = ContextSeries(reihe(zappelnd([1.0] * tage + [5.0] * 20 + [5.0])), NEW_YORK)
        ruhe = ContextSeries(reihe(zappelnd([1.0] * tage + [0.1] * 20 + [0.1])), NEW_YORK)

        assert ausbruch.at(2 * (tage + 20)).volatility_percentile == 1.0
        assert ruhe.at(2 * (tage + 20)).volatility_percentile == 0.0

    def test_der_tag_der_entscheidung_zaehlt_nicht_mit(self) -> None:
        """Look-ahead-Verbot: Sein Schlusskurs steht erst am Abend fest."""
        ruhig = zappelnd([1.0] * 300)
        mit_sturz = [*ruhig[:-2], 100.0, 20.0]

        assert (
            ContextSeries(reihe(mit_sturz), NEW_YORK).at(598).volatility_percentile
            == ContextSeries(reihe(ruhig), NEW_YORK).at(598).volatility_percentile
            is not None
        )

    def test_ohne_ein_volles_vergleichsjahr_unbekannt(self) -> None:
        kontext = ContextSeries(reihe(zappelnd([1.0] * 280)), NEW_YORK)

        # 20 Tage fuer den ersten Wert, 252 zum Vergleichen, einer davor.
        assert kontext.at(2 * 272).volatility_percentile is None
        assert kontext.at(2 * 273).volatility_percentile is not None


class TestAndereReihe:
    def test_gesucht_wird_dieselbe_kerze_nicht_dieselbe_position(self) -> None:
        markt = ContextSeries(reihe([100.0 + i for i in range(60)]), NEW_YORK)
        aktie = reihe([50.0] * 60, ohne=frozenset(range(10)))

        assert markt.at_candle_of(aktie, 40) == markt.at(50)

    def test_fehlt_die_kerze_ist_der_stand_unbekannt(self) -> None:
        markt = ContextSeries(reihe([100.0] * 60, ohne=frozenset({50})), NEW_YORK)

        assert markt.at_candle_of(reihe([50.0] * 60), 50) == NO_CONTEXT
        assert markt.at_candle_of(reihe([50.0] * 70), 65) == NO_CONTEXT


class TestVix:
    BEGINN = date(2023, 1, 2)

    def _index(self, staende: list[float]) -> VolatilityIndex:
        tage = {self.BEGINN + timedelta(days=i): wert for i, wert in enumerate(staende)}
        # Rueckwaerts uebergeben: Die Reihenfolge der Datei darf nichts aendern.
        return VolatilityIndex(dict(reversed(tage.items())))

    def test_rang_zaehlt_nur_die_252_tage_davor(self) -> None:
        """Ein Ausreisser am Anfang faellt am 253. Tag aus dem Fenster."""
        index = self._index([90.0, *[10.0] * 189, *[30.0] * 63, 20.0, 20.0])

        vorletzter = index.before(self.BEGINN + timedelta(days=254))
        letzter = index.before(self.BEGINN + timedelta(days=255))

        assert vorletzter is not None and letzter is not None
        assert vorletzter.level == 20.0
        assert vorletzter.percentile == 189 / 252
        assert letzter.percentile == 188 / 252

    def test_ohne_volles_vergleichsjahr_gibt_es_nur_den_stand(self) -> None:
        stand = self._index([15.0] * 252).before(self.BEGINN + timedelta(days=252))

        assert stand is not None
        assert stand.level == 15.0 and stand.percentile is None

    def test_der_stand_des_tages_selbst_zaehlt_nie(self) -> None:
        index = VolatilityIndex({date(2023, 1, 2): 15.0, date(2023, 1, 4): 16.0})

        vom_zweiten = VolatilityIndexReading(date(2023, 1, 2), 15.0, None)
        assert index.before(date(2023, 1, 2)) is None
        assert index.before(date(2023, 1, 3)) == vom_zweiten
        assert index.before(date(2023, 1, 4)) == vom_zweiten
