"""Die Kandidatendurchsicht: jeder gemeldete Kandidat, zuerst blind bewertet.

Sie beantwortet eine Frage, die kein Backtest beantwortet -- *haette ein
Mensch mit Erfahrung hier einen Trade aufgesetzt?* Dafuer zeigt die Seite je
Kandidat den Chart **nur bis zur Entscheidungskerze des Laufs**. Erst wenn alle
Kandidaten einer Aktie beurteilt sind -- der Verlauf des einen verriete sonst
den naechsten --, laesst sich der Verlauf danach aufdecken und getrennt
als zweites Urteil festhalten: *haette der Trade funktioniert?* Beide Urteile
bleiben getrennt, damit das zweite das erste nicht nachtraeglich faerbt.

Gezeigt wird, was die Laeufe **tatsaechlich gemeldet** haben -- die
gespeicherten Kandidaten mit ihrer damaligen Regelversion. Was die heutige
Regel an derselben Kerze sagt, steht als Zusatzangabe daneben; gerechnet wird
dafuer ausschliesslich mit den Domain-Funktionen.

Die Urteile entstehen im Browser und bleiben dort (``localStorage``); die Seite
exportiert sie als JSON. Sie schickt nichts irgendwohin und laedt nichts aus
dem Netz -- der Server, auf dem sie entsteht, hat keines.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from importlib import resources
from typing import Any

from ai_trading_analyst.domain.analysis import RecordedCandidate
from ai_trading_analyst.domain.screening import (
    SIGNAL_RULE_VERSION,
    CandidateRuleParameters,
    CandleSeries,
    ScreeningStatus,
    evaluate_candidate,
)
from ai_trading_analyst.presentation.validation_chart import GRUND_KURZ, KRITERIUM_KURZ

ABWEICHUNG_SCHWELLE_PROZENT = 0.5
"""Ab hier gilt der Schluss der heutigen Reihe als abweichend vom Schluss,
den der Lauf gesehen hat -- etwa nach einer Split-Bereinigung. Darunter ist es
Rundung."""


def find_decision_index(
    series: CandleSeries, candidate: RecordedCandidate, candle_minutes: int
) -> int | None:
    """Die Kerze, an der der Lauf entschieden hat -- in der heutigen Reihe.

    Der gespeicherte ``decision_candle_index`` taugt dafuer nicht: Er zaehlt in
    der Reihe *des Laufs*, und die ist durch Backfill und Vertiefung seither
    vorne gewachsen. Massgeblich ist deshalb der Zeitstempel. Hat der Lauf ihn
    festgehalten (Chartauswertung), muss er exakt vorkommen. Sonst ist es die
    letzte Kerze, die bei Abschluss der Pruefung bereits geschlossen war.
    """
    if candidate.decision_candle_at is not None:
        for i in range(len(series) - 1, -1, -1):
            zeit = series.candle(i).timestamp
            if zeit == candidate.decision_candle_at:
                return i
            if zeit < candidate.decision_candle_at:
                return None
        return None

    dauer = timedelta(minutes=candle_minutes)
    for i in range(len(series) - 1, -1, -1):
        if series.candle(i).timestamp + dauer <= candidate.evaluated_at:
            return i
    return None


def _runde(wert: float | None, stellen: int) -> float | None:
    return None if wert is None else round(wert, stellen)


def _serie(series: CandleSeries, von: int) -> dict[str, list[Any]]:
    spalten: dict[str, list[Any]] = {
        k: [] for k in ("t", "d", "o", "h", "l", "c", "e5", "e20", "rsi", "rma")
    }
    for i in range(von, len(series)):
        kerze, werte = series.candle(i), series.indicator(i)
        spalten["t"].append(int(kerze.timestamp.timestamp()))
        spalten["d"].append(kerze.daily_candle_index)
        spalten["o"].append(round(kerze.open, 2))
        spalten["h"].append(round(kerze.high, 2))
        spalten["l"].append(round(kerze.low, 2))
        spalten["c"].append(round(kerze.close, 2))
        spalten["e5"].append(_runde(werte.ema5, 3))
        spalten["e20"].append(_runde(werte.ema20, 3))
        spalten["rsi"].append(_runde(werte.rsi, 2))
        spalten["rma"].append(_runde(werte.rsi_ma, 2))
    return spalten


def build_review_payload(
    candidates: Sequence[RecordedCandidate],
    series_by_symbol: Mapping[str, CandleSeries],
    missing_series: Mapping[str, str],
    params: CandidateRuleParameters,
    *,
    candle_minutes: int,
    lead_candles: int,
    generated_at: datetime,
) -> dict[str, Any]:
    """Alles, was die Seite braucht -- als reine Daten.

    ``missing_series`` nennt je Symbol, warum es keine Kerzenreihe gibt; seine
    Kandidaten landen mit diesem Grund in ``ohne_kerze`` statt still zu
    fehlen. Derselbe Kandidat aus einem Wiederholungslauf (gleiches Symbol,
    gleiche Entscheidungskerze) erscheint einmal, mit dem juengsten Lauf.
    """
    ohne_kerze: list[dict[str, Any]] = []
    je_kerze: dict[tuple[str, int], list[RecordedCandidate]] = {}
    for kandidat in candidates:
        series = series_by_symbol.get(kandidat.symbol)
        if series is None:
            grund = missing_series.get(kandidat.symbol, "keine Kerzenreihe")
            ohne_kerze.append(_ohne(kandidat, grund))
            continue
        index = find_decision_index(series, kandidat, candle_minutes)
        if index is None:
            ohne_kerze.append(_ohne(kandidat, "Entscheidungskerze nicht in der Reihe"))
            continue
        je_kerze.setdefault((kandidat.symbol, index), []).append(kandidat)

    start_je_symbol: dict[str, int] = {}
    for symbol, index in je_kerze:
        start = max(0, index - lead_candles)
        start_je_symbol[symbol] = min(start, start_je_symbol.get(symbol, start))

    eintraege: list[dict[str, Any]] = []
    for (symbol, index), gruppe in je_kerze.items():
        gruppe.sort(key=lambda k: k.evaluated_at)
        juengster = gruppe[-1]
        series = series_by_symbol[symbol]
        heute = evaluate_candidate(series, index, params)
        schluss = series.candle(index).close
        kerze = int(series.candle(index).timestamp.timestamp())
        abweichung = None
        if juengster.close_at_decision:
            abweichung = (schluss / juengster.close_at_decision - 1) * 100
        start = start_je_symbol[symbol]
        eintraege.append(
            {
                # Nicht die Zeilen-ID: Sie wechselte mit jedem Wiederholungslauf,
                # und die im Browser gespeicherten Urteile fielen heraus.
                "id": f"{symbol}|{kerze}",
                "kerze": kerze,
                "screening_result_id": str(juengster.screening_result_id),
                "lauf": str(juengster.analysis_run_id),
                "lauf_start": juengster.run_started_at.isoformat(),
                "bewertet": juengster.evaluated_at.isoformat(),
                "symbol": symbol,
                "regel": juengster.signal_rule_version,
                "signale": sorted(typ.value for typ in juengster.fired_signals),
                "i": index - start,
                "schluss": round(schluss, 2),
                "schluss_lauf": _runde(juengster.close_at_decision, 2),
                "abweichung": (
                    round(abweichung, 2)
                    if abweichung is not None and abs(abweichung) >= ABWEICHUNG_SCHWELLE_PROZENT
                    else None
                ),
                "heute": {
                    "kandidat": heute.status is ScreeningStatus.CANDIDATE,
                    "status": heute.status.value,
                    "grund": heute.reason,
                    "signale": sorted(typ.value for typ in heute.fired_signal_types),
                },
                "feuerungen": [
                    {"typ": typ, "i": i}
                    for i, typ in sorted(
                        (f.candle_index - start, f.signal_type.value)
                        for f in heute.signal_firings
                        if f.candle_index >= start
                    )
                ],
                "wiederholt": [str(k.analysis_run_id) for k in gruppe[:-1]],
            }
        )
    eintraege.sort(key=lambda e: (e["bewertet"], e["symbol"]))

    return {
        "erzeugt": generated_at.isoformat(),
        "regelversion": SIGNAL_RULE_VERSION,
        "vorlauf": lead_candles,
        "kriterien": {typ.value: text for typ, text in KRITERIUM_KURZ.items()},
        "gruende": dict(GRUND_KURZ),
        "serien": {
            symbol: _serie(series_by_symbol[symbol], start)
            for symbol, start in sorted(start_je_symbol.items())
        },
        "kandidaten": eintraege,
        "ohne_kerze": ohne_kerze,
    }


def _ohne(kandidat: RecordedCandidate, grund: str) -> dict[str, Any]:
    return {
        "id": str(kandidat.screening_result_id),
        "symbol": kandidat.symbol,
        "bewertet": kandidat.evaluated_at.isoformat(),
        "grund": grund,
    }


def render_review_html(payload: dict[str, Any]) -> str:
    """Die fertige Seite -- eine Datei, ohne Abruf aus dem Netz."""
    daten = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    # Kein "<" im Datenblock: Weder "</script" noch "<!--" darf ihn beenden.
    daten = daten.replace("<", "\\u003c")
    return (
        _vorlage("candidate_review.html")
        .replace("__LOGIK__", _vorlage("candidate_review.js"))
        .replace("__DATEN__", daten)
    )


def _vorlage(name: str) -> str:
    paket = resources.files("ai_trading_analyst.presentation")
    return paket.joinpath(name).read_text(encoding="utf-8")
