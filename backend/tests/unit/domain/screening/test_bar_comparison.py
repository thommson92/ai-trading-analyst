"""Der Abgleich von Bestand und Anbieterantwort (ADR 0075)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from ai_trading_analyst.domain.screening import IntradayBar, compare_closes

BEGINN = datetime(2026, 9, 2, 13, 30, tzinfo=UTC)


def bars(*schlusskurse: float, versatz: int = 0) -> list[IntradayBar]:
    return [
        IntradayBar(
            start=BEGINN + timedelta(minutes=15 * (index + versatz)),
            open=kurs,
            high=kurs,
            low=kurs,
            close=kurs,
            volume=1_000.0,
        )
        for index, kurs in enumerate(schlusskurse)
    ]


def test_gleiche_reihen_weichen_nicht_ab() -> None:
    vergleich = compare_closes(bars(158.37, 158.4), bars(158.37, 158.4))

    assert vergleich.common == 2
    assert vergleich.deviations == ()


def test_nur_gemeinsame_zeitstempel_zaehlen() -> None:
    """Neue Bars der Antwort sind kein Befund -- wegen ihnen wurde gefragt."""
    vergleich = compare_closes(bars(100.0, 101.0), bars(101.0, 80.0, 81.0, versatz=1))

    assert vergleich.common == 1
    assert vergleich.deviations == ()


@pytest.mark.parametrize("faktor", [2.0, 1.5, 1.25, 0.1])
def test_jedes_splitverhaeltnis_faellt_auf(faktor: float) -> None:
    """Auch 3:2, 5:4 und der umgekehrte Split -- eine Sprungschwelle von 1,5
    haette die kleinen uebersehen."""
    alt = [158.4, 159.0, 157.2]
    vergleich = compare_closes(bars(*alt), bars(*(kurs / faktor for kurs in alt)))

    assert vergleich.rebased
    assert len(vergleich.deviations) == 3
    assert vergleich.deviations[0].ratio == pytest.approx(faktor)


def test_ein_kurssturz_ist_kein_befund() -> None:
    """Halbiert sich der Kurs wirklich, stehen beide Seiten gleich da."""
    sturz = bars(158.0, 80.0, 79.0)

    assert compare_closes(sturz, sturz).deviations == ()


def test_eine_nachkorrektur_ist_eine_abweichung_aber_keine_neubereinigung() -> None:
    """Gemessen am 2027-01-01: AAPL 28 von 6490 Bars, hoechstens 0,005 Prozent."""
    vergleich = compare_closes(bars(231.24, 231.5, 231.7), bars(231.235, 231.5, 231.7))

    assert len(vergleich.deviations) == 1
    assert not vergleich.rebased
    assert vergleich.largest_deviation == pytest.approx(0.005 / 231.235)


def test_auch_eine_grosse_einzelne_abweichung_ist_kein_split() -> None:
    """Entschieden wird am Muster, nicht an der Groesse."""
    assert not compare_closes(bars(100.0, 101.0), bars(50.0, 101.0)).rebased


def test_ein_ganzer_abweichender_tag_ist_eine_neubereinigung() -> None:
    """Auch bei einem Verhaeltnis, das jede Toleranz durchliesse."""
    vergleich = compare_closes(bars(100.0, 101.0, 102.0), bars(99.9, 100.9, 101.9))

    assert vergleich.rebased_days == (date(2026, 9, 2),)


def test_die_tage_nach_dem_stichtag_gehoeren_nicht_dazu() -> None:
    """Die Handschrift eines Splits: davor alles, danach nichts."""
    tag = 96  # Viertelstunden
    alt = [*bars(160.0, 161.0), *bars(162.0, 163.0, versatz=tag), *bars(82.0, versatz=2 * tag)]
    neu = [*bars(80.0, 80.5), *bars(81.0, 81.5, versatz=tag), *bars(82.0, versatz=2 * tag)]

    assert compare_closes(alt, neu).rebased_days == (date(2026, 9, 2), date(2026, 9, 3))


def test_ein_angebrochener_tag_beweist_nichts() -> None:
    """Morgens von Hand geholt: ein Bar gespeichert, am Nachmittag kommen
    dreizehn. Die Nachkorrektur des einen ist kein ganzer Tag."""
    vergleich = compare_closes(
        [*bars(99.0), *bars(100.0, versatz=96)],
        [*bars(99.0), *bars(100.01, 101.0, 102.0, versatz=96)],
    )

    assert len(vergleich.deviations) == 1
    assert not vergleich.rebased


def test_weicht_alles_gemeinsame_ab_braucht_es_keinen_ganzen_tag() -> None:
    """Die Antwort beginnt erst am angebrochenen Tag des Bestands."""
    vergleich = compare_closes(bars(160.0, 161.0), bars(80.0, 80.5, 81.0))

    assert vergleich.rebased
    assert vergleich.rebased_days == ()
    assert "2 von 2 gemeinsamen Bars" in vergleich.describe_rebasing()


def test_ohne_gemeinsame_bars_ist_nichts_bewiesen() -> None:
    assert not compare_closes(bars(160.0), bars(80.0, versatz=1)).rebased


def test_ein_in_der_antwort_fehlender_bar_rettet_den_tag_nicht() -> None:
    """Massgeblich ist, was geliefert wurde -- und das weicht durchgehend ab."""
    alt = bars(160.0, 161.0, 162.0)
    neu = bars(80.0, 80.5)

    assert compare_closes(alt, neu).rebased_days == (date(2026, 9, 2),)


def test_die_groesste_abweichung_zaehlt_nach_beiden_seiten() -> None:
    vergleich = compare_closes(bars(99.0, 100.1, 100.0), bars(100.0, 100.0, 100.0))

    assert vergleich.largest_deviation == pytest.approx(0.01)


def test_ein_anderes_volumen_zaehlt_nicht() -> None:
    alt = bars(158.37)
    neu = [
        IntradayBar(
            start=alt[0].start, open=1.0, high=1.0, low=1.0, close=158.37, volume=2_000.0
        )
    ]

    assert compare_closes(alt, neu).deviations == ()


def test_abweichungen_stehen_zeitlich_geordnet() -> None:
    vergleich = compare_closes(list(reversed(bars(2.0, 4.0, 6.0))), bars(1.0, 2.0, 3.0))

    starts = [abweichung.start for abweichung in vergleich.deviations]
    assert starts == sorted(starts)


def test_die_beschreibung_nennt_anzahl_zeitraum_und_verhaeltnis() -> None:
    text = compare_closes(bars(158.0, 160.0, 80.0), bars(79.0, 80.0, 80.0)).describe_deviations()

    assert "2 von 3 gemeinsamen Bars" in text
    assert "2026-09-02T13:30:00+00:00 bis 2026-09-02T13:45:00+00:00" in text
    assert "2.0000 bis 2.0000" in text


def test_die_beschreibung_der_neubereinigung_nennt_den_splitfaktor() -> None:
    """Und laesst eine Nachkorrektur an einem anderen Tag aussen vor."""
    alt = [*bars(158.0, 160.0), *bars(81.0, 82.0, versatz=96)]
    neu = [*bars(79.0, 80.0), *bars(81.01, 82.0, versatz=96)]

    text = compare_closes(alt, neu).describe_rebasing()

    assert "1 Handelstag(e)" in text
    assert "2026-09-02 bis 2026-09-02" in text
    assert "2.0000 bis 2.0000" in text
