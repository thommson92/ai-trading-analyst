"""Holt die VIX-Tagesschluesse der letzten sieben Jahre von IBKR (ADR 0080).

Stellt eine einzige Anfrage und schreibt ``VIX.daily.csv`` in den angegebenen
Ordner. Liest nur: keine Datenbank, keine Orders, kein Bestand.

Bewusst ohne weitere Dateien des Repositorys: Der Server laeuft auf ``main``,
und das Skript soll dort laufen, ohne einen Zweig auszuchecken. Gebraucht wird
aus der Installation nur die Adresse der TWS.

    .venv\\Scripts\\python.exe vix_export.py <Exportordner>
"""

import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ai_trading_analyst.config.loader import load_config


def main(ordner: Path) -> str | None:
    """Liefert den Grund, falls keine Datei entstand."""
    # ``ib_async`` verlangt schon beim Import einen Event-Loop.
    asyncio.set_event_loop(asyncio.new_event_loop())
    from ib_async import IB, Index

    # Kontodaten stehen dort in gewoehnlichen Meldungen; Warnungen bleiben.
    logging.getLogger("ib_async").setLevel(logging.WARNING)

    ibkr = load_config().config.market_data.ibkr
    ib: Any = IB()  # type: ignore[no-untyped-call]
    # Eigene Client-ID: Ein laufender Abruf der Anwendung bleibt unberuehrt.
    ib.connect(ibkr.host, ibkr.port, clientId=ibkr.client_id + 1, timeout=30, readonly=True)
    try:
        bars = ib.reqHistoricalData(
            Index("VIX", "CBOE", "USD"),
            endDateTime="",
            durationStr="7 Y",
            barSizeSetting="1 day",
            whatToShow="TRADES",
            useRTH=True,
        )
    finally:
        ib.disconnect()

    # Der heutige Tag ist vor Handelsschluss noch kein Schlusskurs.
    heute = datetime.now(ZoneInfo("America/New_York")).date()
    zeilen = [f"{bar.date:%Y-%m-%d},{bar.close:.2f}" for bar in bars if bar.date < heute]
    if not zeilen:
        return "IBKR liefert keine VIX-Kurse. Den Grund nennt die Meldung darueber."

    ziel = ordner / "VIX.daily.csv"
    ziel.write_text("\n".join(["date,close", *zeilen]) + "\n", encoding="utf-8")
    print(f"{len(zeilen)} Tage, {zeilen[0]} bis {zeilen[-1]} -> {ziel}")
    return None


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
