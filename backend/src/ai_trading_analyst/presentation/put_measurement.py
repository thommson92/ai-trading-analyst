"""Der Bericht zur Messung der Wende-Punkte (ADR 0080) als Text und CSV."""

from __future__ import annotations

import csv
from pathlib import Path

from ai_trading_analyst.application.measure_puts import (
    FRESH_UNTIL,
    NamedComparison,
    NamedMetrics,
    PeriodReport,
    PutMeasurement,
    PutObservation,
)
from ai_trading_analyst.domain.backtesting.group_comparison import (
    MINIMUM_TRADES_PER_YEAR,
    REQUIRED_LEAD,
    REQUIRED_YEARS,
    GroupMetrics,
    Verdict,
    ends_above_strike,
)
from ai_trading_analyst.domain.backtesting.market_context import TREND_LENGTHS
from ai_trading_analyst.domain.backtesting.options_trade import OPTIONS_BACKTEST_VERSION
from ai_trading_analyst.domain.screening import SIGNAL_RULE_VERSION

_FRAGEN = {
    "H1": "Halten Aktien nach starkem Rueckgang den Strike oefter?",
    "H2": "Schlagen 3-5 Punkte die Kandidaten mit 0-2 Punkten?",
    "H3": "Bringen die Kaufsignale zusaetzlich etwas?",
}


def render_measurement(messung: PutMeasurement) -> str:
    auswertung = messung.evaluation
    return "\n".join(
        (
            *_grundlage(messung),
            "",
            f"##### NEUE DATEN: Verfall vor dem {FRESH_UNTIL:%d.%m.%Y} -- nur das entscheidet",
            *_hauptfragen(auswertung.fresh, messung),
            *_zeitraum(auswertung.fresh),
            "",
            f"##### ABLESEZEITRAUM: Verfall ab dem {FRESH_UNTIL:%d.%m.%Y} -- entscheidet nichts",
            *_hauptfragen(auswertung.known, None),
            *_zeitraum(auswertung.known),
        )
    )


def _grundlage(messung: PutMeasurement) -> list[str]:
    annahmen = messung.options_params
    einstiege = [b.trade.entry_date for b in messung.observations]
    ohne_vix = sum(b.vix is None for b in messung.observations)
    zeilen = [
        f"=== Wende-Punkte (ADR 0080): {messung.stocks} Aktien, "
        f"{len(messung.observations)} simulierte Put-Verkaeufe ===",
        "Praemie und Strike sind MODELLIERT, Quartalszahlen sind NICHT gefiltert.",
        f"Signalregel {SIGNAL_RULE_VERSION}, Put-Modell {OPTIONS_BACKTEST_VERSION}",
        f"Volatilitaetsaufschlag {annahmen.volatility_uplift:.2f}, "
        f"Zins {annahmen.risk_free_rate:.2%}, Abschlag {annahmen.execution_haircut:.2%}, "
        f"Laufzeit {annahmen.min_days_to_expiration}-{annahmen.max_days_to_expiration} Tage "
        f"(Ziel {annahmen.target_days_to_expiration}), Delta {annahmen.target_delta:.2f}",
        f"Einstiege vom {min(einstiege):%d.%m.%Y} bis {max(einstiege):%d.%m.%Y}",
        f"Entscheidungspunkte ohne simulierten Trade: {messung.without_trade}",
        f"Ausgeschlossen: {', '.join(messung.excluded) or 'keine'}",
        f"S&P 500 (SPY): {_vorhanden(messung.market_available)}",
        f"VIX: {_vorhanden(messung.vix_available)}"
        + (f", bei {ohne_vix} Einstiegen unbekannt" if messung.vix_available else ""),
    ]
    zeilen.extend(
        f"Nicht auswertbar: {symbol} -- {grund}" for symbol, grund in messung.failed.items()
    )
    if messung.jumps:
        zeilen.append("Grosse Kursspruenge, bitte pruefen (Kurssturz oder Split?):")
        zeilen.extend(
            f"  {s.symbol:6} {s.day:%d.%m.%Y}  {s.before:.2f} -> {s.after:.2f}"
            for s in messung.jumps
        )
    return zeilen


def _vorhanden(wert: bool) -> str:
    return "vorhanden" if wert else "FEHLT, Felder leer"


def _hauptfragen(bericht: PeriodReport, messung: PutMeasurement | None) -> list[str]:
    zeilen: list[str] = []
    for frage in bericht.main:
        zeilen.extend(("", f"--- {frage.label}: {_FRAGEN[frage.label]}"))
        if frage.comparison is None:
            zeilen.append("  Eine der beiden Gruppen ist leer.")
            continue
        vergleich = frage.comparison
        zeilen.append(_kennzahlen(frage.label_a, vergleich.a))
        zeilen.append(_kennzahlen(frage.label_b, vergleich.b))
        zeilen.append(f"  {_vorsprung(frage)}")
        if frage.fixed_term is not None:
            fest_a, fest_b = frage.fixed_term
            zeilen.append(
                f"  Gegenprobe feste Laufzeit (25 Handelstage): {fest_a:.1%} gegen {fest_b:.1%}"
            )
        zeilen.extend(
            f"  {jahr}: {_kurz(a)} gegen {_kurz(b)}" for jahr, (a, b) in vergleich.by_year.items()
        )
        if messung is not None:
            zeilen.extend(_urteil(messung.evaluation.verdicts[frage.label], messung.decides))
    return zeilen


def _urteil(urteil: Verdict | None, entscheidet: bool) -> list[str]:
    if urteil is None:
        return []
    jahre = ", ".join(str(jahr) for jahr in urteil.years_won) or "keine"
    return [
        f"  Vorsprung mindestens {REQUIRED_LEAD * 100:.0f} Punkte: {_ja(urteil.lead_reached)}",
        f"  Besser in mindestens {REQUIRED_YEARS} der 4 Jahre "
        f"(je {MINIMUM_TRADES_PER_YEAR}+ Trades): "
        f"{_ja(len(urteil.years_won) >= REQUIRED_YEARS)} ({jahre})",
        f"  Schlechtestes Jahr nicht schlechter: {_ja(urteil.worst_year_held)}",
        f"  ==> {_ergebnis(urteil.passed, entscheidet)}",
    ]


def _ergebnis(bestanden: bool, entscheidet: bool) -> str:
    if entscheidet:
        return "BESTANDEN" if bestanden else "NICHT BESTANDEN"
    return (
        "Gegenprobe mit anderen Annahmen, entscheidet nicht: "
        f"Grenze {'erreicht' if bestanden else 'verfehlt'}"
    )


def _zeitraum(bericht: PeriodReport) -> list[str]:
    return [
        "",
        "--- Uebersicht",
        *(_benannt(zeile) for zeile in bericht.by_points),
        "",
        "--- Auswahl (die Wochenauswahl kennt schon die ganze Woche)",
        *(_benannt(zeile) for zeile in bericht.selection),
        "",
        "--- Nebenfragen an den Kandidaten -- Vermutungen, kein Urteil",
        *(zeile for frage in bericht.side for zeile in _nebenfrage(frage)),
    ]


def _nebenfrage(frage: NamedComparison) -> list[str]:
    if frage.comparison is None:
        return [f"  {frage.label}: keine Grundlage"]
    return [
        f"  {frage.label}",
        _kennzahlen(f"  {frage.label_a}", frage.comparison.a),
        _kennzahlen(f"  {frage.label_b}", frage.comparison.b),
        f"    {_vorsprung(frage)}",
        "    je Jahr: "
        + ", ".join(
            f"{jahr} {a.above_strike:.0%}/{b.above_strike:.0%}"
            for jahr, (a, b) in frage.comparison.by_year.items()
            if a is not None and b is not None
        ),
    ]


def _benannt(zeile: NamedMetrics) -> str:
    if zeile.metrics is None:
        return f"  {zeile.label:32} keine Trades"
    return _kennzahlen(zeile.label, zeile.metrics)


def _kennzahlen(name: str, werte: GroupMetrics) -> str:
    return (
        f"  {name:32} n={werte.trades:>7}  ueber Strike {werte.above_strike:6.1%}  "
        f"mit Gewinn {werte.win_rate:6.1%}  Ertrag {werte.mean_return:+.2%}"
    )


def _kurz(werte: GroupMetrics | None) -> str:
    if werte is None:
        return "keine Trades"
    return f"{werte.above_strike:.1%} (n={werte.trades}, Ertrag {werte.mean_return:+.2%})"


def _vorsprung(frage: NamedComparison) -> str:
    vergleich = frage.comparison
    if vergleich is None:
        return "Vorsprung: --"
    unten, oben = vergleich.band
    tag = vergleich.same_day_lead
    return (
        f"Vorsprung {vergleich.lead * 100:+.1f} Punkte, "
        f"Schwankungsbreite {unten * 100:+.1f} bis {oben * 100:+.1f}, "
        f"am selben Tag {'--' if tag is None else f'{tag * 100:+.1f}'}"
    )


def _ja(wert: bool) -> str:
    return "ja" if wert else "nein"


_SPALTEN = (
    "signalregel", "putmodell", "aufschlag",
    "symbol", "einstieg", "verfall", "kurs", "strike", "volatilitaet", "praemie",
    "ueber_strike", "ueber_strike_25_tage", "ergebnis_gehalten", "ergebnis_gemanagt", "kapital",
    "regel", "erster_trigger", "punkte",
    "rsi_tief", "rueckgang_atr", "rsi_vorsprung", "platz_atr", "effizienz", "blick",
    *(f"aktie_trend_{laenge}" for laenge in TREND_LENGTHS), "aktie_vola_rang",
    *(f"markt_trend_{laenge}" for laenge in TREND_LENGTHS), "markt_vola_rang",
    "vix", "vix_rang",
)


def write_observations(ziel: Path, messung: PutMeasurement) -> None:
    """Je Trade eine Zeile. Ein leeres Feld heisst unbekannt, nie null."""
    herkunft = [
        SIGNAL_RULE_VERSION,
        OPTIONS_BACKTEST_VERSION,
        messung.options_params.volatility_uplift,
    ]
    with ziel.open("w", encoding="utf-8", newline="") as datei:
        schreiber = csv.writer(datei)
        schreiber.writerow(_SPALTEN)
        schreiber.writerows([*herkunft, *_zeile(b)] for b in messung.observations)


def _zeile(b: PutObservation) -> list[object]:
    trade, punkte = b.trade, b.turning_points
    merkmale: list[object] = (
        [None] * 6
        if punkte is None
        else [
            punkte.points,
            round(punkte.lowest_rsi, 3),
            round(punkte.decline_atr, 3),
            round(punkte.rsi_lead, 3),
            round(punkte.room_atr, 3),
            round(punkte.efficiency, 4),
        ]
    )
    return [
        b.symbol, trade.entry_date, trade.expiration, trade.underlying_at_entry, trade.strike,
        round(trade.volatility, 4), round(trade.premium, 4), int(ends_above_strike(trade)),
        _wahrheit(b.above_strike_after_fixed_term),
        round(trade.held_profit, 2), round(trade.managed_profit, 2), trade.capital_at_risk,
        int(b.qualifies), int(b.first_of_episode), *merkmale,
        None if b.look is None else round(b.look, 4),
        *(_wahrheit(wert) for wert in b.stock.above_average), _rang(b.stock.volatility_percentile),
        *(_wahrheit(wert) for wert in b.market.above_average),
        _rang(b.market.volatility_percentile),
        *((None, None) if b.vix is None else (b.vix.level, _rang(b.vix.percentile))),
    ]


def _wahrheit(wert: bool | None) -> int | None:
    return None if wert is None else int(wert)


def _rang(wert: float | None) -> float | None:
    return None if wert is None else round(wert, 4)
