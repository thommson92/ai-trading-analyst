"""Deterministischer Signalkern (Gate G1, Sprint 1A).

Oeffentliche Schnittstelle des Screener-Domainkerns. Fachliche Grundlage ist
ausschliesslich ``docs/requirements/g1-pruefvorlage.md``.
"""

from .bar_comparison import BarComparison, CloseDeviation, compare_closes
from .candidate import CandidateRuleParameters, evaluate_candidate, qualifies
from .candle_aggregation import (
    AggregationResult,
    CandleAggregationError,
    IncompleteCandle,
    IncompleteReason,
    IntradayBar,
    SessionParameters,
    aggregate_intraday_bars,
)
from .indicators import (
    IndicatorParameters,
    UnsupportedSmoothingMethodError,
    compute_indicator_values,
    exponential_moving_average,
    relative_strength_index,
    simple_moving_average,
    wilder_moving_average,
)
from .signals import (
    ema5_ema20_cross,
    no_recent_ema_downcross,
    price_ema20_breakout,
    rsi_cross,
    rsi_oversold,
)
from .values import (
    CONFIRMATION_SIGNALS,
    CROSSING_SIGNALS,
    SIGNAL_RULE_VERSION,
    Candle,
    CandleSeries,
    DataIncompleteError,
    IndicatorValues,
    ScreeningResult,
    ScreeningStatus,
    SignalEvent,
    SignalType,
)

__all__ = [
    "CONFIRMATION_SIGNALS",
    "CROSSING_SIGNALS",
    "SIGNAL_RULE_VERSION",
    "AggregationResult",
    "BarComparison",
    "CandidateRuleParameters",
    "Candle",
    "CandleAggregationError",
    "CandleSeries",
    "CloseDeviation",
    "DataIncompleteError",
    "IncompleteCandle",
    "IncompleteReason",
    "IndicatorParameters",
    "IndicatorValues",
    "IntradayBar",
    "ScreeningResult",
    "ScreeningStatus",
    "SessionParameters",
    "SignalEvent",
    "SignalType",
    "UnsupportedSmoothingMethodError",
    "aggregate_intraday_bars",
    "compare_closes",
    "compute_indicator_values",
    "ema5_ema20_cross",
    "evaluate_candidate",
    "exponential_moving_average",
    "no_recent_ema_downcross",
    "price_ema20_breakout",
    "qualifies",
    "relative_strength_index",
    "rsi_cross",
    "rsi_oversold",
    "simple_moving_average",
    "wilder_moving_average",
]
