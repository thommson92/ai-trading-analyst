"""SQLAlchemy-Implementierungen der Domain-Ports (``domain.analysis.ports``)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy import Select, func, nullslast, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from ai_trading_analyst.domain.analysis import (
    AnalysisRun,
    CandidateAnalysisAnchor,
    RecordedCandidate,
    RunStatus,
    Stock,
    StockProcessingError,
    StockScreeningOutcome,
)
from ai_trading_analyst.domain.analysts import (
    AnalystRecommendations,
    AnalystRecommendationStatus,
    RecommendationPeriod,
)
from ai_trading_analyst.domain.backtesting import (
    BacktestConfidence,
    BacktestEpisode,
    BacktestResult,
    EpisodeHorizonOutcome,
    HorizonMetrics,
    OptionsBacktestResult,
    OptionsBacktestScope,
    VariantMetrics,
)
from ai_trading_analyst.domain.backtesting.options_trade import OptionTrade
from ai_trading_analyst.domain.earnings import EarningsFilterResult, EarningsFilterStatus
from ai_trading_analyst.domain.fundamentals import (
    FigureName,
    FiscalYearMetrics,
    FundamentalSnapshot,
    FundamentalStatus,
    Metric,
    MetricBasis,
    MetricName,
    MetricUnit,
    SourceRef,
    TagConflict,
)
from ai_trading_analyst.domain.options import (
    LiquidityGrade,
    OptionQuote,
    OptionsAnalysis,
    OptionsStatus,
    PutSpread,
    PutStrategy,
    StoredQuote,
)
from ai_trading_analyst.domain.report import StockReport, StoredReport, as_document
from ai_trading_analyst.domain.research import (
    Citation,
    ResearchCoverage,
    ResearchEvidence,
    ResearchReport,
    ResearchStatus,
    SourceLicenseClass,
    SourceRank,
)
from ai_trading_analyst.domain.scoring import (
    ComponentName,
    Recommendation,
    RecommendationResult,
    ScoreComponent,
    ScoreConfidence,
    ScoreKind,
    ScoreResult,
    ScoreStatus,
)
from ai_trading_analyst.domain.screening import (
    IntradayBar,
    ScreeningResult,
    ScreeningStatus,
    SignalEvent,
    SignalType,
)
from ai_trading_analyst.domain.technical import (
    BreakoutQuality,
    FalseSignalRisk,
    MomentumState,
    PriceZone,
    RiskRewardRating,
    SwingEntryPlausibility,
    TechnicalAssessment,
    TechnicalAssessmentStatus,
    TechnicalSnapshot,
    TechnicalStatus,
    TrendDirection,
    TrendStrength,
    ZoneKind,
    ZoneStrength,
)

from .orm import (
    AnalysisRunOrm,
    BacktestEpisodeOrm,
    BacktestResultOrm,
    FundamentalMetricOrm,
    IntradayBarOrm,
    OptionQuoteOrm,
    OptionsBacktestResultOrm,
    OptionsBacktestTradeOrm,
    ProcessingErrorOrm,
    ResearchCitationOrm,
    ScreeningResultOrm,
    SignalEventOrm,
    StockOrm,
    StockReportOrm,
    TechnicalZoneOrm,
)


class SqlAlchemyStockRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, stock: Stock) -> None:
        """Idempotent nach Symbol -- nicht nach id: ein Marktdatenanbieter, der
        fuer ein bereits bekanntes Symbol eine neue id liefert, soll den
        bestehenden Datensatz unberuehrt lassen statt mit einer IntegrityError
        abzubrechen (die Aktie waere sonst faelschlich ein StockProcessingError
        statt regulaer gescreent zu werden)."""
        statement = (
            pg_insert(StockOrm)
            .values(id=stock.id, symbol=stock.symbol, exchange=stock.exchange)
            .on_conflict_do_nothing(index_elements=["symbol"])
        )
        self._session.execute(statement)

    def get_by_symbol(self, symbol: str) -> Stock | None:
        row = self._session.execute(
            select(StockOrm).where(StockOrm.symbol == symbol)
        ).scalar_one_or_none()
        return None if row is None else Stock(id=row.id, symbol=row.symbol, exchange=row.exchange)

    def list_all(self) -> Sequence[Stock]:
        rows = self._session.execute(select(StockOrm).order_by(StockOrm.symbol)).scalars().all()
        return tuple(Stock(id=row.id, symbol=row.symbol, exchange=row.exchange) for row in rows)


def _run_from_row(row: AnalysisRunOrm) -> AnalysisRun:
    return AnalysisRun(
        id=row.id,
        status=RunStatus(row.status),
        started_at=row.started_at,
        completed_at=row.completed_at,
        number_of_stocks=row.number_of_stocks,
        candidates_found=row.candidates_found,
        error_message=row.error_message,
    )


def _mit_status(abfrage: Select[Any], status: Sequence[RunStatus] | None) -> Select[Any]:
    """Schraenkt eine Laufabfrage auf die genannten Status ein.

    Eine leere Folge ist nicht dasselbe wie ``None``: Wer ausdruecklich
    keinen Status zulaesst, bekommt nichts -- und nicht alles.
    """
    if status is None:
        return abfrage
    return abfrage.where(AnalysisRunOrm.status.in_(tuple(status)))


class SqlAlchemyAnalysisRunRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, run: AnalysisRun) -> None:
        self._session.add(
            AnalysisRunOrm(
                id=run.id,
                status=run.status,
                started_at=run.started_at,
                completed_at=run.completed_at,
                number_of_stocks=run.number_of_stocks,
                candidates_found=run.candidates_found,
                error_message=run.error_message,
            )
        )

    def get(self, run_id: uuid.UUID) -> AnalysisRun | None:
        row = self._session.get(AnalysisRunOrm, run_id)
        return None if row is None else _run_from_row(row)

    def list_recent(
        self, *, limit: int, offset: int, status: Sequence[RunStatus] | None = None
    ) -> Sequence[AnalysisRun]:
        abfrage = select(AnalysisRunOrm).order_by(
            AnalysisRunOrm.started_at.desc(),
            # Zweites Merkmal, damit die Reihenfolge bei gleichem Zeitstempel
            # feststeht: Ohne sie koennte derselbe Lauf ueber eine
            # Seitengrenze hinweg zweimal oder gar nicht erscheinen.
            AnalysisRunOrm.id,
        )
        abfrage = _mit_status(abfrage, status)
        rows = self._session.execute(abfrage.limit(limit).offset(offset)).scalars().all()
        return tuple(_run_from_row(row) for row in rows)

    def count(self, *, status: Sequence[RunStatus] | None = None) -> int:
        abfrage = _mit_status(select(func.count()).select_from(AnalysisRunOrm), status)
        # ``int(...)``, weil ``_mit_status`` die Spaltentypen der Abfrage nicht
        # weiterreicht -- eine Zaehlung ist eine Zahl, und das soll auch der
        # Typ sagen.
        return int(self._session.execute(abfrage).scalar_one())

    def update(self, run: AnalysisRun) -> None:
        row = self._session.get(AnalysisRunOrm, run.id)
        if row is None:
            raise LookupError(
                f"AnalysisRun {run.id} wurde nicht gefunden und kann nicht aktualisiert werden."
            )
        row.status = run.status
        row.completed_at = run.completed_at
        row.number_of_stocks = run.number_of_stocks
        row.candidates_found = run.candidates_found
        row.error_message = run.error_message


def _require_paired_evaluated_at(
    row_id: uuid.UUID,
    evaluated_at: datetime | None,
    status_field: str,
    evaluated_at_field: str,
) -> datetime:
    """Optionale Teilergebnisse (Earnings-Filter, Research) werden immer als
    Paar aus Status- und Zeitstempel-Spalte geschrieben (siehe
    ``SqlAlchemyScreeningResultRepository.add``) -- eine Zeile mit Status,
    aber ohne Zeitstempel, ist ein inkonsistenter Datensatz. Gibt den
    Zeitstempel zurueck (statt nur zu pruefen), damit mypy ihn am Aufrufort
    als nicht-optional erkennt."""
    if evaluated_at is None:
        raise ValueError(
            f"Screening-Ergebnis {row_id}: {evaluated_at_field} fehlt trotz gesetztem "
            f"{status_field} -- beide Spalten werden immer gemeinsam geschrieben."
        )
    return evaluated_at


def _technical_from_row(row: ScreeningResultOrm) -> TechnicalSnapshot | None:
    """Liest die Chartauswertung zurueck, sofern eine gespeichert wurde.

    Die Zonen kommen ueber die nach ``position`` sortierte Beziehung -- die
    Sortierung nach Abstand zum Kurs ist Teil der Aussage und darf beim
    Wiedereinlesen nicht der Datenbank ueberlassen bleiben.
    """
    if row.technical_status is None:
        return None
    evaluated_at = _require_paired_evaluated_at(
        row.id, row.technical_evaluated_at, "technical_status", "technical_evaluated_at"
    )
    if row.technical_analysis_version is None:
        raise ValueError(
            f"Screening-Ergebnis {row.id}: technical_analysis_version fehlt trotz gesetztem "
            "technical_status -- ohne die Verfahrensversion ist nicht mehr feststellbar, "
            "nach welchem Verfahren gerechnet wurde."
        )
    return TechnicalSnapshot(
        status=TechnicalStatus(row.technical_status),
        evaluated_at=evaluated_at,
        analysis_version=row.technical_analysis_version,
        parameters=row.technical_parameters,
        reason=row.technical_reason,
        candle_timestamp=row.technical_candle_timestamp,
        close=row.technical_close,
        trend=None if row.technical_trend is None else TrendDirection(row.technical_trend),
        rsi=row.technical_rsi,
        ema5=row.technical_ema5,
        ema20=row.technical_ema20,
        distance_to_ema5_pct=row.technical_distance_to_ema5_pct,
        distance_to_ema20_pct=row.technical_distance_to_ema20_pct,
        atr=row.technical_atr,
        atr_pct=row.technical_atr_pct,
        recent_high=row.technical_recent_high,
        recent_high_at=row.technical_recent_high_at,
        recent_low=row.technical_recent_low,
        recent_low_at=row.technical_recent_low_at,
        zones=tuple(
            PriceZone(
                lower=zone.lower,
                upper=zone.upper,
                kind=ZoneKind(zone.kind),
                strength=ZoneStrength(zone.strength),
                touch_count=zone.touch_count,
                last_confirmed_at=zone.last_confirmed_at,
                distance_pct=zone.distance_pct,
                pivot_count=zone.pivot_count,
            )
            for zone in row.technical_zones
        ),
        downside_to_support_pct=row.technical_downside_to_support_pct,
        upside_to_resistance_pct=row.technical_upside_to_resistance_pct,
        chance_risk_ratio=row.technical_chance_risk_ratio,
    )


_TECHNICAL_FIELDS = (
    "status",
    "evaluated_at",
    "analysis_version",
    "parameters",
    "reason",
    "candle_timestamp",
    "close",
    "trend",
    "rsi",
    "ema5",
    "ema20",
    "distance_to_ema5_pct",
    "distance_to_ema20_pct",
    "atr",
    "atr_pct",
    "recent_high",
    "recent_high_at",
    "recent_low",
    "recent_low_at",
    "downside_to_support_pct",
    "upside_to_resistance_pct",
    "chance_risk_ratio",
)


_RESEARCH_EVIDENCE_FIELDS = (
    "distinct_sources",
    "successful_fetches",
    "rejected_tool_calls",
    "dropped_citations",
)
"""Feldname von ``ResearchEvidence`` = Spaltenname ohne Praefix (Muster
``_TECHNICAL_FIELDS``). Einmal geschrieben, damit die beiden Zweige des
Mappers nicht auseinanderlaufen koennen."""


def _research_evidence_columns(evidence: ResearchEvidence | None) -> dict[str, Any]:
    """Die Zahlen hinter der Abdeckung (ADR 0029) als Spaltensatz.

    Ohne Bericht bleiben alle vier leer statt auf null zu stehen: Null
    abgelehnte Werkzeugaufrufe waere eine Aussage ueber einen Lauf, den es
    nicht gab.
    """
    return {
        f"research_{name}": getattr(evidence, name) if evidence is not None else None
        for name in _RESEARCH_EVIDENCE_FIELDS
    }


def _research_evidence(row: ScreeningResultOrm) -> ResearchEvidence | None:
    """Gegenstueck zu ``_research_evidence_columns``.

    Vor ADR 0029 geschriebene Zeilen haben die Spalten nicht. Sie bekommen
    ``None`` statt Nullen -- ein alter Bericht weiss nichts ueber seine
    Abdeckung und soll das auch nicht behaupten.
    """
    if (
        row.research_distinct_sources is None
        or row.research_successful_fetches is None
        or row.research_rejected_tool_calls is None
        or row.research_dropped_citations is None
    ):
        # Alle vier werden als Satz geschrieben, also auch als Satz gelesen.
        # Ein ``or 0`` je Feld haette aus einer fehlenden Messung eine Null
        # gemacht -- eine Aussage ueber einen Lauf, den es nie gab.
        return None
    return ResearchEvidence(
        distinct_sources=row.research_distinct_sources,
        successful_fetches=row.research_successful_fetches,
        rejected_tool_calls=row.research_rejected_tool_calls,
        dropped_citations=row.research_dropped_citations,
    )


_FUNDAMENTALS_FIELDS = (
    "status",
    "analysis_version",
    "evaluated_at",
    "company_name",
    "reason",
    "price_used",
    "fiscal_years",
    "history",
    "tag_conflicts",
)


def _quelle_als_json(quelle: SourceRef) -> dict[str, Any]:
    """Die Quellenbindung aus CLAUDE.md, vollstaendig und flach.

    Alle fuenf Angaben, die ein Leser braucht, um den Wert in EDGAR
    wiederzufinden -- die URL laesst sich aus CIK und Einreichung jederzeit
    bilden und wird deshalb nicht mitgeschrieben.
    """
    return {
        "cik": quelle.cik,
        "accession": quelle.accession,
        "form": quelle.form,
        "filed": quelle.filed.isoformat(),
        "tag": quelle.tag,
    }


def _metrik_als_json(metric: Metric) -> dict[str, Any]:
    """Eine Kennzahl flach, mit ihrer Quellenbindung (CLAUDE.md).

    Dieselben Felder wie die Spalten in ``fundamental_metrics`` -- die
    Historie steht nur deshalb als JSONB daneben, weil sie im Ganzen
    geschrieben und gelesen wird (ADR 0067).
    """
    return {
        "name": metric.name.value,
        "value": metric.value,
        "unit": metric.unit.value,
        "basis": metric.basis.value,
        "currency": metric.currency,
        "period_start": None if metric.period_start is None else metric.period_start.isoformat(),
        "period_end": metric.period_end.isoformat(),
        "retrieved_at": metric.retrieved_at.isoformat(),
        "sources": [_quelle_als_json(quelle) for quelle in metric.sources],
    }


def _metrik_aus_json(eintrag: dict[str, Any]) -> Metric:
    roh_start = eintrag.get("period_start")
    return Metric(
        name=MetricName(eintrag["name"]),
        value=float(eintrag["value"]),
        unit=MetricUnit(eintrag["unit"]),
        basis=MetricBasis(eintrag["basis"]),
        period_start=None if roh_start is None else date.fromisoformat(str(roh_start)),
        period_end=date.fromisoformat(str(eintrag["period_end"])),
        currency=eintrag.get("currency"),
        sources=tuple(_quelle_aus_json(quelle) for quelle in eintrag.get("sources", ())),
        retrieved_at=datetime.fromisoformat(str(eintrag["retrieved_at"])),
    )


def _jahr_als_json(jahr: FiscalYearMetrics) -> dict[str, Any]:
    return {
        "period_end": jahr.period_end.isoformat(),
        "metrics": [_metrik_als_json(metric) for metric in jahr.metrics.values()],
    }


def _jahr_aus_json(eintrag: dict[str, Any]) -> FiscalYearMetrics:
    metriken = [_metrik_aus_json(metrik) for metrik in eintrag.get("metrics", ())]
    return FiscalYearMetrics(
        period_end=date.fromisoformat(str(eintrag["period_end"])),
        metrics={metric.name: metric for metric in metriken},
    )


def _quelle_aus_json(eintrag: dict[str, Any]) -> SourceRef:
    return SourceRef(
        cik=int(eintrag["cik"]),
        accession=str(eintrag["accession"]),
        form=str(eintrag["form"]),
        filed=date.fromisoformat(str(eintrag["filed"])),
        tag=str(eintrag["tag"]),
    )


def _score_columns(prefix: str, score: ScoreResult | None) -> dict[str, Any]:
    """Vier Spalten je Score: Wert, Status, Version und der Rest als JSONB.

    ``prefix`` ist ``swing`` oder ``long_term`` -- ein Mapper fuer beide,
    damit die Abbildung nicht an zwei Stellen auseinanderlaufen kann.
    """
    if score is None:
        return {
            f"{prefix}_score": None,
            f"{prefix}_status": None,
            f"{prefix}_version": None,
            f"{prefix}_detail": None,
        }
    return {
        f"{prefix}_score": score.value,
        f"{prefix}_status": score.status,
        f"{prefix}_version": score.version,
        f"{prefix}_detail": {
            "abdeckung": score.coverage,
            "konfidenz": score.confidence.value,
            "komponenten": [
                {
                    "name": komponente.name.value,
                    "gewicht": komponente.weight,
                    "wirksames_gewicht": komponente.effective_weight,
                    "teilwert": komponente.value,
                    "begruendung": komponente.reason,
                }
                for komponente in score.components
            ],
            "positive_faktoren": list(score.positive_factors),
            "negative_faktoren": list(score.negative_factors),
            "begrenzende_risiken": list(score.limiting_risks),
        },
    }


def _recommendation_columns(empfehlung: RecommendationResult | None) -> dict[str, Any]:
    if empfehlung is None:
        return {"recommendation": None, "recommendation_detail": None}
    return {
        "recommendation": empfehlung.level,
        "recommendation_detail": {
            "version": empfehlung.version,
            "begruendung": list(empfehlung.reasons),
            "deckelungen": list(empfehlung.applied_caps),
        },
    }


def _recommendation_from_row(row: ScreeningResultOrm) -> RecommendationResult | None:
    """Die Stufe samt Herleitung -- **streng gelesen**, wie die Scores daneben.

    Kein ``.get`` mit Ersatzwert: Geschrieben wird das Detail immer zusammen
    mit der Stufe. Eine fehlende Version stillschweigend zu einer leeren
    Zeichenkette zu machen ergaebe ein Ergebnis ohne Versionsangabe -- und
    die verlangt CLAUDE.md an jedem.
    """
    if row.recommendation is None:
        return None
    detail = row.recommendation_detail
    if detail is None:
        raise ValueError(
            f"Screening-Ergebnis {row.id}: Empfehlungsstufe {row.recommendation} ohne "
            "Herleitung -- die Zeile ist beschaedigt"
        )
    return RecommendationResult(
        level=Recommendation(row.recommendation),
        version=str(detail["version"]),
        reasons=tuple(detail["begruendung"]),
        applied_caps=tuple(detail["deckelungen"]),
    )


def _score_from_row(row: ScreeningResultOrm, prefix: str, kind: ScoreKind) -> ScoreResult | None:
    """Der Score aus seinen vier Spalten -- **durchgehend streng gelesen**.

    Kein ``.get`` mit Ersatzwert: Geschrieben wird das Detail immer im
    Ganzen und immer zusammen mit dem Status. Eine halb nachsichtige
    Fassung -- die einen Schluessel mit Vorgabe, der naechste mit
    ``KeyError`` -- verdeckt einen fehlenden Teil des Details als
    Abdeckung 0,0 und laesst den naechsten trotzdem den ganzen Lauf
    scheitern. Wenn hier etwas fehlt, ist die Zeile kaputt, und das soll
    man sehen.
    """
    status = getattr(row, f"{prefix}_status")
    if status is None:
        return None
    detail: dict[str, Any] = getattr(row, f"{prefix}_detail")
    return ScoreResult(
        kind=kind,
        status=ScoreStatus(status),
        version=getattr(row, f"{prefix}_version") or "",
        value=getattr(row, f"{prefix}_score"),
        components=tuple(
            ScoreComponent(
                name=ComponentName(eintrag["name"]),
                weight=float(eintrag["gewicht"]),
                value=(None if eintrag["teilwert"] is None else float(eintrag["teilwert"])),
                effective_weight=float(eintrag["wirksames_gewicht"]),
                reason=eintrag["begruendung"],
            )
            for eintrag in detail["komponenten"]
        ),
        coverage=float(detail["abdeckung"]),
        confidence=ScoreConfidence(detail["konfidenz"]),
        positive_factors=tuple(detail["positive_faktoren"]),
        negative_factors=tuple(detail["negative_faktoren"]),
        limiting_risks=tuple(detail["begrenzende_risiken"]),
    )


def _fundamentals_columns(snapshot: FundamentalSnapshot | None) -> dict[str, Any]:
    """Kopfspalten der Fundamentalanalyse, ``fundamentals_``-praefigiert.

    Wie bei ``_technical_columns`` werden ohne Auswertung alle Spalten
    ausdruecklich auf ``None`` gesetzt.
    """
    if snapshot is None:
        return {f"fundamentals_{name}": None for name in _FUNDAMENTALS_FIELDS}
    return {
        "fundamentals_status": snapshot.status,
        "fundamentals_analysis_version": snapshot.analysis_version,
        "fundamentals_evaluated_at": snapshot.evaluated_at,
        "fundamentals_company_name": snapshot.company_name,
        "fundamentals_reason": snapshot.reason,
        "fundamentals_price_used": snapshot.price_used,
        "fundamentals_fiscal_years": list(snapshot.fiscal_years),
        "fundamentals_history": [_jahr_als_json(jahr) for jahr in snapshot.history],
        "fundamentals_tag_conflicts": [
            {
                "figure": konflikt.figure.value,
                "period_end": konflikt.period_end.isoformat(),
                "chosen_tag": konflikt.chosen_tag,
                "chosen_value": konflikt.chosen_value,
                "other_tag": konflikt.other_tag,
                "other_value": konflikt.other_value,
            }
            for konflikt in snapshot.tag_conflicts
        ],
    }


_OPTIONS_FIELDS = (
    "status",
    "analysis_version",
    "evaluated_at",
    "reason",
    "underlying_price",
    "expiration",
    "strategies",
    "spread",
    "spread_reason",
)
"""Die ``options_``-Spalten ohne Praefix (Muster ``_FUNDAMENTALS_FIELDS``).
Einmal geschrieben, damit die beiden Zweige des Mappers nicht auseinander
laufen koennen."""


def _options_columns(analyse: OptionsAnalysis | None) -> dict[str, Any]:
    """Spalten der Optionsanalyse, ``options_``-praefigiert (ADR 0048).

    Die Auswahlparameter werden **nicht** mitgeschrieben: Sie stehen fuer
    jeden Vorschlag desselben Laufs gleich, und ``options_analysis_version``
    zusammen mit der Konfiguration des Laufs belegt sie. Anders als bei der
    Chartauswertung fordert Doc 14 hier keine Feineinstellung je Aktie.
    """
    if analyse is None:
        return {f"options_{name}": None for name in _OPTIONS_FIELDS}
    return {
        "options_status": analyse.status,
        "options_analysis_version": analyse.analysis_version,
        "options_evaluated_at": analyse.evaluated_at,
        "options_reason": analyse.reason,
        "options_underlying_price": analyse.underlying_price,
        "options_expiration": analyse.expiration,
        "options_strategies": [_strategie_als_json(s) for s in analyse.strategies],
        "options_spread": (
            _spread_als_json(analyse.spread) if analyse.spread is not None else None
        ),
        "options_spread_reason": analyse.spread_reason,
    }


def _spread_als_json(spread: PutSpread) -> dict[str, Any]:
    return {
        "verkaufs_strike": spread.short_strike,
        "absicherungs_strike": spread.hedge_strike,
        "absicherungskosten": spread.hedge_cost,
        "netto_gutschrift": spread.net_credit,
        "max_verlust": spread.max_loss,
        "kapitalbindung": spread.capital_at_risk,
        "kostenanteil": spread.hedge_cost_share,
        "rendite_auf_risiko": spread.return_on_risk,
        "liquiditaet": spread.hedge_liquidity.value,
        "delta": spread.hedge_delta,
        "open_interest": spread.hedge_open_interest,
        "volumen": spread.hedge_volume,
    }


def _spread_aus_json(eintrag: dict[str, Any]) -> PutSpread:
    return PutSpread(
        short_strike=eintrag["verkaufs_strike"],
        hedge_strike=eintrag["absicherungs_strike"],
        hedge_cost=eintrag["absicherungskosten"],
        net_credit=eintrag["netto_gutschrift"],
        max_loss=eintrag["max_verlust"],
        capital_at_risk=eintrag["kapitalbindung"],
        hedge_cost_share=eintrag["kostenanteil"],
        return_on_risk=eintrag["rendite_auf_risiko"],
        hedge_liquidity=LiquidityGrade(eintrag["liquiditaet"]),
        hedge_delta=eintrag["delta"],
        hedge_open_interest=eintrag["open_interest"],
        hedge_volume=eintrag["volumen"],
    )


def _strategie_als_json(strategie: PutStrategy) -> dict[str, Any]:
    return {
        "verfall": strategie.expiration.isoformat(),
        "restlaufzeit": strategie.days_to_expiration,
        "strike": strategie.strike,
        "abstand_zum_kurs": strategie.distance_to_price_pct,
        "praemie": strategie.premium,
        "break_even": strategie.break_even,
        "kapitalbindung": strategie.capital_at_risk,
        "einfache_rendite": strategie.simple_return,
        "annualisierte_rendite": strategie.annualized_return,
        "liquiditaet": strategie.liquidity.value,
        "liquiditaetswarnungen": list(strategie.liquidity_warnings),
        "geld": strategie.bid,
        "brief": strategie.ask,
        "mitte": strategie.mid,
        "delta": strategie.delta,
        "implizite_volatilitaet": strategie.implied_volatility,
        "open_interest": strategie.open_interest,
        "volumen": strategie.volume,
        "abstand_zur_unterstuetzung": strategie.distance_to_support_pct,
        "earnings_im_laufzeitfenster": strategie.earnings_within_term,
    }


def _options_from_row(row: ScreeningResultOrm) -> OptionsAnalysis | None:
    """Die Optionsanalyse aus ihren sieben Spalten -- **streng gelesen**.

    Wie ``_score_from_row``: Geschrieben wird die Liste immer zusammen mit
    dem Status. Fehlt hier ein Feld, ist die Zeile beschaedigt, und das soll
    man sehen -- statt einen Vorschlag ohne Praemie durchzulassen.
    """
    if row.options_status is None or row.options_evaluated_at is None:
        return None
    return OptionsAnalysis(
        status=OptionsStatus(row.options_status),
        evaluated_at=row.options_evaluated_at,
        analysis_version=row.options_analysis_version or "",
        underlying_price=row.options_underlying_price,
        expiration=row.options_expiration,
        strategies=tuple(
            _strategie_aus_json(eintrag) for eintrag in row.options_strategies or ()
        ),
        reason=row.options_reason,
        spread=(
            _spread_aus_json(row.options_spread)
            if row.options_spread is not None
            else None
        ),
        spread_reason=row.options_spread_reason,
    )


def _strategie_aus_json(eintrag: dict[str, Any]) -> PutStrategy:
    return PutStrategy(
        expiration=date.fromisoformat(str(eintrag["verfall"])),
        days_to_expiration=int(eintrag["restlaufzeit"]),
        strike=float(eintrag["strike"]),
        distance_to_price_pct=float(eintrag["abstand_zum_kurs"]),
        premium=float(eintrag["praemie"]),
        break_even=float(eintrag["break_even"]),
        capital_at_risk=float(eintrag["kapitalbindung"]),
        simple_return=float(eintrag["einfache_rendite"]),
        annualized_return=float(eintrag["annualisierte_rendite"]),
        liquidity=LiquidityGrade(eintrag["liquiditaet"]),
        liquidity_warnings=tuple(eintrag["liquiditaetswarnungen"]),
        bid=_zahl_oder_none(eintrag["geld"]),
        ask=_zahl_oder_none(eintrag["brief"]),
        mid=_zahl_oder_none(eintrag["mitte"]),
        delta=_zahl_oder_none(eintrag["delta"]),
        implied_volatility=_zahl_oder_none(eintrag["implizite_volatilitaet"]),
        open_interest=(
            None if eintrag["open_interest"] is None else int(eintrag["open_interest"])
        ),
        volume=None if eintrag["volumen"] is None else int(eintrag["volumen"]),
        distance_to_support_pct=_zahl_oder_none(eintrag["abstand_zur_unterstuetzung"]),
        earnings_within_term=eintrag["earnings_im_laufzeitfenster"],
    )


def _zahl_oder_none(wert: Any) -> float | None:
    """``None`` bleibt ``None`` -- ein fehlender Wert wird nicht zur Null."""
    return None if wert is None else float(wert)


_ANALYST_FIELDS = (
    "status",
    "analysis_version",
    "evaluated_at",
    "source",
    "source_url",
    "retrieved_at",
    "reason",
    "periods",
)
"""Die ``analyst_``-Spalten ohne Praefix (Muster ``_FUNDAMENTALS_FIELDS``).
Einmal geschrieben, damit die beiden Zweige des Mappers nicht auseinander
laufen koennen."""


def _analyst_columns(recommendations: AnalystRecommendations | None) -> dict[str, Any]:
    """Spalten der Analystenempfehlungen, ``analyst_``-praefigiert (ADR 0043)."""
    if recommendations is None:
        return {f"analyst_{name}": None for name in _ANALYST_FIELDS}
    return {
        "analyst_status": recommendations.status,
        "analyst_analysis_version": recommendations.analysis_version,
        "analyst_evaluated_at": recommendations.evaluated_at,
        "analyst_source": recommendations.source,
        "analyst_source_url": recommendations.source_url,
        "analyst_retrieved_at": recommendations.retrieved_at,
        "analyst_reason": recommendations.reason,
        "analyst_periods": [
            {
                "period": zeitraum.period.isoformat(),
                "strong_buy": zeitraum.strong_buy,
                "buy": zeitraum.buy,
                "hold": zeitraum.hold,
                "sell": zeitraum.sell,
                "strong_sell": zeitraum.strong_sell,
            }
            for zeitraum in recommendations.periods
        ],
    }


def _analyst_from_row(row: ScreeningResultOrm) -> AnalystRecommendations | None:
    if row.analyst_status is None or row.analyst_evaluated_at is None:
        return None
    return AnalystRecommendations(
        status=AnalystRecommendationStatus(row.analyst_status),
        evaluated_at=row.analyst_evaluated_at,
        periods=tuple(
            RecommendationPeriod(
                period=date.fromisoformat(str(eintrag["period"])),
                strong_buy=int(eintrag["strong_buy"]),
                buy=int(eintrag["buy"]),
                hold=int(eintrag["hold"]),
                sell=int(eintrag["sell"]),
                strong_sell=int(eintrag["strong_sell"]),
            )
            for eintrag in row.analyst_periods or ()
        ),
        source=row.analyst_source,
        source_url=row.analyst_source_url,
        retrieved_at=row.analyst_retrieved_at,
        reason=row.analyst_reason,
        analysis_version=row.analyst_analysis_version or "",
    )


def _fundamentals_from_row(row: ScreeningResultOrm) -> FundamentalSnapshot | None:
    if row.fundamentals_status is None or row.fundamentals_evaluated_at is None:
        return None
    return FundamentalSnapshot(
        symbol=row.stock.symbol,
        status=FundamentalStatus(row.fundamentals_status),
        evaluated_at=row.fundamentals_evaluated_at,
        analysis_version=row.fundamentals_analysis_version or "",
        company_name=row.fundamentals_company_name,
        metrics={
            MetricName(metrik.name): Metric(
                name=MetricName(metrik.name),
                value=metrik.value,
                unit=MetricUnit(metrik.unit),
                basis=MetricBasis(metrik.basis),
                period_start=metrik.period_start,
                period_end=metrik.period_end,
                currency=metrik.currency,
                sources=tuple(_quelle_aus_json(eintrag) for eintrag in metrik.sources),
                retrieved_at=metrik.retrieved_at,
            )
            for metrik in row.fundamental_metrics
        },
        fiscal_years=tuple(row.fundamentals_fiscal_years or ()),
        history=tuple(_jahr_aus_json(eintrag) for eintrag in row.fundamentals_history or ()),
        price_used=row.fundamentals_price_used,
        tag_conflicts=tuple(
            TagConflict(
                figure=FigureName(eintrag["figure"]),
                period_end=date.fromisoformat(str(eintrag["period_end"])),
                chosen_tag=str(eintrag["chosen_tag"]),
                chosen_value=float(eintrag["chosen_value"]),
                other_tag=str(eintrag["other_tag"]),
                other_value=float(eintrag["other_value"]),
            )
            for eintrag in row.fundamentals_tag_conflicts or ()
        ),
        reason=row.fundamentals_reason,
    )


def _technical_columns(technical: TechnicalSnapshot | None) -> dict[str, Any]:
    """Spaltenwerte der Chartauswertung, ``technical_``-praefigiert.

    Ohne Auswertung werden alle Spalten ausdruecklich auf ``None`` gesetzt,
    statt sie wegzulassen: Beim Wiederverwenden einer Zeile haenge sonst am
    Spalten-Default, ob ein alter Wert stehen bleibt.
    """
    if technical is None:
        return {f"technical_{name}": None for name in _TECHNICAL_FIELDS}
    return {
        "technical_status": technical.status,
        "technical_evaluated_at": technical.evaluated_at,
        "technical_analysis_version": technical.analysis_version,
        # ``dict(...)``, weil die Domain eine ``Mapping`` fuehrt und
        # SQLAlchemy einen serialisierbaren Wert braucht.
        "technical_parameters": (
            None if technical.parameters is None else dict(technical.parameters)
        ),
        "technical_reason": technical.reason,
        "technical_candle_timestamp": technical.candle_timestamp,
        "technical_close": technical.close,
        "technical_trend": technical.trend,
        "technical_rsi": technical.rsi,
        "technical_ema5": technical.ema5,
        "technical_ema20": technical.ema20,
        "technical_distance_to_ema5_pct": technical.distance_to_ema5_pct,
        "technical_distance_to_ema20_pct": technical.distance_to_ema20_pct,
        "technical_atr": technical.atr,
        "technical_atr_pct": technical.atr_pct,
        "technical_recent_high": technical.recent_high,
        "technical_recent_high_at": technical.recent_high_at,
        "technical_recent_low": technical.recent_low,
        "technical_recent_low_at": technical.recent_low_at,
        "technical_downside_to_support_pct": technical.downside_to_support_pct,
        "technical_upside_to_resistance_pct": technical.upside_to_resistance_pct,
        "technical_chance_risk_ratio": technical.chance_risk_ratio,
    }


_TECHNICAL_AI_FIELDS = (
    "status",
    "evaluated_at",
    "model",
    "prompt_version",
    "interpreted_analysis_version",
    "summary",
    "trend_strength",
    "breakout_quality",
    "momentum_state",
    "false_signal_risk",
    "risk_reward_rating",
    "swing_entry_plausibility",
    "false_signal_risks",
    "confidence",
    "reason",
)


def _technical_ai_columns(assessment: TechnicalAssessment | None) -> dict[str, Any]:
    """Spaltenwerte der KI-Einordnung, ``technical_ai_``-praefigiert.

    Wie ``_technical_columns``: ohne Einordnung werden alle Spalten
    ausdruecklich auf ``None`` gesetzt statt weggelassen. Beide Zweige muessen
    dieselbe Schluesselmenge liefern -- ein Test sichert das zu.

    Beruehrt keine einzige ``technical_``-Spalte: Doc 10, Paragraph 6.8
    verlangt die getrennte Speicherung von Berechnung und Interpretation.
    """
    if assessment is None:
        return {f"technical_ai_{name}": None for name in _TECHNICAL_AI_FIELDS}
    return {
        "technical_ai_status": assessment.status,
        "technical_ai_evaluated_at": assessment.evaluated_at,
        "technical_ai_model": assessment.model,
        "technical_ai_prompt_version": assessment.prompt_version,
        "technical_ai_interpreted_analysis_version": assessment.interpreted_analysis_version,
        "technical_ai_summary": assessment.summary,
        "technical_ai_trend_strength": assessment.trend_strength,
        "technical_ai_breakout_quality": assessment.breakout_quality,
        "technical_ai_momentum_state": assessment.momentum_state,
        "technical_ai_false_signal_risk": assessment.false_signal_risk,
        "technical_ai_risk_reward_rating": assessment.risk_reward_rating,
        "technical_ai_swing_entry_plausibility": assessment.swing_entry_plausibility,
        "technical_ai_false_signal_risks": list(assessment.false_signal_risks),
        "technical_ai_confidence": assessment.confidence,
        "technical_ai_reason": assessment.reason,
    }


def _technical_ai_from_row(row: ScreeningResultOrm) -> TechnicalAssessment | None:
    """Liest die KI-Einordnung zurueck, sofern eine gespeichert wurde."""
    if row.technical_ai_status is None:
        return None
    evaluated_at = _require_paired_evaluated_at(
        row.id, row.technical_ai_evaluated_at, "technical_ai_status", "technical_ai_evaluated_at"
    )
    return TechnicalAssessment(
        status=TechnicalAssessmentStatus(row.technical_ai_status),
        evaluated_at=evaluated_at,
        model=row.technical_ai_model,
        prompt_version=row.technical_ai_prompt_version,
        interpreted_analysis_version=row.technical_ai_interpreted_analysis_version,
        summary=row.technical_ai_summary,
        trend_strength=(
            None
            if row.technical_ai_trend_strength is None
            else TrendStrength(row.technical_ai_trend_strength)
        ),
        breakout_quality=(
            None
            if row.technical_ai_breakout_quality is None
            else BreakoutQuality(row.technical_ai_breakout_quality)
        ),
        momentum_state=(
            None
            if row.technical_ai_momentum_state is None
            else MomentumState(row.technical_ai_momentum_state)
        ),
        false_signal_risk=(
            None
            if row.technical_ai_false_signal_risk is None
            else FalseSignalRisk(row.technical_ai_false_signal_risk)
        ),
        risk_reward_rating=(
            None
            if row.technical_ai_risk_reward_rating is None
            else RiskRewardRating(row.technical_ai_risk_reward_rating)
        ),
        swing_entry_plausibility=(
            None
            if row.technical_ai_swing_entry_plausibility is None
            else SwingEntryPlausibility(row.technical_ai_swing_entry_plausibility)
        ),
        false_signal_risks=tuple(row.technical_ai_false_signal_risks or ()),
        confidence=row.technical_ai_confidence,
        reason=row.technical_ai_reason,
    )


def _outcome_from_row(row: ScreeningResultOrm) -> StockScreeningOutcome:
    stock = Stock(id=row.stock.id, symbol=row.stock.symbol, exchange=row.stock.exchange)
    events = tuple(
        SignalEvent(
            signal_type=SignalType(event.signal_type),
            candle_index=event.candle_index,
            candle_at=event.candle_at,
        )
        for event in row.signal_events
    )
    result = ScreeningResult(
        status=ScreeningStatus(row.status),
        fired_signal_types=frozenset(event.signal_type for event in events),
        signal_events=events,
        reason=row.reason,
        affected_index=row.affected_index,
    )
    earnings: EarningsFilterResult | None = None
    if row.earnings_status is not None:
        earnings_evaluated_at = _require_paired_evaluated_at(
            row.id, row.earnings_evaluated_at, "earnings_status", "earnings_evaluated_at"
        )
        earnings = EarningsFilterResult(
            status=EarningsFilterStatus(row.earnings_status),
            evaluated_at=earnings_evaluated_at,
            next_earnings_date=row.earnings_next_date,
            candles_until_earnings=row.earnings_candles_until,
            source=row.earnings_source,
            reason=row.earnings_reason,
        )
    research: ResearchReport | None = None
    if row.research_status is not None:
        research_evaluated_at = _require_paired_evaluated_at(
            row.id, row.research_evaluated_at, "research_status", "research_evaluated_at"
        )
        research = ResearchReport(
            status=ResearchStatus(row.research_status),
            evaluated_at=research_evaluated_at,
            model=row.research_model,
            prompt_version=row.research_prompt_version,
            analysis_version=row.research_analysis_version,
            summary=row.research_summary,
            positive_factors=tuple(row.research_positive_factors or ()),
            negative_factors=tuple(row.research_negative_factors or ()),
            risks=tuple(row.research_risks or ()),
            confidence=row.research_confidence,
            citations=tuple(
                Citation(
                    url=citation.url,
                    title=citation.title,
                    retrieved_at=citation.retrieved_at,
                    cited_text=citation.cited_text,
                    license_class=SourceLicenseClass(citation.license_class),
                    transformation=citation.transformation,
                    # Vor ADR 0029 geschriebene Zeilen tragen keinen Rang. Sie
                    # bekommen UNRANKED -- "wir wissen es nicht" -- statt einer
                    # nachtraeglich erfundenen Einstufung.
                    source_rank=(
                        SourceRank(citation.source_rank)
                        if citation.source_rank is not None
                        else SourceRank.UNRANKED
                    ),
                    source_age=citation.source_age,
                )
                for citation in row.research_citations
            ),
            coverage=(
                ResearchCoverage(row.research_coverage)
                if row.research_coverage is not None
                else None
            ),
            evidence=_research_evidence(row),
            reason=row.research_reason,
        )
    return StockScreeningOutcome(
        analysis_run_id=row.analysis_run_id,
        stock=stock,
        result=result,
        decision_candle_index=row.decision_candle_index,
        evaluated_at=row.evaluated_at,
        signal_rule_version=row.signal_rule_version,
        technical=_technical_from_row(row),
        technical_assessment=_technical_ai_from_row(row),
        earnings=earnings,
        research=research,
        fundamentals=_fundamentals_from_row(row),
        analysts=_analyst_from_row(row),
        swing_score=_score_from_row(row, "swing", ScoreKind.SWING),
        investment_score=_score_from_row(row, "long_term", ScoreKind.LONG_TERM),
        recommendation=_recommendation_from_row(row),
        options=_options_from_row(row),
    )


class SqlAlchemyScreeningResultRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, outcome: StockScreeningOutcome) -> None:
        earnings = outcome.earnings
        research = outcome.research
        row = ScreeningResultOrm(
            id=uuid.uuid4(),
            analysis_run_id=outcome.analysis_run_id,
            stock_id=outcome.stock.id,
            status=outcome.result.status,
            reason=outcome.result.reason,
            affected_index=outcome.result.affected_index,
            decision_candle_index=outcome.decision_candle_index,
            evaluated_at=outcome.evaluated_at,
            signal_rule_version=outcome.signal_rule_version,
            earnings_status=earnings.status if earnings is not None else None,
            earnings_evaluated_at=earnings.evaluated_at if earnings is not None else None,
            earnings_next_date=earnings.next_earnings_date if earnings is not None else None,
            earnings_candles_until=(
                earnings.candles_until_earnings if earnings is not None else None
            ),
            earnings_source=earnings.source if earnings is not None else None,
            earnings_reason=earnings.reason if earnings is not None else None,
            research_status=research.status if research is not None else None,
            research_evaluated_at=research.evaluated_at if research is not None else None,
            research_model=research.model if research is not None else None,
            research_prompt_version=research.prompt_version if research is not None else None,
            research_analysis_version=(
                research.analysis_version if research is not None else None
            ),
            research_summary=research.summary if research is not None else None,
            research_positive_factors=(
                list(research.positive_factors) if research is not None else None
            ),
            research_negative_factors=(
                list(research.negative_factors) if research is not None else None
            ),
            research_risks=list(research.risks) if research is not None else None,
            research_confidence=research.confidence if research is not None else None,
            research_reason=research.reason if research is not None else None,
            research_coverage=research.coverage if research is not None else None,
            **_research_evidence_columns(research.evidence if research is not None else None),
            **_technical_columns(outcome.technical),
            **_technical_ai_columns(outcome.technical_assessment),
            **_fundamentals_columns(outcome.fundamentals),
            **_analyst_columns(outcome.analysts),
            **_score_columns("swing", outcome.swing_score),
            **_score_columns("long_term", outcome.investment_score),
            **_recommendation_columns(outcome.recommendation),
            **_options_columns(outcome.options),
        )
        row.signal_events = [
            SignalEventOrm(
                id=uuid.uuid4(),
                signal_type=event.signal_type,
                candle_index=event.candle_index,
                candle_at=event.candle_at,
            )
            for event in outcome.result.signal_events
        ]
        row.research_citations = [
            ResearchCitationOrm(
                id=uuid.uuid4(),
                position=position,
                url=citation.url,
                title=citation.title,
                retrieved_at=citation.retrieved_at,
                cited_text=citation.cited_text,
                license_class=citation.license_class,
                transformation=citation.transformation,
                source_rank=citation.source_rank,
                source_age=citation.source_age,
            )
            for position, citation in enumerate(
                research.citations if research is not None else ()
            )
        ]
        technical = outcome.technical
        row.technical_zones = [
            TechnicalZoneOrm(
                id=uuid.uuid4(),
                position=position,
                lower=zone.lower,
                upper=zone.upper,
                kind=zone.kind,
                strength=zone.strength,
                touch_count=zone.touch_count,
                last_confirmed_at=zone.last_confirmed_at,
                distance_pct=zone.distance_pct,
                pivot_count=zone.pivot_count,
            )
            for position, zone in enumerate(technical.zones if technical is not None else ())
        ]
        fundamentals = outcome.fundamentals
        row.fundamental_metrics = [
            FundamentalMetricOrm(
                id=uuid.uuid4(),
                position=position,
                name=metric.name,
                value=metric.value,
                unit=metric.unit,
                currency=metric.currency,
                basis=metric.basis,
                period_start=metric.period_start,
                period_end=metric.period_end,
                retrieved_at=metric.retrieved_at,
                sources=[_quelle_als_json(quelle) for quelle in metric.sources],
            )
            for position, metric in enumerate(
                fundamentals.metrics.values() if fundamentals is not None else ()
            )
        ]
        optionen = outcome.options
        row.option_quotes = [
            OptionQuoteOrm(
                id=uuid.uuid4(),
                position=position,
                expiration=quote.expiration,
                strike=quote.strike,
                bid=quote.bid,
                ask=quote.ask,
                delta=quote.delta,
                implied_volatility=quote.implied_volatility,
                open_interest=quote.open_interest,
                volume=quote.volume,
            )
            for position, quote in enumerate(
                optionen.quotes if optionen is not None else ()
            )
        ]
        self._session.add(row)

    def list_for_run(self, run_id: uuid.UUID) -> Sequence[StockScreeningOutcome]:
        rows = (
            self._session.execute(
                select(ScreeningResultOrm).where(ScreeningResultOrm.analysis_run_id == run_id)
            )
            .scalars()
            .all()
        )
        return tuple(_outcome_from_row(row) for row in rows)

    def count_by_earnings_status(self, run_id: uuid.UUID) -> Mapping[EarningsFilterStatus, int]:
        rows = self._session.execute(
            select(ScreeningResultOrm.earnings_status, func.count())
            .where(
                ScreeningResultOrm.analysis_run_id == run_id,
                # Die Spalte ist nur bei Kandidaten gesetzt; ohne diese
                # Bedingung zaehlte eine NULL-Gruppe mit, die keinen Status
                # bedeutet, sondern eine nicht gestellte Frage.
                ScreeningResultOrm.earnings_status.is_not(None),
            )
            .group_by(ScreeningResultOrm.earnings_status)
        ).all()
        return {EarningsFilterStatus(status): anzahl for status, anzahl in rows}

    def latest_candidate_analyses(
        self, *, since: datetime, until: datetime
    ) -> Mapping[str, CandidateAnalysisAnchor]:
        # Seit ADR 0062 laeuft die Abfrage nicht nur einmal je Tageslauf,
        # sondern je Lauf in jeder Laufansicht und im Export -- der Index auf
        # (status, evaluated_at) haelt sie flach, wenn die Tabelle waechst.
        query = (
            select(
                StockOrm.symbol,
                ScreeningResultOrm.evaluated_at,
                ScreeningResultOrm.analysis_run_id,
            )
            .join(StockOrm, StockOrm.id == ScreeningResultOrm.stock_id)
            .where(
                ScreeningResultOrm.status == ScreeningStatus.CANDIDATE,
                ScreeningResultOrm.evaluated_at >= since,
                # Der laufende Handelstag sperrt nicht (ADR 0054): Ein
                # Wiederholungslauf desselben Tages saehe sonst die Zeilen
                # eines abgebrochenen Laufs als Sperre.
                ScreeningResultOrm.evaluated_at < until,
            )
            # Je Symbol die juengste Zeile -- mit ihrem Lauf (ADR 0062).
            .distinct(StockOrm.symbol)
            .order_by(StockOrm.symbol, ScreeningResultOrm.evaluated_at.desc())
        )
        return {
            symbol: CandidateAnalysisAnchor(evaluated_at=evaluated_at, analysis_run_id=run_id)
            for symbol, evaluated_at, run_id in self._session.execute(query).tuples().all()
        }

    def list_candidates(self) -> Sequence[RecordedCandidate]:
        zeilen = self._session.execute(
            select(
                ScreeningResultOrm.id,
                ScreeningResultOrm.analysis_run_id,
                AnalysisRunOrm.started_at,
                StockOrm.symbol,
                ScreeningResultOrm.evaluated_at,
                ScreeningResultOrm.signal_rule_version,
                ScreeningResultOrm.technical_candle_timestamp,
                ScreeningResultOrm.technical_close,
            )
            .join(StockOrm, StockOrm.id == ScreeningResultOrm.stock_id)
            .join(AnalysisRunOrm, AnalysisRunOrm.id == ScreeningResultOrm.analysis_run_id)
            .where(ScreeningResultOrm.status == ScreeningStatus.CANDIDATE)
            .order_by(ScreeningResultOrm.evaluated_at, StockOrm.symbol)
        ).all()
        # Zweite Abfrage statt Join: Ein Join vervielfachte jede Zeile mit
        # ihren Signalen, und die Gruppierung danach waere dieselbe Arbeit.
        signale: defaultdict[uuid.UUID, set[SignalType]] = defaultdict(set)
        for ergebnis_id, typ in self._session.execute(
            select(SignalEventOrm.screening_result_id, SignalEventOrm.signal_type)
            .join(ScreeningResultOrm, ScreeningResultOrm.id == SignalEventOrm.screening_result_id)
            .where(ScreeningResultOrm.status == ScreeningStatus.CANDIDATE)
        ).tuples():
            signale[ergebnis_id].add(SignalType(typ))
        return tuple(
            RecordedCandidate(
                screening_result_id=zeile.id,
                analysis_run_id=zeile.analysis_run_id,
                run_started_at=zeile.started_at,
                symbol=zeile.symbol,
                evaluated_at=zeile.evaluated_at,
                signal_rule_version=zeile.signal_rule_version,
                fired_signals=frozenset(signale.get(zeile.id, ())),
                decision_candle_at=zeile.technical_candle_timestamp,
                close_at_decision=zeile.technical_close,
            )
            for zeile in zeilen
        )

    def symbols_for_run(self, run_id: uuid.UUID) -> frozenset[str]:
        rows = self._session.execute(
            select(StockOrm.symbol)
            .join(ScreeningResultOrm, ScreeningResultOrm.stock_id == StockOrm.id)
            .where(ScreeningResultOrm.analysis_run_id == run_id)
        ).scalars()
        return frozenset(rows)


class SqlAlchemyProcessingErrorRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, error: StockProcessingError) -> None:
        self._session.add(
            ProcessingErrorOrm(
                id=uuid.uuid4(),
                analysis_run_id=error.analysis_run_id,
                stock_symbol=error.stock_symbol,
                message=error.message,
                occurred_at=error.occurred_at,
            )
        )

    def list_for_run(self, run_id: uuid.UUID) -> Sequence[StockProcessingError]:
        rows = (
            self._session.execute(
                select(ProcessingErrorOrm).where(ProcessingErrorOrm.analysis_run_id == run_id)
            )
            .scalars()
            .all()
        )
        return tuple(
            StockProcessingError(
                analysis_run_id=row.analysis_run_id,
                stock_symbol=row.stock_symbol,
                message=row.message,
                occurred_at=row.occurred_at,
            )
            for row in rows
        )

    def count_for_run(self, run_id: uuid.UUID) -> int:
        return self._session.execute(
            select(func.count())
            .select_from(ProcessingErrorOrm)
            .where(ProcessingErrorOrm.analysis_run_id == run_id)
        ).scalar_one()


BARS_JE_INSERT = 1_000
"""Zeilen je Einfuegevorgang.

PostgreSQL nimmt hoechstens 65.535 Parameter je Anweisung entgegen. Bei
sieben Spalten je Bar reisst ein einzelnes Insert deshalb ab 9.363 Zeilen ab
-- nachgestellt und belegt. Der Standardzuschnitt (15-Minuten-Bars, ein Jahr
Historie) liegt mit rund 6.550 Bars knapp darunter und liefe heute noch
durch; fuenf Minuten Barbreite oder der in ADR 0014 (E3) vorgesehene
Fuenf-Jahres-Batch scheiterten sofort.

Tausend Zeilen belegen 7.000 Parameter -- reichlich Abstand, ohne die Zahl
der Anweisungen unnoetig hochzutreiben. Alle Bloecke laufen in derselben
Transaktion; ein Abbruch dazwischen laesst nichts halb Geschriebenes zurueck.
"""


class SqlAlchemyOptionQuoteRepository:
    """Lesezugriff auf die gespeicherten Rohnotierungen (ADR 0058, Stufe 0).

    Nur lesend. Geschrieben werden die Notierungen als Kinder des
    Screening-Ergebnisses, in derselben Transaktion wie es -- ein zweiter
    Schreibweg koennte eine Notierung ohne ihr Ergebnis hinterlassen.

    Der Verbund holt Symbol, Zeitpunkt und Aktienkurs von der Elternzeile: Sie
    stehen dort, weil sie zum Abruf gehoeren und nicht zum einzelnen
    Kontrakt. Ein Kurs an jeder Notierung waere derselbe Wert zwoelfmal.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self) -> Sequence[StoredQuote]:
        rows = self._session.execute(
            select(
                StockOrm.symbol,
                ScreeningResultOrm.options_evaluated_at,
                ScreeningResultOrm.options_underlying_price,
                OptionQuoteOrm,
            )
            .join(
                ScreeningResultOrm,
                OptionQuoteOrm.screening_result_id == ScreeningResultOrm.id,
            )
            .join(StockOrm, ScreeningResultOrm.stock_id == StockOrm.id)
            .order_by(
                StockOrm.symbol,
                ScreeningResultOrm.options_evaluated_at,
                OptionQuoteOrm.position,
            )
        ).all()
        return tuple(
            StoredQuote(
                symbol=symbol,
                observed_at=evaluated_at,
                underlying_price=price,
                quote=OptionQuote(
                    expiration=row.expiration,
                    strike=row.strike,
                    bid=row.bid,
                    ask=row.ask,
                    delta=row.delta,
                    implied_volatility=row.implied_volatility,
                    open_interest=row.open_interest,
                    volume=row.volume,
                ),
            )
            for symbol, evaluated_at, price, row in rows
            # Ohne Zeitpunkt oder Kurs laesst sich nichts vergleichen. Beide
            # sind an einer Zeile mit Notierungen immer gesetzt -- die Spalten
            # sind nur deshalb nullable, weil sie bei Aktien ohne
            # Optionsanalyse leer bleiben.
            if evaluated_at is not None and price is not None
        )


class SqlAlchemyIntradayBarRepository:
    """Bar-Speicher fuer den Backfill.

    Alle Schreibvorgaenge sind ueber den Schluessel ``(symbol, start)``
    idempotent. Das ist keine Bequemlichkeit, sondern die Eigenschaft, die den
    Backfill wiederholbar macht: Ein abgebrochener Lauf wird schlicht erneut
    gestartet, und ueberlappende Zeitraeume kosten nichts.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def latest_start(self, symbol: str) -> datetime | None:
        return self._session.execute(
            select(func.max(IntradayBarOrm.start)).where(IntradayBarOrm.symbol == symbol)
        ).scalar_one_or_none()

    def latest_start_overall(self) -> datetime | None:
        return self._session.execute(select(func.max(IntradayBarOrm.start))).scalar_one_or_none()

    def earliest_start(self, symbol: str) -> datetime | None:
        return self._session.execute(
            select(func.min(IntradayBarOrm.start)).where(IntradayBarOrm.symbol == symbol)
        ).scalar_one_or_none()

    def add_all(self, symbol: str, bars: Sequence[IntradayBar]) -> int:
        if not bars:
            return 0
        self._reject_naive(symbol, bars)
        neu = 0
        for block in range(0, len(bars), BARS_JE_INSERT):
            neu += self._insert(symbol, bars[block : block + BARS_JE_INSERT])
        return neu

    @staticmethod
    def _reject_naive(symbol: str, bars: Sequence[IntradayBar]) -> None:
        """Naive Zeitstempel kommen hier nicht durch.

        Doc 10 untersagt sie, und ``ruff`` setzt das im eigenen Code ueber die
        ``DTZ``-Regeln durch. Eine Systemgrenze erreicht das nicht: PostgreSQL
        nimmt einen naiven Zeitstempel fuer eine ``timestamptz``-Spalte an und
        legt ihn in der Zeitzone der Datenbanksitzung aus -- serverabhaengig
        und damit nicht vorhersagbar. Zurueck kaeme ein zeitzonenbehafteter
        Wert, an dem nichts mehr auf den Fehler hinweist.

        Aus 09:30 New Yorker Zeit wuerde so 09:30 UTC. Der Bar laege
        ausserhalb des Sitzungsfensters, die Kerzenbildung verwuerfe ihn, und
        der Handelstag saehe aus wie einer ohne jede Lieferung -- der einzige
        Fall, den die Lueckenpruefung nicht erkennen kann.
        """
        naive = [bar.start for bar in bars if bar.start.tzinfo is None]
        if naive:
            raise ValueError(
                f"'{symbol}': {len(naive)} Bars ohne Zeitzone, erster {naive[0].isoformat()}. "
                "Zeitstempel muessen zeitzonenbehaftet sein (Doc 10)."
            )

    def _insert(self, symbol: str, bars: Sequence[IntradayBar]) -> int:
        statement = (
            pg_insert(IntradayBarOrm)
            .values(
                [
                    {
                        "symbol": symbol,
                        "start": bar.start,
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "volume": bar.volume,
                    }
                    for bar in bars
                ]
            )
            .on_conflict_do_nothing(index_elements=["symbol", "start"])
            # Nicht ueber rowcount zaehlen: Bei einem Insert mit mehreren
            # Zeilen liefert der Treiber dafuer -1. RETURNING gibt bei
            # ON CONFLICT DO NOTHING ausschliesslich die tatsaechlich
            # geschriebenen Zeilen zurueck.
            .returning(IntradayBarOrm.start)
        )
        return len(self._session.execute(statement).all())

    def list_for(self, symbol: str) -> Sequence[IntradayBar]:
        rows = (
            self._session.execute(
                select(IntradayBarOrm)
                .where(IntradayBarOrm.symbol == symbol)
                .order_by(IntradayBarOrm.start)
            )
            .scalars()
            .all()
        )
        return tuple(
            IntradayBar(
                start=row.start,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
            )
            for row in rows
        )


def _gesamtwert(score: ScoreResult | None) -> float | None:
    """Die Zahl eines Scores -- ``None`` auch dann, wenn es einen Score gibt,
    er aber ``INSUFFICIENT_DATA`` ist. Eine Spalte, die nur zum Sortieren da
    ist, darf keinen Wert fuehren, den es nicht gibt."""
    return score.value if score is not None else None


def _horizon_metrics_from_row(row: BacktestResultOrm) -> HorizonMetrics:
    return HorizonMetrics(
        horizon=row.horizon,
        raw_event_count=row.raw_event_count,
        deduplicated_event_count=row.deduplicated_event_count,
        hit_rate=row.hit_rate,
        mean_return=row.mean_return,
        median_return=row.median_return,
        max_loss=row.max_loss,
        drawdown=row.drawdown,
        held_above_entry_rate=row.held_above_entry_rate,
        confidence=BacktestConfidence(row.confidence),
    )


def _group_rows_into_results(rows: Sequence[BacktestResultOrm]) -> tuple[BacktestResult, ...]:
    """Fasst Zeilen (eine je Horizont) wieder zu einem ``BacktestResult`` je
    Aktie, Signalkombination und Berechnungszeitpunkt zusammen."""
    grouped: dict[tuple[uuid.UUID, frozenset[SignalType], datetime], list[BacktestResultOrm]] = (
        defaultdict(list)
    )
    for row in rows:
        signal_types = _signal_types_aus_spalte(row.signal_types)
        grouped[(row.stock_id, signal_types, row.evaluated_at)].append(row)

    results = []
    for (stock_id, signal_types, evaluated_at), group_rows in grouped.items():
        first = group_rows[0]
        horizons = tuple(
            _horizon_metrics_from_row(row) for row in sorted(group_rows, key=lambda r: r.horizon)
        )
        results.append(
            BacktestResult(
                stock_id=stock_id,
                signal_types=signal_types,
                signal_rule_version=first.signal_rule_version,
                evaluated_at=evaluated_at,
                history_start=first.history_start,
                history_end=first.history_end,
                horizons=horizons,
                earnings_exclusion_applied=first.earnings_exclusion_applied,
            )
        )
    return tuple(results)


def _stored_report_from_row(row: StockReportOrm) -> StoredReport:
    return StoredReport(
        id=row.id,
        symbol=row.stock.symbol,
        created_at=row.created_at,
        report_schema_version=row.report_schema_version,
        app_version=row.app_version,
        recommendation=row.recommendation,
        swing_score=row.swing_score,
        investment_score=row.investment_score,
        document=row.document,
        analysis_run_id=row.analysis_run_id,
    )


class SqlAlchemyStockReportRepository:
    """Berichte schreiben und je Lauf wieder lesen (ADR 0039).

    Kein Update-Pfad. Das Dokument geht als JSONB hinein und kommt unveraendert
    heraus -- es ist die verbindliche Fassung, nicht eine Ableitung, die man
    beim Lesen neu bauen duerfte.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, report: StockReport) -> None:
        self._session.add(
            StockReportOrm(
                id=uuid.uuid4(),
                analysis_run_id=report.analysis_run_id,
                stock_id=report.stock_id,
                created_at=report.created_at,
                report_schema_version=report.report_schema_version,
                app_version=report.app_version,
                scoring_version=report.scoring_version,
                # Nur die Stufe: Die Spalte beantwortet die Frage, fuer die
                # man das Dokument nicht oeffnen muss. Begruendung und
                # Deckelungen stehen vollstaendig in ``document`` und in
                # ``screening_results.recommendation_detail``.
                recommendation=(
                    report.recommendation.level if report.recommendation is not None else None
                ),
                # Nur die Zahl: Die Spalten daneben beantworten die Frage,
                # fuer die man das Dokument nicht oeffnen muss. Der
                # vollstaendige Score mit Teilwerten, Gewichten und
                # Begruendung steht in ``document`` -- und in
                # ``screening_results``.
                swing_score=_gesamtwert(report.swing_score),
                investment_score=_gesamtwert(report.investment_score),
                summary=report.summary,
                document=as_document(report),
            )
        )

    def list_for_run(self, analysis_run_id: uuid.UUID) -> Sequence[StoredReport]:
        rows = (
            self._session.execute(
                select(StockReportOrm)
                .options(selectinload(StockReportOrm.stock))
                # Der Verbund traegt die Sortierung nach Symbol; geladen wird
                # die Aktie ueber ``selectinload``, sonst holte sie jede Zeile
                # einzeln nach.
                .join(StockReportOrm.stock)
                .where(StockReportOrm.analysis_run_id == analysis_run_id)
                # Dieselbe Rangfolge wie in der Ergebnismeldung: bester
                # Swing-Score zuerst, fehlender zuletzt, bei Gleichstand nach
                # Symbol (``domain/report/notification.py``). Zwei Umsetzungen
                # derselben Regel liefen frueher oder spaeter auseinander.
                .order_by(nullslast(StockReportOrm.swing_score.desc()), StockOrm.symbol)
            )
            .scalars()
            .all()
        )
        return [_stored_report_from_row(row) for row in rows]

    def get(self, report_id: uuid.UUID) -> StoredReport | None:
        row = self._session.get(StockReportOrm, report_id)
        return None if row is None else _stored_report_from_row(row)

    def list_for_symbol(
        self, symbol: str, *, limit: int, offset: int
    ) -> Sequence[StoredReport]:
        rows = (
            self._session.execute(
                select(StockReportOrm)
                .options(selectinload(StockReportOrm.stock))
                .join(StockReportOrm.stock)
                .where(StockOrm.symbol == symbol)
                .order_by(StockReportOrm.created_at.desc(), StockReportOrm.id)
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return [_stored_report_from_row(row) for row in rows]

    def count_for_symbol(self, symbol: str) -> int:
        return self._session.execute(
            select(func.count())
            .select_from(StockReportOrm)
            .join(StockReportOrm.stock)
            .where(StockOrm.symbol == symbol)
        ).scalar_one()

    def latest_for_all_symbols(self) -> Mapping[str, StoredReport]:
        rows = (
            self._session.execute(
                select(StockReportOrm)
                .options(selectinload(StockReportOrm.stock))
                .distinct(StockReportOrm.stock_id)
                .order_by(
                    StockReportOrm.stock_id,
                    StockReportOrm.created_at.desc(),
                    StockReportOrm.id,
                )
            )
            .scalars()
            .all()
        )
        return {row.stock.symbol: _stored_report_from_row(row) for row in rows}

    def count_for_all_symbols(self) -> Mapping[str, int]:
        rows = self._session.execute(
            select(StockOrm.symbol, func.count(StockReportOrm.id))
            .join(StockReportOrm, StockReportOrm.stock_id == StockOrm.id)
            .group_by(StockOrm.symbol)
        ).tuples()
        # `.all()` zuerst: Ein Result hat `keys()`, und `dict()` hielte es
        # fuer ein Mapping.
        return dict(rows.all())


class SqlAlchemyBacktestResultRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, result: BacktestResult, analysis_run_id: uuid.UUID | None = None) -> None:
        sorted_signal_types = _signal_types_als_spalte(result.signal_types)
        rows = [
            BacktestResultOrm(
                id=uuid.uuid4(),
                stock_id=result.stock_id,
                analysis_run_id=analysis_run_id,
                signal_types=sorted_signal_types,
                signal_rule_version=result.signal_rule_version,
                evaluated_at=result.evaluated_at,
                history_start=result.history_start,
                history_end=result.history_end,
                horizon=horizon.horizon,
                raw_event_count=horizon.raw_event_count,
                deduplicated_event_count=horizon.deduplicated_event_count,
                hit_rate=horizon.hit_rate,
                mean_return=horizon.mean_return,
                median_return=horizon.median_return,
                max_loss=horizon.max_loss,
                drawdown=horizon.drawdown,
                held_above_entry_rate=horizon.held_above_entry_rate,
                confidence=horizon.confidence,
                earnings_exclusion_applied=result.earnings_exclusion_applied,
            )
            for horizon in result.horizons
        ]
        self._session.add_all(rows)

    def list_for_stock(self, stock_id: uuid.UUID) -> Sequence[BacktestResult]:
        rows = (
            self._session.execute(
                select(BacktestResultOrm).where(BacktestResultOrm.stock_id == stock_id)
            )
            .scalars()
            .all()
        )
        return _group_rows_into_results(rows)

    def add_episodes(self, episodes: Sequence[BacktestEpisode], analysis_run_id: uuid.UUID) -> None:
        self._session.add_all(
            BacktestEpisodeOrm(
                id=uuid.uuid4(),
                stock_id=episode.stock_id,
                analysis_run_id=analysis_run_id,
                signal_types=_signal_types_als_spalte(episode.signal_types),
                signal_rule_version=episode.signal_rule_version,
                evaluated_at=episode.evaluated_at,
                entry_at=episode.entry_at,
                entry_close=episode.entry_close,
                trigger_count=episode.trigger_count,
                last_trigger_at=episode.last_trigger_at,
                horizon=horizont.horizon,
                return_pct=horizont.return_pct,
                max_loss=horizont.max_loss,
                drawdown=horizont.drawdown,
                held_above_entry=horizont.held_above_entry,
            )
            for episode in episodes
            for horizont in episode.horizons
        )

    def list_episodes_for_stock(self, stock_id: uuid.UUID) -> Sequence[BacktestEpisode]:
        rows = (
            self._session.execute(
                select(BacktestEpisodeOrm)
                .where(BacktestEpisodeOrm.stock_id == stock_id)
                .order_by(
                    BacktestEpisodeOrm.evaluated_at.desc(),
                    BacktestEpisodeOrm.entry_at,
                    BacktestEpisodeOrm.horizon,
                )
            )
            .scalars()
            .all()
        )
        return _group_rows_into_episodes(rows)

    def latest_for_all_stocks(self) -> Mapping[uuid.UUID, Sequence[BacktestResult]]:
        juengste = (
            select(
                BacktestResultOrm.stock_id.label("stock_id"),
                func.max(BacktestResultOrm.evaluated_at).label("evaluated_at"),
            )
            .group_by(BacktestResultOrm.stock_id)
            .subquery()
        )
        rows = (
            self._session.execute(
                select(BacktestResultOrm).join(
                    juengste,
                    (BacktestResultOrm.stock_id == juengste.c.stock_id)
                    & (BacktestResultOrm.evaluated_at == juengste.c.evaluated_at),
                )
            )
            .scalars()
            .all()
        )
        je_aktie: dict[uuid.UUID, list[BacktestResult]] = defaultdict(list)
        for ergebnis in _group_rows_into_results(rows):
            je_aktie[ergebnis.stock_id].append(ergebnis)
        return dict(je_aktie)

    def latest_episode_evaluations(self) -> Mapping[uuid.UUID, datetime]:
        rows = self._session.execute(
            select(BacktestEpisodeOrm.stock_id, func.max(BacktestEpisodeOrm.evaluated_at)).group_by(
                BacktestEpisodeOrm.stock_id
            )
        ).tuples()
        return dict(rows.all())


def _signal_types_als_spalte(kombination: frozenset[SignalType]) -> list[str]:
    """Die gespeicherte Form einer Signalkombination: sortierte Werte."""
    return sorted(signal.value for signal in kombination)


def _signal_types_aus_spalte(werte: Sequence[str]) -> frozenset[SignalType]:
    return frozenset(SignalType(wert) for wert in werte)


def _group_rows_into_episodes(rows: Sequence[BacktestEpisodeOrm]) -> tuple[BacktestEpisode, ...]:
    """Fasst Zeilen (eine je Horizont) wieder zu einer Episode zusammen.

    Eine Episode ist innerhalb einer Auswertung durch ihre Einstiegskerze
    bestimmt -- der erste Trigger einer Episode kommt nur einmal vor. Die
    Zeilen kommen sortiert (Auswertung absteigend, Einstieg und Horizont
    aufsteigend); die Gruppen behalten diese Reihenfolge.
    """
    grouped: dict[tuple[datetime, datetime], list[BacktestEpisodeOrm]] = defaultdict(list)
    for row in rows:
        grouped[(row.evaluated_at, row.entry_at)].append(row)
    return tuple(
        BacktestEpisode(
            stock_id=group_rows[0].stock_id,
            signal_types=_signal_types_aus_spalte(group_rows[0].signal_types),
            signal_rule_version=group_rows[0].signal_rule_version,
            evaluated_at=evaluated_at,
            entry_at=entry_at,
            entry_close=group_rows[0].entry_close,
            trigger_count=group_rows[0].trigger_count,
            last_trigger_at=group_rows[0].last_trigger_at,
            horizons=tuple(
                EpisodeHorizonOutcome(
                    horizon=row.horizon,
                    return_pct=row.return_pct,
                    max_loss=row.max_loss,
                    drawdown=row.drawdown,
                    held_above_entry=row.held_above_entry,
                )
                for row in group_rows
            ),
        )
        for (evaluated_at, entry_at), group_rows in grouped.items()
    )


_VARIANTENFELDER = (
    "win_rate",
    "mean_profit",
    "median_profit",
    "total_profit",
    "worst_profit",
    "mean_return_on_capital",
)
"""Die Zahlen, die als Spalten stehen. Die Ausgangsverteilung nicht -- sie
geht als JSONB, weil sie im Ganzen gelesen und nie sortiert wird."""

_AUSGAENGE = (
    "expired_worthless",
    "assigned",
    "take_profits",
    "stops",
    "closed_at_expiration",
)


def _variante_als_spalten(kennzahlen: VariantMetrics | None, praefix: str) -> dict[str, Any]:
    """Eine Variante auf ihre Spalten verteilt.

    ``None`` heisst ``INSUFFICIENT_DATA``: Dann bleibt **jede** Spalte leer,
    auch die Ausgangsverteilung. Eine Verteilung ohne Kennzahlen sagte, es
    haette Trades gegeben, deren Ergebnis niemand ausweisen wollte.
    """
    if kennzahlen is None:
        return {f"{praefix}_{feld}": None for feld in (*_VARIANTENFELDER, "outcomes")}
    spalten: dict[str, Any] = {
        f"{praefix}_{feld}": getattr(kennzahlen, feld) for feld in _VARIANTENFELDER
    }
    spalten[f"{praefix}_outcomes"] = {
        ausgang: getattr(kennzahlen, ausgang) for ausgang in _AUSGAENGE
    }
    return spalten


def _variante_aus_spalten(
    row: OptionsBacktestResultOrm, praefix: str, trades: int
) -> VariantMetrics | None:
    verteilung = getattr(row, f"{praefix}_outcomes")
    if verteilung is None:
        return None
    werte = {feld: getattr(row, f"{praefix}_{feld}") for feld in _VARIANTENFELDER}
    return VariantMetrics(
        trades=trades,
        **werte,
        **{ausgang: verteilung[ausgang] for ausgang in _AUSGAENGE},
    )


def _bereich_aus_zeile(row: OptionsBacktestResultOrm) -> OptionsBacktestScope:
    return OptionsBacktestScope(
        measurement_id=row.measurement_id,
        measured_at=row.measured_at,
        signal_rule_version=row.signal_rule_version,
        stock_id=row.stock_id,
        stocks=row.stocks,
        history_start=row.history_start,
        history_end=row.history_end,
    )


def _ergebnis_aus_zeile(row: OptionsBacktestResultOrm) -> OptionsBacktestResult:
    return OptionsBacktestResult(
        signal_types=_signal_types_aus_spalte(row.signal_types),
        episodes=row.episodes,
        trades=row.trades,
        without_trade=row.without_trade,
        held=_variante_aus_spalten(row, "held", row.trades),
        managed=_variante_aus_spalten(row, "managed", row.trades),
        confidence=row.confidence,
        assumptions=MappingProxyType(dict(row.assumptions)),
    )


def _trade_aus_zeile(row: OptionsBacktestTradeOrm) -> OptionTrade:
    return OptionTrade(
        entry_index=row.entry_index,
        entry_date=row.entry_date,
        expiration=row.expiration,
        days_to_expiration=row.days_to_expiration,
        strike=row.strike,
        underlying_at_entry=row.underlying_at_entry,
        volatility=row.volatility,
        premium=row.premium,
        delta=row.delta,
        capital_at_risk=row.capital_at_risk,
        held_outcome=row.held_outcome,
        held_profit=row.held_profit,
        managed_outcome=row.managed_outcome,
        managed_profit=row.managed_profit,
        managed_exit_index=row.managed_exit_index,
        underlying_at_expiration=row.underlying_at_expiration,
    )


class SqlAlchemyOptionsBacktestResultRepository:
    """ADR 0058, Festlegung 9. Angehaengt, nie ueberschrieben."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self, scope: OptionsBacktestScope, results: Sequence[OptionsBacktestResult]
    ) -> None:
        self._session.add_all(
            OptionsBacktestResultOrm(
                id=uuid.uuid4(),
                measurement_id=scope.measurement_id,
                measured_at=scope.measured_at,
                stock_id=scope.stock_id,
                stocks=scope.stocks,
                signal_types=_signal_types_als_spalte(result.signal_types),
                signal_rule_version=scope.signal_rule_version,
                options_backtest_version=result.assumptions["version"],
                history_start=scope.history_start,
                history_end=scope.history_end,
                episodes=result.episodes,
                trades=result.trades,
                without_trade=result.without_trade,
                confidence=result.confidence,
                assumptions=dict(result.assumptions),
                **_variante_als_spalten(result.held, "held"),
                **_variante_als_spalten(result.managed, "managed"),
            )
            for result in results
        )

    def add_trades(
        self,
        scope: OptionsBacktestScope,
        trades: Mapping[frozenset[SignalType], Sequence[OptionTrade]],
    ) -> None:
        """Die Einzeltrades einer Aktie (Nachtrag zu Festlegung 9).

        ``scope.stock_id`` muss gesetzt sein: Ein Trade gehoert zu genau einer
        Aktie. Die Zeile ueber alle Aktien gibt es nur bei den Kennzahlen --
        und sie entsteht aus eben diesen Trades.
        """
        if scope.stock_id is None:
            raise ValueError(
                "Einzeltrades brauchen eine Aktie. Die Gesamtzeile gibt es nur "
                "bei den Kennzahlen."
            )
        stock_id = scope.stock_id
        self._session.add_all(
            OptionsBacktestTradeOrm(
                id=uuid.uuid4(),
                measurement_id=scope.measurement_id,
                stock_id=stock_id,
                signal_types=_signal_types_als_spalte(kombination),
                entry_index=trade.entry_index,
                entry_date=trade.entry_date,
                underlying_at_entry=trade.underlying_at_entry,
                strike=trade.strike,
                delta=trade.delta,
                volatility=trade.volatility,
                premium=trade.premium,
                capital_at_risk=trade.capital_at_risk,
                expiration=trade.expiration,
                days_to_expiration=trade.days_to_expiration,
                underlying_at_expiration=trade.underlying_at_expiration,
                held_outcome=trade.held_outcome,
                held_profit=trade.held_profit,
                managed_outcome=trade.managed_outcome,
                managed_profit=trade.managed_profit,
                managed_exit_index=trade.managed_exit_index,
            )
            for kombination, eintraege in trades.items()
            for trade in eintraege
        )

    def list_trades_for_stock(
        self, measurement_id: uuid.UUID, stock_id: uuid.UUID
    ) -> Sequence[tuple[frozenset[SignalType], OptionTrade]]:
        rows = (
            self._session.execute(
                select(OptionsBacktestTradeOrm)
                .where(
                    OptionsBacktestTradeOrm.measurement_id == measurement_id,
                    OptionsBacktestTradeOrm.stock_id == stock_id,
                )
                .order_by(OptionsBacktestTradeOrm.entry_index)
            )
            .scalars()
            .all()
        )
        return [
            (_signal_types_aus_spalte(row.signal_types), _trade_aus_zeile(row))
            for row in rows
        ]

    def list_measurements(
        self,
    ) -> Sequence[tuple[OptionsBacktestScope, Mapping[str, str]]]:
        """Die Messungen, juengste zuerst -- je Messung genau ein Eintrag.

        Geliefert wird der Bereich der **Gesamtzeile** (``stock_id IS NULL``)
        samt ihren Annahmen: Sie traegt die Zahl der Aktien, den vollen
        Zeitraum und den Volatilitaetsaufschlag, und genau das braucht eine
        Auswahlliste. Eine Messung ohne Gesamtzeile kann es nicht geben --
        der Messlauf schreibt sie immer.

        Die Annahmen kommen **mit**, nicht auf Nachfrage: Sie sind das
        einzige, was zwei Messungen desselben Tages unterscheidet, und sie je
        Messung einzeln nachzuladen waere eine Abfrage je Zeile.
        """
        rows = (
            self._session.execute(
                select(OptionsBacktestResultOrm)
                .where(OptionsBacktestResultOrm.stock_id.is_(None))
                .order_by(OptionsBacktestResultOrm.measured_at.desc())
            )
            .scalars()
            .all()
        )
        gesehen: set[uuid.UUID] = set()
        messungen: list[tuple[OptionsBacktestScope, Mapping[str, str]]] = []
        for row in rows:
            if row.measurement_id in gesehen:
                continue
            gesehen.add(row.measurement_id)
            messungen.append(
                (_bereich_aus_zeile(row), MappingProxyType(dict(row.assumptions)))
            )
        return messungen

    def get_measurement(
        self, measurement_id: uuid.UUID
    ) -> tuple[OptionsBacktestScope, Mapping[str, str]] | None:
        """Der Kopf **einer** Messung.

        Gezielt statt ueber ``list_measurements``: Sonst laedt jede Anfrage
        nach einer Aktie alle Gesamtzeilen der ganzen Tabelle, um eine
        herauszusuchen.
        """
        row = self._session.execute(
            select(OptionsBacktestResultOrm)
            .where(
                OptionsBacktestResultOrm.measurement_id == measurement_id,
                OptionsBacktestResultOrm.stock_id.is_(None),
            )
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        return _bereich_aus_zeile(row), MappingProxyType(dict(row.assumptions))

    def list_for_stock(
        self, measurement_id: uuid.UUID, stock_id: uuid.UUID
    ) -> Sequence[OptionsBacktestResult]:
        rows = (
            self._session.execute(
                select(OptionsBacktestResultOrm)
                .where(
                    OptionsBacktestResultOrm.measurement_id == measurement_id,
                    OptionsBacktestResultOrm.stock_id == stock_id,
                )
                .order_by(OptionsBacktestResultOrm.signal_types)
            )
            .scalars()
            .all()
        )
        return [_ergebnis_aus_zeile(row) for row in rows]

    def list_trades_for_measurement(
        self, measurement_id: uuid.UUID
    ) -> Mapping[uuid.UUID, Sequence[OptionTrade]]:
        """Alle Trades einer Messung, nach Aktie gebuendelt.

        Fuer die Gesamtuebersicht: Aus ihnen entsteht je Aktie die eine Zahl,
        die sich aus den Kennzahlen je Kombination nicht mitteln laesst.
        """
        rows = (
            self._session.execute(
                select(OptionsBacktestTradeOrm)
                .where(OptionsBacktestTradeOrm.measurement_id == measurement_id)
                .order_by(OptionsBacktestTradeOrm.entry_index)
            )
            .scalars()
            .all()
        )
        je_aktie: dict[uuid.UUID, list[OptionTrade]] = defaultdict(list)
        for row in rows:
            je_aktie[row.stock_id].append(_trade_aus_zeile(row))
        return je_aktie

    def latest_measurement_id(self) -> uuid.UUID | None:
        return self._session.execute(
            select(OptionsBacktestResultOrm.measurement_id)
            .order_by(OptionsBacktestResultOrm.measured_at.desc())
            .limit(1)
        ).scalar_one_or_none()

    def list_for_measurement(
        self, measurement_id: uuid.UUID
    ) -> Sequence[tuple[OptionsBacktestScope, OptionsBacktestResult]]:
        rows = (
            self._session.execute(
                select(OptionsBacktestResultOrm)
                .where(OptionsBacktestResultOrm.measurement_id == measurement_id)
                .order_by(
                    # Die Zeile ueber alle Aktien zuerst: Sie ist die Antwort
                    # auf die Frage, die der Lauf gestellt hat.
                    OptionsBacktestResultOrm.stock_id.is_(None).desc(),
                    OptionsBacktestResultOrm.signal_types,
                )
            )
            .scalars()
            .all()
        )
        return [(_bereich_aus_zeile(row), _ergebnis_aus_zeile(row)) for row in rows]

