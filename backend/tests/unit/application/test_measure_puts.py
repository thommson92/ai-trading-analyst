"""Tests des Messlaufs zu den Wende-Punkten (ADR 0080)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import NAMESPACE_DNS, uuid5
from zoneinfo import ZoneInfo

import pytest

from ai_trading_analyst.application.measure_puts import (
    FRESH_UNTIL,
    MARKET_SYMBOL,
    MeasurePutsUseCase,
    PutMeasurement,
)
from ai_trading_analyst.domain.analysis import (
    MarketDataProvider,
    MarketDataProviderError,
    Stock,
)
from ai_trading_analyst.domain.backtesting import (
    find_historical_decisions,
    group_into_episodes,
)
from ai_trading_analyst.domain.backtesting.market_context import VolatilityIndex
from ai_trading_analyst.domain.backtesting.options_trade import (
    OptionsBacktestParameters,
    simulate_put_sale,
)
from ai_trading_analyst.domain.screening import (
    CandidateRuleParameters,
    Candle,
    CandleSeries,
    IndicatorParameters,
    compute_indicator_values,
)

NEW_YORK = ZoneInfo("America/New_York")
REGEL = CandidateRuleParameters(
    required_crossing_signals=2, signal_lookback_previous_candles=5, warmup_candles=250
)
OPTIONEN = OptionsBacktestParameters()


def kurve(kerzen: int = 700, *, sturz_an: int | None = None) -> CandleSeries:
    """Zwei Kerzen je Werktag ab Februar 2025, in Wellen steigend.

    Die Wellen liefern Ueberverkauft-Phasen und Kreuzungen, also echte
    Kandidaten. ``sturz_an`` halbiert den Kurs ab dieser Kerze.
    """
    tag = datetime(2025, 2, 3, tzinfo=NEW_YORK)
    reihe = []
    for i in range(kerzen):
        if i and i % 2 == 0:
            tag += timedelta(days=3 if tag.weekday() == 4 else 1)
        kurs = 100 + 0.02 * i + 9 * math.sin(i / 11) + 2 * math.sin(i * 1.7)
        if sturz_an is not None and i >= sturz_an:
            kurs /= 2
        zeit = tag.replace(hour=(9, 12)[i % 2], minute=(30, 45)[i % 2])
        reihe.append(Candle(zeit, i % 2 + 1, kurs, kurs + 0.6, kurs - 0.6, kurs, 1.0))
    indikatoren = compute_indicator_values(
        [kerze.close for kerze in reihe], IndicatorParameters(14, "wilder", 14, "sma", 5, 20)
    )
    return CandleSeries(tuple(reihe), indikatoren)


class Anbieter(MarketDataProvider):
    def __init__(self, reihen: dict[str, CandleSeries | None]) -> None:
        self._reihen = reihen

    def list_stocks(self) -> Sequence[Stock]:
        return tuple(Stock(uuid5(NAMESPACE_DNS, s), s, "NYSE") for s in self._reihen)

    def get_candle_series(self, stock: Stock) -> CandleSeries:
        reihe = self._reihen[stock.symbol]
        if reihe is None:
            raise MarketDataProviderError("lueckenhaft")
        return reihe


def messen(
    reihen: dict[str, CandleSeries | None], excluded: frozenset[str] = frozenset()
) -> PutMeasurement:
    return MeasurePutsUseCase(Anbieter(reihen), REGEL, OPTIONEN, NEW_YORK).execute(excluded)


@pytest.fixture(scope="module")
def reihe() -> CandleSeries:
    return kurve()


@pytest.fixture(scope="module")
def messung(reihe: CandleSeries) -> PutMeasurement:
    return messen({"AAA": reihe, MARKET_SYMBOL: kurve()})


def test_der_ausschnitt_ergibt_dieselben_trades_wie_die_ganze_reihe(
    reihe: CandleSeries, messung: PutMeasurement
) -> None:
    """Der Ausschnitt ist eine Beschleunigung. Weicht auch nur ein Feld ab,
    misst der Lauf etwas anderes als der Optionsbacktest."""
    erwartet = [
        trade
        for index in range(REGEL.warmup_candles, len(reihe), 2)
        if (trade := simulate_put_sale(reihe, index, OPTIONEN, exchange_timezone=NEW_YORK))
    ]

    assert len(erwartet) > 100
    assert [b.trade for b in messung.observations] == erwartet
    assert messung.without_trade == (700 - 250) // 2 - len(erwartet)


def test_kandidaten_und_episoden_kommen_aus_der_bestehenden_regel(
    reihe: CandleSeries, messung: PutMeasurement
) -> None:
    entscheidungen = find_historical_decisions(reihe, REGEL)
    erste = {episode[0].index for episode in group_into_episodes(entscheidungen)}
    gemessen = {b.trade.entry_index for b in messung.observations}

    assert erste
    assert {b.trade.entry_index for b in messung.observations if b.qualifies} == {
        e.index for e in entscheidungen
    } & gemessen
    assert {b.trade.entry_index for b in messung.observations if b.first_of_episode} == (
        erste & gemessen
    )


def test_der_markt_ist_kontext_und_keine_aktie(messung: PutMeasurement) -> None:
    assert messung.stocks == 1
    assert {b.symbol for b in messung.observations} == {"AAA"}
    assert messung.market_available
    # Dieselbe Reihe als Markt: Beide Einordnungen muessen uebereinstimmen.
    assert all(b.market == b.stock for b in messung.observations)


def test_ohne_markt_bleiben_seine_felder_leer(reihe: CandleSeries) -> None:
    ohne = messen({"AAA": reihe})

    assert not ohne.market_available
    assert all(b.market.above_average == (None, None, None) for b in ohne.observations)
    fragen = [*ohne.evaluation.fresh.side, *ohne.evaluation.known.side]
    assert all(f.comparison is None for f in fragen if f.label.startswith("S&P 500"))
    assert any(f.label.startswith("S&P 500") for f in fragen)


def test_die_zeitraeume_trennen_nach_verfall(messung: PutMeasurement) -> None:
    neu = [b for b in messung.observations if b.trade.expiration < FRESH_UNTIL]
    alt = [b for b in messung.observations if b.trade.expiration >= FRESH_UNTIL]
    alle_neu = messung.evaluation.fresh.by_points[0].metrics
    alle_alt = messung.evaluation.known.by_points[0].metrics

    assert neu and alt
    assert alle_neu is not None and alle_neu.trades == len(neu)
    assert alle_alt is not None and alle_alt.trades == len(alt)


def test_die_gegenprobe_prueft_denselben_strike_nach_25_handelstagen(
    reihe: CandleSeries, messung: PutMeasurement
) -> None:
    for b in messung.observations:
        ziel = b.trade.entry_index + 50
        erwartet = reihe.candle(ziel).close >= b.trade.strike if ziel < len(reihe) else None
        assert b.above_strike_after_fixed_term is erwartet

    alle = [b.above_strike_after_fixed_term for b in messung.observations]
    assert {True, False} <= set(alle)
    haupt = messung.evaluation.fresh.main[0]
    assert haupt.fixed_term is not None and all(0 <= anteil <= 1 for anteil in haupt.fixed_term)


def test_ausgeschlossene_und_fehlerhafte_aktien_stehen_im_ergebnis(
    reihe: CandleSeries,
) -> None:
    ergebnis = messen({"AAA": reihe, "KAPUTT": None, "WEG": reihe}, frozenset({"WEG"}))

    assert ergebnis.excluded == ("WEG",)
    assert ergebnis.failed == {"KAPUTT": "lueckenhaft"}
    assert ergebnis.stocks == 1


def test_eine_kaputte_marktreihe_kostet_nur_die_marktfragen(reihe: CandleSeries) -> None:
    ergebnis = messen({"AAA": reihe, MARKET_SYMBOL: None})

    assert ergebnis.failed == {MARKET_SYMBOL: "lueckenhaft"}
    assert not ergebnis.market_available
    assert ergebnis.observations


def test_der_markt_laesst_sich_ausschliessen_und_wird_auf_spruenge_geprueft(
    reihe: CandleSeries,
) -> None:
    ohne = messen({"AAA": reihe, MARKET_SYMBOL: reihe}, frozenset({MARKET_SYMBOL}))
    mit_sprung = messen({"AAA": reihe, MARKET_SYMBOL: kurve(sturz_an=501)})

    assert ohne.excluded == (MARKET_SYMBOL,)
    assert not ohne.market_available
    assert [s.symbol for s in mit_sprung.jumps] == [MARKET_SYMBOL]


def test_der_vix_stammt_vom_handelstag_vor_dem_einstieg(reihe: CandleSeries) -> None:
    """Look-ahead-Verbot: Der Schlussstand vom Einstiegstag steht erst fest,
    wenn laengst entschieden ist. Montags zaehlt der Freitag."""
    tage = sorted({kerze.timestamp.date() for kerze in reihe.candles})
    staende = {tag: float(nummer) for nummer, tag in enumerate(tage)}
    ergebnis = MeasurePutsUseCase(
        Anbieter({"AAA": reihe}), REGEL, OPTIONEN, NEW_YORK, VolatilityIndex(staende)
    ).execute()

    assert ergebnis.vix_available
    assert {b.trade.entry_date.weekday() for b in ergebnis.observations} == set(range(5))
    for b in ergebnis.observations:
        assert b.vix is not None
        assert b.vix.level == staende[b.trade.entry_date] - 1


def test_fehlt_ein_handelstag_ist_der_vix_unbekannt(reihe: CandleSeries) -> None:
    """Die Kerzenbildung meldet einen ganz fehlenden Tag nicht. Der Stand von
    vorgestern darf deshalb nicht als der von gestern durchgehen -- und ein
    verkuerzter Vortag mit nur einer Kerze ist kein fehlender."""
    tage = sorted({kerze.timestamp.date() for kerze in reihe.candles})
    vix = VolatilityIndex(dict.fromkeys(tage, 15.0))
    ganz, halb = tage[200], tage[220]
    behalten = [
        i
        for i, kerze in enumerate(reihe.candles)
        if kerze.timestamp.date() != ganz
        and not (kerze.timestamp.date() == halb and kerze.daily_candle_index == 2)
    ]
    gekuerzt = CandleSeries(
        tuple(reihe.candles[i] for i in behalten), tuple(reihe.indicators[i] for i in behalten)
    )

    ergebnis = MeasurePutsUseCase(
        Anbieter({"AAA": gekuerzt}), REGEL, OPTIONEN, NEW_YORK, vix
    ).execute()

    assert [b.trade.entry_date for b in ergebnis.observations if b.vix is None] == [tage[201]]
    assert tage[221] in {b.trade.entry_date for b in ergebnis.observations}


def test_nur_die_annahmen_des_messplans_entscheiden(reihe: CandleSeries) -> None:
    gegenprobe = MeasurePutsUseCase(
        Anbieter({"AAA": reihe}), REGEL, replace(OPTIONEN, volatility_uplift=1.3), NEW_YORK
    ).execute()

    assert messen({"AAA": reihe}).decides
    assert not gegenprobe.decides


def test_ein_kurssturz_wird_gemeldet_und_bleibt_in_der_messung() -> None:
    """Ein echter Sturz ist genau der Verlust, um den es geht."""
    mit_sturz = messen({"AAA": kurve(sturz_an=501)})

    assert [(s.symbol, s.day.isoformat()) for s in mit_sturz.jumps] == [("AAA", "2026-01-19")]
    betroffen = [
        b
        for b in mit_sturz.observations
        if b.trade.entry_date.isoformat() < "2026-01-19" <= b.trade.expiration.isoformat()
    ]
    assert betroffen
    assert all(b.trade.held_profit < 0 for b in betroffen)


def test_auswahl_nach_punkten_nimmt_je_tag_hoechstens_drei(reihe: CandleSeries) -> None:
    fuenf = messen(dict.fromkeys(("A", "B", "C", "D", "E"), reihe))
    kandidaten = fuenf.evaluation.known.by_points[1].metrics
    je_tag = {zeile.label: zeile.metrics for zeile in fuenf.evaluation.known.selection}

    assert kandidaten is not None
    auswahl = je_tag["3 je Tag nach Punkten"]
    assert auswahl is not None and auswahl.trades == kandidaten.trades * 3 // 5
