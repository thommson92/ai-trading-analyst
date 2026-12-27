"""Tests der Kandidatendurchsicht.

Geprueft wird die Nutzlast: welche Kerze als Entscheidungskerze gilt, was
die Seite ueber die heutige Regel behauptet und dass kein Kandidat still
verschwindet. Die Blindbewertung haengt daran, dass ``i`` genau die Kerze
ist, an der der Lauf entschieden hat -- eine Kerze spaeter verriete schon
den Verlauf danach.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from ai_trading_analyst.domain.analysis import RecordedCandidate
from ai_trading_analyst.domain.screening import (
    CandidateRuleParameters,
    Candle,
    CandleSeries,
    IndicatorValues,
    SignalType,
)
from ai_trading_analyst.presentation.candidate_review import (
    build_review_payload,
    find_decision_index,
    render_review_html,
)

_EPOCH = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
_TIMEFRAME = timedelta(minutes=195)
_BASELINE_EMA = 99.0
_JETZT = datetime(2026, 12, 27, tzinfo=UTC)

PARAMS = CandidateRuleParameters(
    required_crossing_signals=2, signal_lookback_previous_candles=5, warmup_candles=10
)
LAENGE = 40


def _serie(
    overrides: dict[int, IndicatorValues] | None = None, close: float = 100.0
) -> CandleSeries:
    overrides = overrides or {}
    candles = tuple(
        Candle(
            timestamp=_EPOCH + i * _TIMEFRAME,
            daily_candle_index=1 if i % 2 == 0 else 2,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=1_000.0,
        )
        for i in range(LAENGE)
    )
    baseline = IndicatorValues(rsi=50.0, rsi_ma=50.0, ema5=_BASELINE_EMA, ema20=_BASELINE_EMA)
    return CandleSeries(
        candles=candles, indicators=tuple(overrides.get(i, baseline) for i in range(LAENGE))
    )


def _feuert() -> IndicatorValues:
    """RSI-Kreuz und EMA-Kreuz an derselben Kerze."""
    return IndicatorValues(rsi=60.0, rsi_ma=50.0, ema5=110.0, ema20=_BASELINE_EMA)


def _kandidat(
    index: int | None,
    *,
    symbol: str = "TEST",
    evaluated_at: datetime | None = None,
    close: float | None = 100.0,
    run_id: uuid.UUID | None = None,
    regel: str = "aktuell",
) -> RecordedCandidate:
    kerze = None if index is None else _EPOCH + index * _TIMEFRAME
    return RecordedCandidate(
        screening_result_id=uuid.uuid4(),
        analysis_run_id=run_id or uuid.uuid4(),
        run_started_at=_EPOCH,
        symbol=symbol,
        evaluated_at=evaluated_at or (_EPOCH + (index or 0) * _TIMEFRAME + timedelta(hours=4)),
        signal_rule_version=regel,
        fired_signals=frozenset({SignalType.RSI_CROSS, SignalType.EMA5_EMA20_CROSS}),
        decision_candle_at=kerze,
        close_at_decision=close,
    )


def _nutzlast(
    kandidaten: list[RecordedCandidate],
    reihen: dict[str, CandleSeries] | None = None,
    fehlend: dict[str, str] | None = None,
    vorlauf: int = 5,
) -> dict:  # type: ignore[type-arg]
    return build_review_payload(
        kandidaten,
        {"TEST": _serie({20: _feuert()})} if reihen is None else reihen,
        fehlend or {},
        PARAMS,
        candle_minutes=195,
        lead_candles=vorlauf,
        generated_at=_JETZT,
    )


class TestEntscheidungskerze:
    def test_gespeicherter_zeitstempel_trifft_genau_seine_kerze(self) -> None:
        assert find_decision_index(_serie(), _kandidat(20), 195) == 20

    def test_unbekannter_zeitstempel_ergibt_keine_kerze(self) -> None:
        """Kein Ausweichen auf eine Nachbarkerze -- die waere eine andere
        Entscheidung."""
        kandidat = _kandidat(20)
        verschoben = RecordedCandidate(
            **{
                **{f: getattr(kandidat, f) for f in RecordedCandidate.__dataclass_fields__},
                "decision_candle_at": _EPOCH + 20 * _TIMEFRAME + timedelta(minutes=1),
            }
        )
        assert find_decision_index(_serie(), verschoben, 195) is None

    def test_ohne_zeitstempel_gilt_die_letzte_bei_pruefung_geschlossene_kerze(self) -> None:
        """Kerze 20 schliesst 195 Minuten nach ihrem Beginn. Eine Pruefung
        eine Minute vor diesem Schluss entschied noch auf Kerze 19."""
        schluss_20 = _EPOCH + 21 * _TIMEFRAME
        assert (
            find_decision_index(_serie(), _kandidat(None, evaluated_at=schluss_20), 195) == 20
        )
        knapp_davor = schluss_20 - timedelta(minutes=1)
        assert (
            find_decision_index(_serie(), _kandidat(None, evaluated_at=knapp_davor), 195) == 19
        )


class TestNutzlast:
    def test_der_kandidat_zeigt_auf_seine_kerze_im_ausschnitt(self) -> None:
        payload = _nutzlast([_kandidat(20)], vorlauf=5)
        (eintrag,) = payload["kandidaten"]
        serie = payload["serien"]["TEST"]

        # Der Ausschnitt beginnt fuenf Kerzen vor der Entscheidung ...
        assert eintrag["i"] == 5
        assert serie["t"][5] == int((_EPOCH + 20 * _TIMEFRAME).timestamp())
        # ... und reicht bis heute, damit sich der Verlauf aufdecken laesst.
        assert len(serie["c"]) == LAENGE - 15
        assert eintrag["schluss"] == 100.0
        assert eintrag["signale"] == ["EMA5_EMA20_CROSS", "RSI_CROSS"]

    def test_die_heutige_regel_wird_an_derselben_kerze_befragt(self) -> None:
        payload = _nutzlast([_kandidat(20), _kandidat(30, symbol="TEST")])
        heute = {e["i"] + 15: e["heute"] for e in payload["kandidaten"]}

        assert heute[20]["kandidat"] is True
        assert heute[30]["kandidat"] is False
        # Die Feuerungen tragen Ausschnitts-Indizes, sonst saessen die
        # Marker im Chart an der falschen Kerze.
        (bei_20,) = [e for e in payload["kandidaten"] if e["i"] == 5]
        assert {f["i"] for f in bei_20["feuerungen"]} == {5}

    def test_der_ausschnitt_eines_symbols_reicht_fuer_seinen_fruehesten_kandidaten(self) -> None:
        payload = _nutzlast([_kandidat(20), _kandidat(30)], vorlauf=5)
        assert sorted(e["i"] for e in payload["kandidaten"]) == [5, 15]

    def test_ohne_kerzenreihe_bleibt_der_kandidat_mit_grund_sichtbar(self) -> None:
        payload = _nutzlast(
            [_kandidat(20, symbol="WEG")], fehlend={"WEG": "nicht mehr in der Watchlist"}
        )
        assert payload["kandidaten"] == []
        (ohne,) = payload["ohne_kerze"]
        assert ohne["symbol"] == "WEG"
        assert ohne["grund"] == "nicht mehr in der Watchlist"

    def test_ohne_entscheidungskerze_bleibt_der_kandidat_mit_grund_sichtbar(self) -> None:
        payload = _nutzlast([_kandidat(LAENGE + 5)])
        assert payload["kandidaten"] == []
        assert payload["ohne_kerze"][0]["grund"] == "Entscheidungskerze nicht in der Reihe"

    def test_ein_wiederholungslauf_derselben_kerze_erscheint_einmal(self) -> None:
        erster, zweiter = uuid.uuid4(), uuid.uuid4()
        frueh = _kandidat(20, run_id=erster)
        spaet = _kandidat(
            20, run_id=zweiter, evaluated_at=frueh.evaluated_at + timedelta(minutes=30)
        )
        payload = _nutzlast([spaet, frueh])

        (eintrag,) = payload["kandidaten"]
        assert eintrag["lauf"] == str(zweiter)
        assert eintrag["screening_result_id"] == str(spaet.screening_result_id)
        assert eintrag["wiederholt"] == [str(erster)]

    def test_die_kennung_ueberlebt_einen_wiederholungslauf(self) -> None:
        """An ihr haengen die Urteile im Browser. Wechselte sie, gaelte ein
        bewerteter Kandidat nach dem Neuerzeugen als offen."""
        frueh = _kandidat(20)
        spaet = _kandidat(20, evaluated_at=frueh.evaluated_at + timedelta(minutes=30))

        (vorher,) = _nutzlast([frueh])["kandidaten"]
        (nachher,) = _nutzlast([frueh, spaet])["kandidaten"]

        assert vorher["id"] == nachher["id"]

    def test_eine_angepasste_kursreihe_wird_ausgewiesen(self) -> None:
        """Der Lauf sah 50, die Reihe zeigt heute 100 -- etwa nach einem
        Split. Rundungsunterschiede bleiben stumm."""
        angepasst = _nutzlast([_kandidat(20, close=50.0)])["kandidaten"][0]
        gerundet = _nutzlast([_kandidat(20, close=100.2)])["kandidaten"][0]
        ohne = _nutzlast([_kandidat(20, close=None)])["kandidaten"][0]

        assert angepasst["abweichung"] == 100.0
        assert gerundet["abweichung"] is None
        assert ohne["abweichung"] is None

    def test_kandidaten_sind_chronologisch(self) -> None:
        payload = _nutzlast([_kandidat(30), _kandidat(20)])
        assert [e["i"] for e in payload["kandidaten"]] == [5, 15]


class TestSeite:
    def test_die_daten_stehen_in_der_seite_und_koennen_das_skript_nicht_beenden(self) -> None:
        payload = _nutzlast([_kandidat(20)])
        payload["kandidaten"][0]["regel"] = "</script><!--<script>alert(1)"

        html = render_review_html(payload)

        assert "__DATEN__" not in html
        assert "__LOGIK__" not in html
        assert "const Durchsicht" in html
        datenblock = html.split('type="application/json">')[1].split("</script>")[0]
        assert "<" not in datenblock
        assert json.loads(datenblock) == payload
