"""Exportierte Bars als Marktdatenquelle (ADR 0080).

Liest, was ``cli export-bars`` schreibt. Damit laesst sich auf einem Rechner
ohne Datenbank und ohne TWS rechnen -- mit denselben Regeln fuer Luecken und
verkuerzte Handelstage, denn der Marktdatenanbieter dahinter ist derselbe.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

from ai_trading_analyst.domain.analysis import ContractSpec, MarketDataProviderError
from ai_trading_analyst.domain.screening import IntradayBar

BAR_FILE_HEADER = "start,open,high,low,close,volume"
BAR_FILE_SUFFIX = ".bars.csv"
VIX_FILE_NAME = "VIX.daily.csv"
_VIX_FILE_HEADER = "date,close"


class BarFileError(ValueError):
    """Die Datei hat nicht das erwartete Format."""


def read_bar_file(path: Path) -> tuple[IntradayBar, ...]:
    zeilen = path.read_text(encoding="utf-8").splitlines()
    if not zeilen or zeilen[0] != BAR_FILE_HEADER:
        raise BarFileError(f"{path.name} hat keine erkennbare Kopfzeile")
    return tuple(
        _bar(path, nummer, zeile) for nummer, zeile in enumerate(zeilen[1:], start=2) if zeile
    )


def _bar(path: Path, nummer: int, zeile: str) -> IntradayBar:
    try:
        start, offen, hoch, tief, schluss, volumen = zeile.split(",")
        zeitpunkt = datetime.fromisoformat(start)
        kurse = [float(wert) for wert in (offen, hoch, tief, schluss, volumen)]
    except ValueError as error:
        raise BarFileError(f"{path.name}, Zeile {nummer}: {error}") from error
    if zeitpunkt.tzinfo is None:
        raise BarFileError(f"{path.name}, Zeile {nummer}: naiver Zeitstempel {start!r}")
    return IntradayBar(zeitpunkt, *kurse)


def read_vix_file(directory: Path) -> dict[date, float] | None:
    """Die Tagesschluesse aus ``scripts/vix_export.py``, ``None`` ohne Datei."""
    path = directory / VIX_FILE_NAME
    if not path.exists():
        return None
    zeilen = path.read_text(encoding="utf-8").splitlines()
    if not zeilen or zeilen[0] != _VIX_FILE_HEADER:
        raise BarFileError(f"{path.name} hat keine erkennbare Kopfzeile")
    schluesse: dict[date, float] = {}
    for nummer, zeile in enumerate(zeilen[1:], start=2):
        try:
            tag, schluss = zeile.split(",")
            schluesse[date.fromisoformat(tag)] = float(schluss)
        except ValueError as error:
            raise BarFileError(f"{path.name}, Zeile {nummer}: {error}") from error
    if not schluesse:
        raise BarFileError(f"{path.name} enthaelt keinen einzigen Tag")
    return schluesse


class BarFileSource:
    """Eine ``HistoricalBarSource`` ueber ein Verzeichnis exportierter Dateien."""

    def __init__(self, directory: Path) -> None:
        self._dateien = {
            path.name.removesuffix(BAR_FILE_SUFFIX).upper(): path
            for path in sorted(directory.glob(f"*{BAR_FILE_SUFFIX}"))
        }

    def contracts(self) -> tuple[ContractSpec, ...]:
        """Jede Datei ist eine Aktie -- die Dateien **sind** die Liste."""
        return tuple(ContractSpec(symbol=symbol) for symbol in self._dateien)

    def fetch_intraday_bars(
        self, contract: ContractSpec, days: int | None = None
    ) -> Sequence[IntradayBar]:
        """``days`` bleibt ohne Wirkung, wie beim Bestand in der Datenbank."""
        try:
            return read_bar_file(self._dateien[contract.symbol])
        except (BarFileError, OSError) as error:
            raise MarketDataProviderError(str(error)) from error

    def close(self) -> None:
        """Es gibt keine Verbindung, die freizugeben waere."""
