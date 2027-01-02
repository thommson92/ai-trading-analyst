"""Tests der Marktdatenquelle aus exportierten Dateien (ADR 0080)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from ai_trading_analyst.domain.analysis import ContractSpec, MarketDataProviderError
from ai_trading_analyst.domain.screening import IntradayBar
from ai_trading_analyst.infrastructure.bar_files import (
    BAR_FILE_HEADER,
    BarFileError,
    BarFileSource,
    read_bar_file,
    read_vix_file,
)

ZEILE = "2026-01-05T14:30:00+00:00,1.0000,2.0000,0.5000,1.5000,100"


def schreibe(ordner: Path, name: str, *zeilen: str) -> Path:
    datei = ordner / f"{name}.bars.csv"
    datei.write_text("\n".join(zeilen) + "\n", encoding="utf-8")
    return datei


def test_liest_eine_zeile_mit_zeitzone(tmp_path: Path) -> None:
    assert read_bar_file(schreibe(tmp_path, "a", BAR_FILE_HEADER, ZEILE)) == (
        IntradayBar(datetime(2026, 1, 5, 14, 30, tzinfo=UTC), 1.0, 2.0, 0.5, 1.5, 100.0),
    )


@pytest.mark.parametrize(
    ("zeilen", "meldung"),
    [
        pytest.param(("datum,kurs", ZEILE), "Kopfzeile", id="fremdes Format"),
        pytest.param((BAR_FILE_HEADER, ZEILE, ZEILE[:40]), "Zeile 3", id="abgeschnitten"),
        pytest.param(
            (BAR_FILE_HEADER, ZEILE.replace("+00:00", "")), "naiver Zeitstempel", id="ohne Zone"
        ),
        pytest.param((BAR_FILE_HEADER, ZEILE.replace("1.5000", "x")), "Zeile 2", id="keine Zahl"),
    ],
)
def test_eine_unlesbare_datei_nennt_die_stelle(
    tmp_path: Path, zeilen: tuple[str, ...], meldung: str
) -> None:
    with pytest.raises(BarFileError, match=meldung):
        read_bar_file(schreibe(tmp_path, "a", *zeilen))


def test_die_dateien_sind_die_aktienliste(tmp_path: Path) -> None:
    schreibe(tmp_path, "brk b", BAR_FILE_HEADER, ZEILE)
    schreibe(tmp_path, "aapl", BAR_FILE_HEADER, ZEILE)
    (tmp_path / "notiz.txt").write_text("keine Kurse", encoding="utf-8")
    quelle = BarFileSource(tmp_path)

    assert [c.symbol for c in quelle.contracts()] == ["AAPL", "BRK B"]
    assert len(quelle.fetch_intraday_bars(ContractSpec("BRK B"))) == 1


def test_eine_kaputte_datei_kostet_nur_diese_aktie(tmp_path: Path) -> None:
    """Als Fehler des Marktdatenanbieters -- daran haengt die Isolation."""
    schreibe(tmp_path, "aapl", "Unsinn")

    with pytest.raises(MarketDataProviderError, match=r"aapl\.bars\.csv"):
        BarFileSource(tmp_path).fetch_intraday_bars(ContractSpec("AAPL"))


def test_vix_wird_je_tag_gelesen_und_ist_keine_aktie(tmp_path: Path) -> None:
    (tmp_path / "VIX.daily.csv").write_text(
        "date,close\n2026-01-05,14.50\n2026-01-06,15.25\n", encoding="utf-8"
    )

    assert read_vix_file(tmp_path) == {date(2026, 1, 5): 14.5, date(2026, 1, 6): 15.25}
    assert BarFileSource(tmp_path).contracts() == ()


def test_ohne_vix_datei_gibt_es_keinen_ersatz(tmp_path: Path) -> None:
    assert read_vix_file(tmp_path) is None


@pytest.mark.parametrize(
    ("inhalt", "meldung"),
    [
        pytest.param("", "Kopfzeile", id="leer"),
        pytest.param("date,close\n", "keinen einzigen Tag", id="nur Kopfzeile"),
        pytest.param("DATE,OPEN,HIGH,LOW,CLOSE\n", "Kopfzeile", id="fremdes Format"),
        pytest.param("date,close\n2026-01-05,14.5\n2026-01", "Zeile 3", id="abgeschnitten"),
        pytest.param("date,close\n01/05/2026,14.5\n", "Zeile 2", id="anderes Datum"),
    ],
)
def test_eine_unlesbare_vix_datei_nennt_die_stelle(
    tmp_path: Path, inhalt: str, meldung: str
) -> None:
    (tmp_path / "VIX.daily.csv").write_text(inhalt, encoding="utf-8")

    with pytest.raises(BarFileError, match=meldung):
        read_vix_file(tmp_path)
