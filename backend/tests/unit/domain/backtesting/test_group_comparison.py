"""Tests des Gruppenvergleichs und der Bestehensgrenze (ADR 0080)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta

import pytest

from ai_trading_analyst.domain.backtesting.group_comparison import (
    GroupComparison,
    GroupMetrics,
    compare_groups,
    group_metrics,
    judge,
    select_best,
    weighted_metrics,
)
from ai_trading_analyst.domain.backtesting.options_trade import OptionTrade, TradeOutcome

STICHTAG = date(2024, 3, 1)


def trade(ueber_strike: bool = True, gewinn: float = 100.0, tag: date = STICHTAG) -> OptionTrade:
    return OptionTrade(
        entry_index=0,
        entry_date=tag,
        expiration=tag + timedelta(days=35),
        days_to_expiration=35,
        strike=100.0,
        underlying_at_entry=105.0,
        volatility=0.3,
        premium=1.0,
        delta=-0.25,
        capital_at_risk=10_000.0,
        held_outcome=TradeOutcome.EXPIRED_WORTHLESS if ueber_strike else TradeOutcome.ASSIGNED,
        held_profit=gewinn,
        managed_outcome=TradeOutcome.TAKE_PROFIT,
        managed_profit=0.0,
        managed_exit_index=1,
        underlying_at_expiration=101.0,
    )


class TestKennzahlen:
    def test_die_drei_zahlen_bleiben_getrennt(self) -> None:
        """Unter dem Strike und trotzdem mit Gewinn: Die Praemie faengt den
        Rutsch auf. Beides steht da, keines ersetzt das andere."""
        werte = group_metrics([trade(), trade(False, 50.0), trade(False, -500.0), trade()])

        assert werte is not None
        assert werte.trades == 4
        assert werte.above_strike == pytest.approx(0.5)
        assert werte.win_rate == pytest.approx(0.75)
        assert werte.mean_return == pytest.approx((100 + 50 - 500 + 100) / 4 / 10_000)

    def test_ohne_trades_gibt_es_keine_quote(self) -> None:
        assert group_metrics([]) is None
        assert weighted_metrics([]) is None
        assert compare_groups([], [trade()]) is None


class TestVergleich:
    def test_der_vorsprung_am_selben_tag_rechnet_den_markttag_heraus(self) -> None:
        """A steht nur an guten Tagen im Vorteil, weil dort mehr A-Trades
        liegen. Innerhalb der Tage gibt es keinen Unterschied."""
        gut, schlecht = STICHTAG, STICHTAG + timedelta(days=1)
        a = [trade(True, tag=gut)] * 9 + [trade(False, tag=schlecht)]
        b = [trade(True, tag=gut)] + [trade(False, tag=schlecht)] * 9

        vergleich = compare_groups(a, b)

        assert vergleich is not None
        assert vergleich.lead == pytest.approx(0.8)
        assert vergleich.same_day_lead == pytest.approx(0.0)

    def test_ein_tag_mit_vielen_trades_wiegt_mehr(self) -> None:
        """Ein Tag 1 gegen 1 mit vollem Unterschied, einer 9 gegen 9 ohne:
        Gewichte 0,5 und 4,5, also ein Zehntel und nicht die Haelfte."""
        duenn, voll = STICHTAG, STICHTAG + timedelta(days=1)

        vergleich = compare_groups(
            [trade(True, tag=duenn), *[trade(tag=voll)] * 9],
            [trade(False, tag=duenn), *[trade(tag=voll)] * 9],
        )

        assert vergleich is not None
        assert vergleich.same_day_lead == pytest.approx(0.1)

    def test_die_schwankungsbreite_zieht_ganze_bloecke(self) -> None:
        """25 Tage mit vollem Vorsprung, 25 ohne. Zwei Bloecke, also kann eine
        Ziehung nur 0, 0,5 oder 1 ergeben -- und 0 wie 1 treffen je ein
        Viertel. Einzeln gezogene Tage laegen eng um 0,5."""
        a, b = [], []
        for i in range(50):
            tag = STICHTAG + timedelta(days=i)
            a.append(trade(True, tag=tag))
            b.append(trade(i >= 25, tag=tag))

        vergleich = compare_groups(a, b)

        assert vergleich is not None
        assert vergleich.lead == pytest.approx(0.5)
        assert vergleich.band == (0.0, 1.0)

    def test_ohne_gemeinsamen_tag_bleibt_er_unbekannt(self) -> None:
        vergleich = compare_groups([trade()], [trade(tag=STICHTAG + timedelta(days=1))])

        assert vergleich is not None and vergleich.same_day_lead is None

    def test_jahre_nach_einstieg_und_fehlende_gruppe_als_luecke(self) -> None:
        ueber_silvester = date(2023, 12, 20)
        vergleich = compare_groups([trade(tag=ueber_silvester)], [trade()])

        assert vergleich is not None
        assert list(vergleich.by_year) == [2023, 2024]
        assert vergleich.by_year[2023][1] is None
        assert vergleich.by_year[2024][0] is None

    def test_die_schwankungsbreite_ist_wiederholbar_und_umfasst_den_vorsprung(self) -> None:
        a, b = [], []
        for i in range(200):
            tag = STICHTAG + timedelta(days=i)
            a.append(trade(i % 5 != 0, tag=tag))
            b.append(trade(i % 3 != 0, tag=tag))

        erster, zweiter = compare_groups(a, b), compare_groups(a, b)

        assert erster is not None and zweiter is not None
        assert erster.band == zweiter.band
        assert erster.band[0] <= erster.lead <= erster.band[1]


def vergleich(
    vorsprung: float = 0.05,
    jahre: Mapping[int, tuple[GroupMetrics | None, GroupMetrics | None]] | None = None,
) -> GroupComparison:
    return GroupComparison(
        a=werte(0.8 + vorsprung), b=werte(0.8), by_year=jahre or {},
        same_day_lead=None, band=(0.0, 0.0),
    )


def werte(quote: float, ertrag: float = 0.01, trades: int = 100) -> GroupMetrics:
    return GroupMetrics(trades, quote, quote, ertrag)


BESSER = (werte(0.85), werte(0.80))
SCHLECHTER = (werte(0.75), werte(0.80))


class TestBestehensgrenze:
    def test_bestanden_bei_drei_von_vier_jahren(self) -> None:
        urteil = judge(
            vergleich(jahre={2022: SCHLECHTER, 2023: BESSER, 2024: BESSER, 2025: BESSER})
        )

        assert urteil.passed
        assert urteil.years_won == (2023, 2024, 2025)

    def test_zwei_jahre_reichen_nicht(self) -> None:
        urteil = judge(
            vergleich(jahre={2022: SCHLECHTER, 2023: SCHLECHTER, 2024: BESSER, 2025: BESSER})
        )

        assert not urteil.passed

    def test_weniger_als_drei_punkte_reichen_nicht(self) -> None:
        alle = dict.fromkeys((2022, 2023, 2024, 2025), BESSER)

        assert judge(vergleich(0.031, alle)).passed
        assert not judge(vergleich(0.029, alle)).passed

    def test_genau_drei_punkte_scheitern_nicht_an_der_gleitkommazahl(self) -> None:
        alle = dict.fromkeys((2022, 2023, 2024, 2025), BESSER)
        genau = replace(vergleich(jahre=alle), a=werte(0.83), b=werte(0.80))

        assert genau.lead < 0.03
        assert judge(genau).passed

    def test_ein_duennes_jahr_und_eines_ausserhalb_zaehlen_nicht(self) -> None:
        a_duenn = (werte(0.9, trades=29), werte(0.8))
        b_duenn = (werte(0.9), werte(0.8, trades=29))
        gerade_genug = (werte(0.9, trades=30), werte(0.8, trades=30))
        jahre = {
            2021: BESSER, 2022: a_duenn, 2023: b_duenn, 2024: gerade_genug, 2025: BESSER,
            2026: BESSER,
        }

        assert judge(vergleich(jahre=jahre)).years_won == (2024, 2025)

    def test_ein_schlimmeres_schlechtestes_jahr_kippt_das_urteil(self) -> None:
        """Verglichen wird das schlechteste Jahr von A mit dem schlechtesten
        von B -- auch wenn es nicht dasselbe Jahr ist."""
        sturz = (werte(0.85, ertrag=-0.05), werte(0.80, ertrag=0.01))
        schwach = (werte(0.85, ertrag=0.01), werte(0.80, ertrag=-0.02))
        jahre = {2022: sturz, 2023: schwach, 2024: BESSER, 2025: BESSER}

        urteil = judge(vergleich(jahre=jahre))

        assert urteil.lead_reached and len(urteil.years_won) == 4
        assert not urteil.worst_year_held and not urteil.passed

    def test_ohne_ein_einziges_belastbares_jahr_nicht_bestanden(self) -> None:
        assert not judge(vergleich(jahre={})).passed


class TestAuswahl:
    def test_gleichrangige_teilen_sich_den_platz(self) -> None:
        auswahl = select_best([5, 3, 3, 3, 1], float, 2)

        assert auswahl == [(1.0, 5), *[(pytest.approx(1 / 3), 3)] * 3]

    def test_weniger_eintraege_als_plaetze(self) -> None:
        assert select_best([1, 2], float, 3) == [(1.0, 2), (1.0, 1)]
        assert select_best([], float, 3) == []
