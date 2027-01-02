"""Misst die Wende-Punkte an simulierten Put-Verkaeufen (ADR 0080).

Liest Kerzen, rechnet und liefert einen Bericht. Gespeichert wird nichts:
Der Messplan soll entscheiden, ob die Punkte ueberhaupt in das Verfahren
kommen, und bis dahin haben sie in der Datenbank nichts verloren.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import pairwise
from zoneinfo import ZoneInfo

from ai_trading_analyst.domain.analysis import MarketDataProvider, MarketDataProviderError
from ai_trading_analyst.domain.backtesting import (
    find_historical_decisions,
    group_into_episodes,
    is_decision_point,
)
from ai_trading_analyst.domain.backtesting.group_comparison import (
    GroupComparison,
    GroupMetrics,
    Verdict,
    compare_groups,
    group_metrics,
    judge,
    select_best,
    weighted_metrics,
)
from ai_trading_analyst.domain.backtesting.look_score import look_score
from ai_trading_analyst.domain.backtesting.market_context import (
    NO_CONTEXT,
    TREND_LENGTHS,
    ContextSeries,
    MarketContext,
    VolatilityIndex,
    VolatilityIndexReading,
)
from ai_trading_analyst.domain.backtesting.options_trade import (
    OptionsBacktestParameters,
    OptionTrade,
    simulate_put_sale,
)
from ai_trading_analyst.domain.screening import CandidateRuleParameters, CandleSeries
from ai_trading_analyst.domain.technical.snapshot import average_true_range
from ai_trading_analyst.domain.technical.turning_points import (
    ATR_LENGTH,
    TurningPoints,
    turning_points_at,
)

MARKET_SYMBOL = "SPY"
"""Der S&P 500 im Bestand -- nie eine Aktie der Auswertung."""

FRESH_UNTIL = date(2026, 4, 1)
"""Ab hier sind die Schwellen abgelesen. Es zaehlt nur, was vorher verfiel."""

MANY_POINTS = 3
JUMP_LIMIT = 0.30
"""Ab diesem Kurssprung zwischen zwei Kerzen steht die Stelle im Bericht."""

DECIDING_PARAMETERS = OptionsBacktestParameters()
"""Die Annahmen, unter denen der Messplan entscheidet. Jeder Lauf mit anderen
ist eine Gegenprobe (ADR 0058, Festlegung 2: das Ergebnis gehoert als Band
gelesen)."""

EXCEPTIONAL = 0.90
QUIET = 0.10
HOT_MARKET = 0.60
SOLD_OUT_MARKET = 0.30
HIGH_VIX = 20.0
PER_DAY = 3
PER_WEEK = 2

_KERZEN_JE_TAG = 2
_FESTE_LAUFZEIT_KERZEN = 25 * _KERZEN_JE_TAG


@dataclass(frozen=True, slots=True)
class PutObservation:
    """Ein Entscheidungspunkt mit seiner Lage und dem simulierten Verkauf."""

    symbol: str
    trade: OptionTrade
    turning_points: TurningPoints | None
    look: float | None
    qualifies: bool
    """Die Kandidatenregel ist erfuellt."""
    first_of_episode: bool
    above_strike_after_fixed_term: bool | None
    """Schlusskurs nach 25 Handelstagen ueber demselben Strike. Die Gegenprobe
    zum Monatsverfall: Dort enden alle Trades eines Monats am selben Freitag,
    und dessen Kurs praegt sie gemeinsam."""
    stock: MarketContext
    market: MarketContext
    vix: VolatilityIndexReading | None
    """Schlussstand des letzten Handelstags vor dem Einstieg."""

    @property
    def many_points(self) -> bool | None:
        if self.turning_points is None:
            return None
        return self.turning_points.points >= MANY_POINTS


@dataclass(frozen=True, slots=True)
class PriceJump:
    """Ein auffaelliger Kurssprung -- Kurssturz oder unbereinigter Split."""

    symbol: str
    day: date
    before: float
    after: float


@dataclass(frozen=True, slots=True)
class NamedComparison:
    label: str
    label_a: str
    label_b: str
    comparison: GroupComparison | None
    fixed_term: tuple[float, float] | None
    """Anteil ueber dem Strike nach fester Laufzeit, Gruppe A und B."""


@dataclass(frozen=True, slots=True)
class NamedMetrics:
    label: str
    metrics: GroupMetrics | None


@dataclass(frozen=True, slots=True)
class PeriodReport:
    """Alle Vergleiche fuer einen Zeitraum."""

    main: tuple[NamedComparison, ...]
    side: tuple[NamedComparison, ...]
    by_points: tuple[NamedMetrics, ...]
    selection: tuple[NamedMetrics, ...]


@dataclass(frozen=True, slots=True)
class Evaluation:
    """Das Ergebnis des Messplans fuer eine Menge von Beobachtungen."""

    fresh: PeriodReport
    """Verfall vor dem Ablesezeitraum -- nur hieran wird entschieden."""
    known: PeriodReport
    """Der Zeitraum, an dem die Schwellen abgelesen sind."""
    verdicts: Mapping[str, Verdict | None]
    """Je Hauptfrage, aus ``fresh``. ``None``, wenn eine Gruppe leer ist."""


@dataclass(frozen=True, slots=True)
class PutMeasurement:
    observations: tuple[PutObservation, ...]
    evaluation: Evaluation
    options_params: OptionsBacktestParameters
    stocks: int
    excluded: tuple[str, ...]
    failed: Mapping[str, str]
    """Nicht auswertbare Reihen mit Grund."""
    without_trade: int
    """Entscheidungspunkte ohne simulierten Trade: kein Verfall im Fenster, zu
    wenig Historie, oder die Reihe endet deutlich vor dem Verfall."""
    market_available: bool
    vix_available: bool
    jumps: tuple[PriceJump, ...]

    @property
    def decides(self) -> bool:
        return self.options_params == DECIDING_PARAMETERS


class MeasurePutsUseCase:
    def __init__(
        self,
        provider: MarketDataProvider,
        rule: CandidateRuleParameters,
        options_params: OptionsBacktestParameters,
        exchange_timezone: ZoneInfo,
        vix: VolatilityIndex | None = None,
    ) -> None:
        self._provider = provider
        self._rule = rule
        self._options = options_params
        self._zeitzone = exchange_timezone
        self._vix = vix

    def execute(
        self,
        excluded: frozenset[str] = frozenset(),
        on_progress: Callable[[str, int], None] | None = None,
    ) -> PutMeasurement:
        aktien = {stock.symbol: stock for stock in self._provider.list_stocks()}
        fehler: dict[str, str] = {}
        spruenge: list[PriceJump] = []

        def lade(symbol: str) -> CandleSeries | None:
            if symbol not in aktien or symbol in excluded:
                return None
            try:
                series = self._provider.get_candle_series(aktien[symbol])
            except MarketDataProviderError as error:
                fehler[symbol] = str(error)
                return None
            spruenge.extend(self._jumps(symbol, series))
            return series

        # Auch der Markt geht diesen Weg: Eine lueckenhafte Marktreihe kostet
        # die Nebenfragen, nicht den ganzen Lauf.
        marktreihe = lade(MARKET_SYMBOL)
        markt = ContextSeries(marktreihe, self._zeitzone) if marktreihe is not None else None

        beobachtungen: list[PutObservation] = []
        ohne_trade = ausgewertet = 0
        for symbol in aktien:
            series = lade(symbol) if symbol != MARKET_SYMBOL else None
            if series is None:
                continue
            eigene, fehlend = self._observe(symbol, series, markt)
            beobachtungen.extend(eigene)
            ohne_trade += fehlend
            ausgewertet += 1
            if on_progress is not None:
                on_progress(symbol, len(eigene))

        return PutMeasurement(
            observations=tuple(beobachtungen),
            evaluation=evaluate(beobachtungen),
            options_params=self._options,
            stocks=ausgewertet,
            excluded=tuple(sorted(excluded & aktien.keys())),
            failed=fehler,
            without_trade=ohne_trade,
            market_available=markt is not None,
            vix_available=self._vix is not None,
            jumps=tuple(spruenge),
        )

    def _observe(
        self, symbol: str, series: CandleSeries, markt: ContextSeries | None
    ) -> tuple[list[PutObservation], int]:
        entscheidungen = find_historical_decisions(series, self._rule)
        treffer = {entscheidung.index for entscheidung in entscheidungen}
        erste = {episode[0].index for episode in group_into_episodes(entscheidungen)}
        atr = average_true_range(series.candles, ATR_LENGTH)
        eigener_kontext = ContextSeries(series, self._zeitzone)

        beobachtungen: list[PutObservation] = []
        ohne_trade = 0
        # Erst ab dem Einschwingen der Regel: Vorher kann es keinen Kandidaten
        # geben, und die Vergleichsgruppe stuende auf anderen Tagen.
        for index in range(self._rule.warmup_candles, len(series)):
            if not is_decision_point(series, index):
                continue
            trade = self._simulate(series, index)
            if trade is None:
                ohne_trade += 1
                continue
            punkte = turning_points_at(series, atr, index)
            beobachtungen.append(
                PutObservation(
                    symbol=symbol,
                    trade=trade,
                    turning_points=punkte,
                    look=look_score(series, atr, index, punkte) if punkte else None,
                    qualifies=index in treffer,
                    first_of_episode=index in erste,
                    above_strike_after_fixed_term=_above_after_fixed_term(series, index, trade),
                    stock=eigener_kontext.at(index),
                    market=markt.at_candle_of(series, index) if markt else NO_CONTEXT,
                    vix=self._vix_before(series, index),
                )
            )
        return beobachtungen, ohne_trade

    def _vix_before(self, series: CandleSeries, index: int) -> VolatilityIndexReading | None:
        """Entschieden wird an der ersten Tageskerze, die Kerze davor gehoert
        also zum letzten Handelstag. Nennen Aktie und VIX verschiedene Vortage,
        fehlt in einer der beiden Reihen ein Tag, und der Stand ist unbekannt."""
        if self._vix is None:
            return None
        einstieg, vortag = (
            series.candle(i).timestamp.astimezone(self._zeitzone).date()
            for i in (index, index - 1)
        )
        stand = self._vix.before(einstieg)
        return stand if stand is not None and stand.day == vortag else None

    def _simulate(self, series: CandleSeries, index: int) -> OptionTrade | None:
        """Der Put-Verkauf auf dem Ausschnitt, den er braucht.

        ``simulate_put_sale`` geht die ganze Reihe durch. Bei jedem
        Entscheidungspunkt aus fuenf Jahren waere das quadratisch; der
        Ausschnitt deckt Volatilitaetsfenster und laengste Laufzeit ab und
        liefert denselben Trade.
        """
        vorlauf = _KERZEN_JE_TAG * (self._options.volatility_window + 1)
        nachlauf = _KERZEN_JE_TAG * (self._options.max_days_to_expiration + 1)
        beginn = max(0, index - vorlauf)
        ende = index + nachlauf
        trade = simulate_put_sale(
            CandleSeries(series.candles[beginn:ende], series.indicators[beginn:ende]),
            index - beginn,
            self._options,
            exchange_timezone=self._zeitzone,
        )
        if trade is None:
            return None
        return replace(
            trade, entry_index=index, managed_exit_index=trade.managed_exit_index + beginn
        )

    def _jumps(self, symbol: str, series: CandleSeries) -> list[PriceJump]:
        spruenge = []
        for vorher, nachher in pairwise(series.candles):
            # Schluss gegen Schluss: So faellt auch ein Bruch auf, der wie bei
            # APH mitten in einer Kerze liegt.
            if abs(nachher.close / vorher.close - 1.0) > JUMP_LIMIT:
                spruenge.append(
                    PriceJump(
                        symbol=symbol,
                        day=nachher.timestamp.astimezone(self._zeitzone).date(),
                        before=vorher.close,
                        after=nachher.close,
                    )
                )
        return spruenge


def evaluate(beobachtungen: Sequence[PutObservation]) -> Evaluation:
    """Wendet den Messplan an. Reine Rechnung, ohne Kurse und Anbieter."""
    breite = market_breadth(beobachtungen)
    neu = _period_report([b for b in beobachtungen if b.trade.expiration < FRESH_UNTIL], breite)
    return Evaluation(
        fresh=neu,
        known=_period_report(
            [b for b in beobachtungen if b.trade.expiration >= FRESH_UNTIL], breite
        ),
        verdicts={
            frage.label: judge(frage.comparison) if frage.comparison else None
            for frage in neu.main
        },
    )


def market_breadth(beobachtungen: Sequence[PutObservation]) -> dict[date, float]:
    """Je Tag der Anteil der Aktien ueber ihrem kurzfristigen Durchschnitt.

    Aus **allen** Entscheidungspunkten, nicht nur den Kandidaten: Die
    Kandidatenregel verlangt einen Kurs ueber dem EMA 20, und unter
    Kandidaten allein waere der Markt immer breit.
    """
    je_tag: dict[date, list[bool]] = defaultdict(list)
    for beobachtung in beobachtungen:
        darueber = beobachtung.stock.above_average[0]
        if darueber is not None:
            je_tag[beobachtung.trade.entry_date].append(darueber)
    return {tag: sum(werte) / len(werte) for tag, werte in je_tag.items()}


def _period_report(
    beobachtungen: Sequence[PutObservation], breite: Mapping[date, float]
) -> PeriodReport:
    kandidaten = [b for b in beobachtungen if b.first_of_episode]
    return PeriodReport(
        main=(
            _compare(
                "H1", "starker Rueckgang", "kein starker Rueckgang", beobachtungen,
                lambda b: b.turning_points.strong_decline if b.turning_points else None,
            ),
            _compare(
                "H2", "Kandidaten mit 3-5 Punkten", "Kandidaten mit 0-2 Punkten", kandidaten,
                lambda b: b.many_points,
            ),
            _compare(
                "H3", "3-5 Punkte, Regel erfuellt", "3-5 Punkte, Regel nicht erfuellt",
                [b for b in beobachtungen if b.many_points], lambda b: b.qualifies,
            ),
        ),
        side=tuple(_side_questions(kandidaten, breite)),
        by_points=(
            _metrics("alle Aktien, jeder Tag", beobachtungen),
            _metrics("alle Kandidaten", kandidaten),
            *(
                _metrics(
                    f"Kandidaten mit {punkte} Punkten",
                    [
                        b
                        for b in kandidaten
                        if b.turning_points is not None and b.turning_points.points == punkte
                    ],
                )
                for punkte in range(6)
            ),
        ),
        selection=tuple(_selections(kandidaten)),
    )


def _compare(
    label: str,
    label_a: str,
    label_b: str,
    beobachtungen: Sequence[PutObservation],
    in_a: Callable[[PutObservation], bool | None],
) -> NamedComparison:
    """``None`` aus ``in_a`` heisst: unbekannt, zaehlt in keiner Gruppe."""
    a: list[PutObservation] = []
    b: list[PutObservation] = []
    for beobachtung in beobachtungen:
        zuordnung = in_a(beobachtung)
        if zuordnung is not None:
            (a if zuordnung else b).append(beobachtung)
    fest_a, fest_b = _fixed_term_share(a), _fixed_term_share(b)
    return NamedComparison(
        label,
        label_a,
        label_b,
        compare_groups([x.trade for x in a], [x.trade for x in b]),
        None if fest_a is None or fest_b is None else (fest_a, fest_b),
    )


def _above_after_fixed_term(
    series: CandleSeries, index: int, trade: OptionTrade
) -> bool | None:
    ziel = index + _FESTE_LAUFZEIT_KERZEN
    return series.candle(ziel).close >= trade.strike if series.has_index(ziel) else None


def _fixed_term_share(beobachtungen: Sequence[PutObservation]) -> float | None:
    bekannt = [
        b.above_strike_after_fixed_term
        for b in beobachtungen
        if b.above_strike_after_fixed_term is not None
    ]
    return sum(bekannt) / len(bekannt) if bekannt else None


def _metrics(label: str, beobachtungen: Sequence[PutObservation]) -> NamedMetrics:
    return NamedMetrics(label, group_metrics([b.trade for b in beobachtungen]))


type _Kontext = Callable[[PutObservation], MarketContext]

_SCHWANKUNGSGRENZEN = (("aussergewoehnlich hoch", EXCEPTIONAL), ("nicht zu ruhig", QUIET))


def _side_questions(
    kandidaten: Sequence[PutObservation], breite: Mapping[date, float]
) -> list[NamedComparison]:
    fragen = [
        _compare(
            f"Marktbreite {name}",
            f"ab {grenze:.0%}",
            "darunter",
            kandidaten,
            _breite_ab(breite, grenze),
        )
        for name, grenze in (("hoch", HOT_MARKET), ("nicht ausverkauft", SOLD_OUT_MARKET))
    ]
    fragen.append(
        _compare(
            "Aktie: Trendkombination",
            "Ruecksetzer im Aufwaertstrend",
            "Wende im Abwaertstrend",
            kandidaten,
            _ruecksetzer_statt_wende,
        )
    )
    bereiche: tuple[tuple[str, _Kontext], ...] = (
        ("Aktie", lambda b: b.stock),
        ("S&P 500", lambda b: b.market),
    )
    for name, kontext in bereiche:
        fragen.extend(
            _compare(
                f"{name}: Trend {laenge // _KERZEN_JE_TAG} Tage",
                "darueber",
                "darunter",
                kandidaten,
                _ueber_durchschnitt(kontext, stelle),
            )
            for stelle, laenge in enumerate(TREND_LENGTHS)
        )
        fragen.extend(
            _compare(
                f"{name}: Schwankung {art}",
                f"ab {grenze:.0%}-Rang",
                "darunter",
                kandidaten,
                _schwankung_ab(kontext, grenze),
            )
            for art, grenze in _SCHWANKUNGSGRENZEN
        )
    fragen.extend(
        _compare(
            f"VIX: {art}",
            f"ab {grenze:.0%}-Rang",
            "darunter",
            kandidaten,
            _vix_rang_ab(grenze),
        )
        for art, grenze in _SCHWANKUNGSGRENZEN
    )
    fragen.append(
        _compare(
            "VIX: Stand",
            f"ab {HIGH_VIX:.0f}",
            "darunter",
            kandidaten,
            lambda b: None if b.vix is None else b.vix.level >= HIGH_VIX,
        )
    )
    return fragen


def _vix_rang_ab(grenze: float) -> Callable[[PutObservation], bool | None]:
    def zuordnung(beobachtung: PutObservation) -> bool | None:
        if beobachtung.vix is None or beobachtung.vix.percentile is None:
            return None
        return beobachtung.vix.percentile >= grenze

    return zuordnung


def _ueber_durchschnitt(
    kontext: _Kontext, stelle: int
) -> Callable[[PutObservation], bool | None]:
    return lambda beobachtung: kontext(beobachtung).above_average[stelle]


def _breite_ab(
    breite: Mapping[date, float], grenze: float
) -> Callable[[PutObservation], bool | None]:
    def zuordnung(beobachtung: PutObservation) -> bool | None:
        anteil = breite.get(beobachtung.trade.entry_date)
        return None if anteil is None else anteil >= grenze

    return zuordnung


def _ruecksetzer_statt_wende(beobachtung: PutObservation) -> bool | None:
    """Wahr bei kurz unten und lang oben, falsch beim Gegenteil. Zeigen beide
    Trends in dieselbe Richtung, gehoert der Punkt in keine der Gruppen."""
    kurz, _, lang = beobachtung.stock.above_average
    if kurz is None or lang is None or kurz == lang:
        return None
    return lang


def _schwankung_ab(
    kontext: _Kontext, grenze: float
) -> Callable[[PutObservation], bool | None]:
    def zuordnung(beobachtung: PutObservation) -> bool | None:
        rang = kontext(beobachtung).volatility_percentile
        return None if rang is None else rang >= grenze

    return zuordnung


def _selections(kandidaten: Sequence[PutObservation]) -> list[NamedMetrics]:
    """Was uebrig bliebe, saehe man nur die Besten an.

    Zufall heisst: Alle sind gleichrangig, also zaehlt jeder anteilig -- der
    Erwartungswert einer Ziehung, ohne zu ziehen.
    """
    waehlbar = [b for b in kandidaten if b.turning_points is not None and b.look is not None]
    reihungen: tuple[tuple[str, Callable[[PutObservation], float]], ...] = (
        ("nach Punkten", lambda b: float(b.turning_points.points) if b.turning_points else 0.0),
        ("nach Blickformel", lambda b: b.look or 0.0),
        ("zufaellig", lambda _: 0.0),
    )
    zeitraeume: tuple[tuple[str, int, Callable[[PutObservation], Hashable]], ...] = (
        (f"{PER_DAY} je Tag", PER_DAY, lambda b: b.trade.entry_date),
        (f"{PER_WEEK} je Woche", PER_WEEK, lambda b: b.trade.entry_date.isocalendar()[:2]),
    )
    auswahlen: list[NamedMetrics] = []
    for zeitraum, anzahl, schluessel in zeitraeume:
        gruppen: dict[Hashable, list[PutObservation]] = defaultdict(list)
        for beobachtung in waehlbar:
            gruppen[schluessel(beobachtung)].append(beobachtung)
        for reihung, wert in reihungen:
            gewaehlt = [
                (gewicht, beobachtung.trade)
                for gruppe in gruppen.values()
                for gewicht, beobachtung in select_best(gruppe, wert, anzahl)
            ]
            auswahlen.append(NamedMetrics(f"{zeitraum} {reihung}", weighted_metrics(gewaehlt)))
    return auswahlen
