"""Der Abgleich von Bestand und Anbieterantwort (ADR 0075)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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

    assert len(vergleich.deviations) == 3
    assert vergleich.deviations[0].ratio == pytest.approx(faktor)


def test_ein_kurssturz_ist_kein_befund() -> None:
    """Halbiert sich der Kurs wirklich, stehen beide Seiten gleich da."""
    sturz = bars(158.0, 80.0, 79.0)

    assert compare_closes(sturz, sturz).deviations == ()


def test_schon_ein_cent_zaehlt() -> None:
    """Exakt heisst exakt: Es gibt keine Toleranz, unter der etwas durchgeht."""
    assert len(compare_closes(bars(158.37), bars(158.38)).deviations) == 1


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
