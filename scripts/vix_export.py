"""Holt die VIX-Tagesschluesse der letzten sieben Jahre von IBKR (ADR 0080).

Stellt eine einzige Anfrage und schreibt ``VIX.daily.csv`` in den angegebenen
Ordner. Liest nur: keine Datenbank, keine Orders, kein Bestand.

Bewusst ohne weitere Dateien des Repositorys: Der Server laeuft auf ``main``,
und das Skript soll dort laufen, ohne einen Zweig auszuchecken. Gebraucht wird
aus der Installation nur die Adresse der TWS.

    .venv\\Scripts\\python.exe vix_export.py <Exportordner>
"""

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ib_async import IB, Index

from ai_trading_analyst.config import load_config

ziel = Path(sys.argv[1]) / "VIX.daily.csv"
ibkr = load_config().config.market_data.ibkr

ib = IB()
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
    sys.exit("IBKR liefert keine VIX-Kurse. Den Grund nennt die Fehlermeldung darueber.")

ziel.write_text("\n".join(["date,close", *zeilen]) + "\n", encoding="utf-8")
print(f"{len(zeilen)} Tage, {zeilen[0]} bis {zeilen[-1]} -> {ziel}")
