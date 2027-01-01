"""Der Messplan an handgebauten Beobachtungen (ADR 0080).

Hier zaehlt nur die **Zuordnung**: welcher Trade in welcher Gruppe landet und
woraus das Urteil entsteht. Jede Gruppe bekommt dafuer eine eigene, sonst
nirgends vorkommende Zahl von Trades.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from ai_trading_analyst.application.measure_puts import (
    NamedComparison,
    PutObservation,
    evaluate,
    market_breadth,
)
from ai_trading_analyst.domain.backtesting.market_context import (
    NO_CONTEXT,
    MarketContext,
    VolatilityIndexReading,
)
from ai_trading_analyst.domain.backtesting.options_trade import OptionTrade, TradeOutcome
from ai_trading_analyst.domain.backtesting.turning_points import TurningPoints

NEU = date(2024, 3, 5)


def punkte(anzahl: int, *, rueckgang: bool) -> TurningPoints:
    """``anzahl`` Punkte, davon einer der Rueckgang -- oder eben nicht."""
    weitere = anzahl - rueckgang
    return TurningPoints(
        lowest_rsi=20.0 if weitere >= 1 else 50.0,
        decline_atr=10.0 if rueckgang else 1.0,
        rsi_lead=15.0 if weitere >= 2 else 0.0,
        room_atr=8.0 if weitere >= 3 else 1.0,
        efficiency=0.5 if weitere >= 4 else 0.0,
    )


def beobachtung(
    anzahl: int | None = 0,
    *,
    rueckgang: bool = False,
    regel: bool = False,
    erster: bool = False,
    ueber: bool = True,
    tag: date = NEU,
    verfall: date | None = None,
    blick: float | None = 0.0,
    aktie: MarketContext = NO_CONTEXT,
    markt: MarketContext = NO_CONTEXT,
    vix: VolatilityIndexReading | None = None,
) -> PutObservation:
    trade = OptionTrade(
        entry_index=0,
        entry_date=tag,
        expiration=verfall or tag + timedelta(days=30),
        days_to_expiration=30,
        strike=100.0,
        underlying_at_entry=105.0,
        volatility=0.3,
        premium=1.0,
        delta=-0.25,
        capital_at_risk=10_000.0,
        held_outcome=TradeOutcome.EXPIRED_WORTHLESS if ueber else TradeOutcome.ASSIGNED,
        held_profit=100.0 if ueber else -100.0,
        managed_outcome=TradeOutcome.TAKE_PROFIT,
        managed_profit=0.0,
        managed_exit_index=1,
        underlying_at_expiration=100.0,
    )
    return PutObservation(
        symbol="AAA",
        trade=trade,
        turning_points=None if anzahl is None else punkte(anzahl, rueckgang=rueckgang),
        look=blick,
        qualifies=regel,
        first_of_episode=erster,
        above_strike_after_fixed_term=None,
        stock=aktie,
        market=markt,
        vix=vix,
    )


def groessen(frage: NamedComparison) -> tuple[int, int]:
    assert frage.comparison is not None
    return frage.comparison.a.trades, frage.comparison.b.trades


def test_jede_hauptfrage_bekommt_ihre_gruppen() -> None:
    auswertung = evaluate(
        [
            # Kein Kandidat: 3 Punkte ohne Rueckgang, 1 Punkt aus dem Rueckgang.
            *[beobachtung(3)] * 1,
            *[beobachtung(1, rueckgang=True)] * 2,
            # Regel erfuellt, aber nicht der erste Trigger.
            *[beobachtung(4, rueckgang=True, regel=True)] * 4,
            # Erste Trigger mit vielen und mit wenigen Punkten.
            *[beobachtung(3, rueckgang=True, regel=True, erster=True)] * 8,
            *[beobachtung(2, regel=True, erster=True)] * 16,
            # Ohne Punktzahl: in keiner Gruppe.
            *[beobachtung(None, regel=True, erster=True)] * 32,
        ]
    )
    h1, h2, h3 = auswertung.fresh.main

    assert groessen(h1) == (2 + 4 + 8, 1 + 16)
    assert groessen(h2) == (8, 16)
    assert groessen(h3) == (4 + 8, 1)


def test_uebersicht_zaehlt_kandidaten_je_punktzahl() -> None:
    uebersicht = evaluate(
        [
            b
            for anzahl in range(6)
            for b in [beobachtung(anzahl, rueckgang=anzahl == 5, erster=True)] * (anzahl + 1)
        ]
        + [beobachtung(5, rueckgang=True)] * 50
    ).fresh.by_points

    gezaehlt = [zeile.metrics.trades if zeile.metrics else 0 for zeile in uebersicht]
    assert gezaehlt == [21 + 50, 21, 1, 2, 3, 4, 5, 6]


def test_der_stichtag_trennt_am_verfall_und_nicht_am_einstieg() -> None:
    vorher = beobachtung(tag=date(2026, 2, 27), verfall=date(2026, 3, 31))
    danach = beobachtung(tag=date(2026, 2, 27), verfall=date(2026, 4, 1))

    auswertung = evaluate([vorher, danach, danach])

    neu, bekannt = auswertung.fresh.by_points[0], auswertung.known.by_points[0]
    assert neu.metrics is not None and neu.metrics.trades == 1
    assert bekannt.metrics is not None and bekannt.metrics.trades == 2


def jahrgang(jahr: int, *, a_besser: bool) -> list[PutObservation]:
    """Je 40 Kandidaten mit vielen und mit wenigen Punkten."""
    tag = date(jahr, 3, 5)
    return [
        beobachtung(
            4 if viele else 0,
            erster=True,
            tag=tag + timedelta(days=i),
            ueber=viele is a_besser or i % 2 == 0,
        )
        for viele in (True, False)
        for i in range(40)
    ]


def test_das_urteil_kommt_nur_aus_den_neuen_daten() -> None:
    gute_jahre = [b for jahr in (2022, 2023, 2024, 2025) for b in jahrgang(jahr, a_besser=True)]
    schlechtes_jahr = jahrgang(2026, a_besser=False)
    # 2026 beginnt der Verfall am 04.04.: alles im Ablesezeitraum.
    assert min(b.trade.expiration for b in schlechtes_jahr) == date(2026, 4, 4)

    urteil = evaluate(gute_jahre + schlechtes_jahr).verdicts["H2"]
    umgekehrt = evaluate(
        [b for jahr in (2022, 2023, 2024, 2025) for b in jahrgang(jahr, a_besser=False)]
    ).verdicts["H2"]

    assert urteil is not None and urteil.passed
    assert urteil.years_won == (2022, 2023, 2024, 2025)
    assert umgekehrt is not None and not umgekehrt.passed


def test_ohne_neue_daten_gibt_es_kein_urteil() -> None:
    verdicts = evaluate(jahrgang(2026, a_besser=True)).verdicts

    assert verdicts == {"H1": None, "H2": None, "H3": None}


def seite(beobachtungen: list[PutObservation]) -> dict[str, NamedComparison]:
    return {frage.label: frage for frage in evaluate(beobachtungen).fresh.side}


class TestNebenfragen:
    def test_trend_und_schwankung_von_aktie_und_markt(self) -> None:
        def kandidat(aktie: MarketContext, markt: MarketContext) -> PutObservation:
            return beobachtung(erster=True, aktie=aktie, markt=markt)

        fragen = seite(
            [
                *[
                    kandidat(
                        MarketContext((True, False, True), 0.90),
                        MarketContext((False, False, None), 0.10),
                    )
                ]
                * 2,
                *[
                    kandidat(
                        MarketContext((False, True, True), 0.89),
                        MarketContext((True, False, True), 0.09),
                    )
                ]
                * 3,
            ]
        )

        assert groessen(fragen["Aktie: Trend 20 Tage"]) == (2, 3)
        assert groessen(fragen["Aktie: Trend 50 Tage"]) == (3, 2)
        assert fragen["Aktie: Trend 200 Tage"].comparison is None
        assert groessen(fragen["Aktie: Schwankung aussergewoehnlich hoch"]) == (2, 3)
        assert groessen(fragen["S&P 500: Trend 20 Tage"]) == (3, 2)
        assert groessen(fragen["S&P 500: Schwankung nicht zu ruhig"]) == (2, 3)

    def test_die_trendkombination_laesst_gleichlauf_aussen_vor(self) -> None:
        lagen = {
            (False, True, True): 1,
            (True, True, False): 2,
            (True, True, True): 4,
            (False, False, False): 8,
        }
        fragen = seite(
            [
                b
                for lage, anzahl in lagen.items()
                for b in [beobachtung(erster=True, aktie=MarketContext(lage, None))] * anzahl
            ]
        )

        assert groessen(fragen["Aktie: Trendkombination"]) == (1, 2)

    def test_vix_nach_rang_und_nach_stand(self) -> None:
        """Hoher Stand und hoher Rang fallen auseinander, wenn der VIX lange
        hoch war -- deshalb gibt es beide Fragen."""
        lagen = {
            VolatilityIndexReading(NEU, 20.0, 0.05): 1,
            VolatilityIndexReading(NEU, 19.9, 0.90): 2,
            VolatilityIndexReading(NEU, 35.0, 0.50): 4,
            VolatilityIndexReading(NEU, 12.0, None): 8,
            None: 16,
        }
        fragen = seite(
            [
                b
                for lage, anzahl in lagen.items()
                for b in [beobachtung(erster=True, vix=lage)] * anzahl
            ]
        )

        assert groessen(fragen["VIX: aussergewoehnlich hoch"]) == (2, 1 + 4)
        assert groessen(fragen["VIX: nicht zu ruhig"]) == (2 + 4, 1)
        assert groessen(fragen["VIX: Stand"]) == (1 + 4, 2 + 8)
        assert {(f.label_a, f.label_b) for f in fragen.values() if "VIX" in f.label} == {
            ("ab 90%-Rang", "darunter"),
            ("ab 10%-Rang", "darunter"),
            ("ab 20", "darunter"),
        }

    def test_die_marktbreite_zaehlt_alle_aktien_nicht_nur_kandidaten(self) -> None:
        def aktie(darueber: bool, tag: date, erster: bool = False) -> PutObservation:
            kontext = MarketContext((darueber, None, None), None)
            return beobachtung(erster=erster, tag=tag, aktie=kontext)

        heiss, lau = NEU, NEU + timedelta(days=1)
        beobachtungen = [
            *[aktie(True, heiss, erster=True)] * 3,
            *[aktie(False, heiss)] * 2,
            *[aktie(True, lau, erster=True)] * 2,
            *[aktie(False, lau)] * 3,
        ]

        assert market_breadth(beobachtungen) == {
            heiss: pytest.approx(0.6),
            lau: pytest.approx(0.4),
        }
        assert groessen(seite(beobachtungen)["Marktbreite hoch"]) == (3, 2)


def test_die_auswahl_nimmt_je_tag_drei_und_je_woche_zwei() -> None:
    """Montag und Dienstag je fuenf Kandidaten. Die Besten nach Punkten halten
    den Strike, die Besten nach der Blickformel nicht."""
    montag = date(2024, 3, 4)
    kandidaten = [
        beobachtung(
            4 if gut else 0,
            blick=-1.0 if gut else 1.0,
            erster=True,
            ueber=gut,
            tag=montag + timedelta(days=tag),
        )
        for tag in (0, 1)
        for gut in (True, True, True, False, False)
    ]
    # Eine Woche spaeter ein einzelner: Ein freier Platz bleibt frei.
    kandidaten.append(beobachtung(4, erster=True, tag=montag + timedelta(days=7)))

    auswahl = {z.label: z.metrics for z in evaluate(kandidaten).fresh.selection}

    def quote(name: str) -> tuple[int, float]:
        werte = auswahl[name]
        assert werte is not None
        return werte.trades, werte.above_strike

    assert quote("3 je Tag nach Punkten") == pytest.approx((7, 1.0))
    assert quote("3 je Tag nach Blickformel") == pytest.approx((7, (2 * 1 + 1) / 7))
    assert quote("3 je Tag zufaellig") == pytest.approx((7, (6 * 0.6 + 1) / 7))
    assert quote("2 je Woche nach Punkten") == pytest.approx((3, 1.0))
    assert quote("2 je Woche nach Blickformel") == pytest.approx((3, 1 / 3))
