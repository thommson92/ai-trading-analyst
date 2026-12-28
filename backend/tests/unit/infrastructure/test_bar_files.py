"""Tests der Marktdatenquelle aus exportierten Dateien (ADR 0080)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_trading_analyst.domain.analysis import ContractSpec, MarketDataProviderError
from ai_trading_analyst.domain.screening import IntradayBar
from ai_trading_analyst.infrastructure.bar_files import (
    BAR_FILE_HEADER,
    BarFileError,
    BarFileSource,
    read_bar_file,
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
