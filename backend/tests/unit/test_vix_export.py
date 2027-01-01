"""Das Skript fuer die VIX-Tagesschluesse gegen eine nachgebaute TWS (ADR 0080)."""

from __future__ import annotations

import asyncio
import runpy
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from ai_trading_analyst.infrastructure.bar_files import read_vix_file

SKRIPT = Path(__file__).resolve().parents[3] / "scripts" / "vix_export.py"
HEUTE = datetime.now(ZoneInfo("America/New_York")).date()


@pytest.fixture(autouse=True)
def event_loop_fuer_ib_async() -> Iterator[None]:
    """``ib_async`` verlangt beim Import einen, das Skript setzt einen eigenen."""
    eigener = asyncio.new_event_loop()
    asyncio.set_event_loop(eigener)
    yield
    vom_skript = asyncio.get_event_loop()
    asyncio.set_event_loop(None)
    vom_skript.close()
    eigener.close()


def starte(
    ordner: Path, monkeypatch: pytest.MonkeyPatch, bars: list[Any]
) -> tuple[list[str], str | None]:
    """Was das Skript an der TWS getan hat und womit es endete."""
    import ib_async

    aufrufe: list[str] = []

    class FakeIB:
        def connect(self, host: str, port: int, **optionen: Any) -> None:
            assert optionen["readonly"] is True
            aufrufe.append("connect")

        def reqHistoricalData(  # noqa: N802
            self, contract: Any, **anfrage: Any
        ) -> list[Any]:
            assert (contract.secType, contract.symbol) == ("IND", "VIX")
            assert (anfrage["durationStr"], anfrage["barSizeSetting"]) == ("7 Y", "1 day")
            aufrufe.append("anfrage")
            return bars

        def disconnect(self) -> None:
            aufrufe.append("disconnect")

    monkeypatch.setattr(ib_async, "IB", FakeIB)
    ergebnis = runpy.run_path(str(SKRIPT))["main"](ordner)
    return aufrufe, ergebnis


def bar(tag: date, schluss: float) -> SimpleNamespace:
    return SimpleNamespace(date=tag, close=schluss)


def test_die_datei_passt_zur_messung_und_endet_gestern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der laufende Tag hat noch keinen Schlusskurs."""
    gestern = HEUTE - timedelta(days=1)

    aufrufe, fehler = starte(
        tmp_path, monkeypatch, [bar(date(2020, 1, 2), 12.47), bar(gestern, 16.5), bar(HEUTE, 99.0)]
    )

    assert aufrufe == ["connect", "anfrage", "disconnect"]
    assert fehler is None
    assert read_vix_file(tmp_path) == {date(2020, 1, 2): 12.47, gestern: 16.5}


def test_ohne_datenberechtigung_entsteht_keine_datei(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufrufe, fehler = starte(tmp_path, monkeypatch, [])

    assert aufrufe[-1] == "disconnect"
    assert fehler is not None and "keine VIX-Kurse" in fehler
    assert read_vix_file(tmp_path) is None


def test_das_skript_ist_reines_ascii() -> None:
    """Es wird in eine PowerShell eingefuegt; dort gingen Umlaute verloren."""
    assert SKRIPT.read_text(encoding="utf-8").isascii()
