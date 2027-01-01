"""Die Kurzfassung eines Berichts kommt vollstaendig in der API an (ADR 0081).

Das Dashboard trennt gemeldete und nur gespeicherte Kandidaten allein nach
diesen Feldern. Fehlten sie in der Antwort, verschwaende der eigene Abschnitt,
ohne dass irgendwo etwas auffiele.
"""

from __future__ import annotations

import uuid

import pytest

from ai_trading_analyst.domain.report import StoredReport
from ai_trading_analyst.domain.technical import TurningPointsRating
from ai_trading_analyst.presentation.api.schemas import ReportSummaryResponse
from tests.unit.domain.report.conftest import JETZT, make_technical
from tests.unit.domain.report.test_document import dokument


@pytest.mark.parametrize(
    ("punkte", "darunter"), [(0, True), (2, True), (3, False), (None, False)]
)
def test_punktzahl_schwelle_und_meldung_stehen_in_der_antwort(
    punkte: int | None, darunter: bool
) -> None:
    bericht = StoredReport(
        id=uuid.uuid4(),
        symbol="AAPL",
        created_at=JETZT,
        report_schema_version="report-v2",
        app_version="0.1.0",
        recommendation=None,
        swing_score=None,
        investment_score=None,
        document=dokument(
            technical=make_technical(),
            turning_points=TurningPointsRating("wende-punkte-1.0", punkte, None, 3),
        ),
        analysis_run_id=uuid.uuid4(),
    )

    antwort = ReportSummaryResponse.from_domain(bericht)

    assert antwort.turning_points == punkte
    assert antwort.notification_threshold == 3
    assert antwort.below_threshold is darunter
