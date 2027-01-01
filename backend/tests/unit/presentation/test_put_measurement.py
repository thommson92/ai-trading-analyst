"""Tests des Messberichts (ADR 0080)."""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

import pytest

from ai_trading_analyst.application.measure_puts import (
    DECIDING_PARAMETERS,
    PriceJump,
    PutMeasurement,
    evaluate,
)
from ai_trading_analyst.presentation.put_measurement import (
    render_measurement,
    write_observations,
)
from tests.unit.application.test_measure_puts_plan import NEU, beobachtung, jahrgang


@pytest.fixture
def messung() -> PutMeasurement:
    beobachtungen = [
        b for jahr in (2022, 2023, 2024, 2025) for b in jahrgang(jahr, a_besser=True)
    ]
    return PutMeasurement(
        observations=tuple(beobachtungen),
        evaluation=evaluate(beobachtungen),
        options_params=DECIDING_PARAMETERS,
        stocks=1,
        excluded=("APH",),
        failed={"XYZ": "lueckenhaft"},
        without_trade=7,
        market_available=False,
        vix_available=True,
        jumps=(PriceJump("AAA", NEU, 100.0, 50.0),),
    )


def test_der_kopf_nennt_annahmen_versionen_und_ausfaelle(messung: PutMeasurement) -> None:
    kopf = render_measurement(messung).split("#####")[0]

    for angabe in (
        "g1-pruefvorlage-", "optionsbacktest-v", "aufschlag 1.15", "MODELLIERT",
        "05.03.2022 bis 13.04.2025", "Ausgeschlossen: APH", "XYZ -- lueckenhaft",
        "S&P 500 (SPY): FEHLT", "VIX: vorhanden, bei 320 Einstiegen unbekannt",
        "05.03.2024  100.00 -> 50.00",
    ):
        assert angabe in kopf


def test_ein_urteil_faellt_nur_unter_den_annahmen_des_messplans(
    messung: PutMeasurement,
) -> None:
    anders = replace(
        messung, options_params=replace(DECIDING_PARAMETERS, volatility_uplift=1.3)
    )

    assert "==> BESTANDEN" in render_measurement(messung)
    assert "BESTANDEN" not in render_measurement(anders)
    assert "entscheidet nicht: Grenze erreicht" in render_measurement(anders)


def test_der_ablesezeitraum_traegt_kein_urteil(messung: PutMeasurement) -> None:
    beobachtungen = jahrgang(2026, a_besser=True)
    nur_bekannt = replace(
        messung, observations=tuple(beobachtungen), evaluation=evaluate(beobachtungen)
    )

    assert "==>" not in render_measurement(nur_bekannt)


def test_unbekanntes_bleibt_in_der_datei_leer(messung: PutMeasurement, tmp_path: Path) -> None:
    ziel = tmp_path / "trades.csv"
    write_observations(
        ziel, replace(messung, observations=(beobachtung(None, blick=None), beobachtung(2)))
    )

    with ziel.open(encoding="utf-8", newline="") as datei:
        ohne, mit = csv.DictReader(datei)
    for spalte in ("punkte", "blick", "markt_trend_40", "vix", "vix_rang"):
        assert ohne[spalte] == ""
    assert mit["punkte"] == "2" and mit["blick"] == "0.0"
    assert mit["aufschlag"] == "1.15" and mit["ueber_strike"] == "1"
