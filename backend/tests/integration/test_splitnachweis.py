"""Ein Aktiensplit von Anfang bis Ende -- gegen echtes PostgreSQL (ADR 0075).

Nachgestellt ist der Fall Amphenol: 2:1, bereinigt gehandelt ab dem
2026-09-03. Ersetzt ist nur die TWS, und zwar durch ein Doppel, das tut, was
IBKR tut: Es bereinigt **zum Abrufzeitpunkt**.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from ai_trading_analyst import cli
from ai_trading_analyst.application.backfill_history import BackfillHistoryUseCase, SymbolBackfill
from ai_trading_analyst.application.refetch_bars import RefetchBarsUseCase
from ai_trading_analyst.application.verify_bars import VerifyBarsUseCase
from ai_trading_analyst.cli import main
from ai_trading_analyst.domain.analysis import ContractSpec, MarketDataProviderError
from ai_trading_analyst.domain.screening import IntradayBar
from ai_trading_analyst.infrastructure.persistence.orm import ProcessingErrorOrm
from ai_trading_analyst.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

NEW_YORK = ZoneInfo("America/New_York")
APH = ContractSpec(symbol="APH", primary_exchange="NYSE")
SPLIT_AB = date(2026, 9, 3)
ERSTER_TAG = date(2026, 6, 1)

UowFactory = Callable[[], SqlAlchemyUnitOfWork]


def new_york(tag: date, stunde: int, minute: int = 0) -> datetime:
    return datetime.combine(tag, time(stunde, minute), tzinfo=NEW_YORK)


def handelstage(bis: date) -> Iterator[date]:
    tag = ERSTER_TAG
    while tag <= bis:
        if tag.weekday() < 5:
            yield tag
        tag += timedelta(days=1)


class SplittendeTws:
    """Liefert jede Reihe auf dem Niveau, das am Abrufzeitpunkt gilt."""

    def __init__(self, jetzt: datetime, scheitert: bool = False) -> None:
        self.jetzt = jetzt
        self.scheitert = scheitert

    def _bars(self, bis: datetime, tage: int | None) -> Sequence[IntradayBar]:
        if self.scheitert:
            raise MarketDataProviderError("Verbindung zur TWS verloren")
        gewaehlt = list(handelstage(bis.astimezone(NEW_YORK).date()))
        if tage is not None:
            gewaehlt = gewaehlt[-tage:]
        neu_bereinigt = self.jetzt.astimezone(NEW_YORK).date() >= SPLIT_AB
        bars = []
        for tag in gewaehlt:
            for index in range(26):
                start = new_york(tag, 9, 30) + timedelta(minutes=15 * index)
                if start + timedelta(minutes=15) > min(bis, self.jetzt):
                    continue
                # Vor dem Stichtag um 160, danach um 80 -- ausser IBKR
                # rechnet die Zeit davor bereits auf das neue Niveau um.
                kurs = 80.0 + (tag - ERSTER_TAG).days / 100 + index / 100
                if tag < SPLIT_AB and not neu_bereinigt:
                    kurs *= 2
                bars.append(
                    IntradayBar(
                        start=start, open=kurs, high=kurs, low=kurs, close=kurs, volume=1_000.0
                    )
                )
        return bars

    def fetch_intraday_bars(
        self, contract: ContractSpec, days: int | None = None
    ) -> Sequence[IntradayBar]:
        return self._bars(self.jetzt, days)

    def fetch_window(
        self, contract: ContractSpec, end: datetime | None, days: int
    ) -> Sequence[IntradayBar]:
        return self._bars(end or self.jetzt, days)

    @contextmanager
    def abbruchsignal(self, soll_abbrechen: Callable[[], bool] | None) -> Iterator[None]:
        yield

    def close(self) -> None:
        pass


def tageslauf(uow_factory: UowFactory, tag: date) -> SymbolBackfill:
    """Der Backfill, wie er an diesem Tag um 13:01 New Yorker Zeit lief."""
    jetzt = new_york(tag, 13, 1)
    bericht = BackfillHistoryUseCase(
        SplittendeTws(jetzt), uow_factory, now=lambda: jetzt
    ).execute((APH,))
    return bericht.results[0]


def bestand(uow_factory: UowFactory) -> Sequence[IntradayBar]:
    with uow_factory() as uow:
        return uow.intraday_bars.list_for("APH")


def beschaedige_wie_vor_adr_0075(uow_factory: UowFactory) -> None:
    """Der alte Backfill: anhaengen, was fehlt, ohne zu vergleichen.

    Bis zum 11. September, damit der Bruch ausserhalb der taeglichen
    Ueberlappung liegt -- so wie im Bestand auf dem Server.
    """
    for tag in (date(2026, 9, 2), date(2026, 9, 3), date(2026, 9, 11)):
        with uow_factory() as uow:
            uow.intraday_bars.add_all(
                "APH", SplittendeTws(new_york(tag, 13, 1)).fetch_intraday_bars(APH)
            )
            uow.commit()


def groesster_sprung(bars: Sequence[IntradayBar]) -> float:
    return max(a.close / b.close for a, b in pairwise(bars))


class TestLebenszyklus:
    def test_vom_split_bis_zur_reparatur(self, uow_factory: UowFactory) -> None:
        assert not tageslauf(uow_factory, date(2026, 9, 1)).failed
        assert not tageslauf(uow_factory, date(2026, 9, 2)).failed
        vor_dem_split = bestand(uow_factory)

        # Der erste Handelstag auf neuem Niveau -- und der naechste: Von
        # selbst loest sich das nicht.
        for tag in (date(2026, 9, 3), date(2026, 9, 4)):
            ergebnis = tageslauf(uow_factory, tag)
            assert ergebnis.blocked
            assert "2.0000 bis 2.0000" in (ergebnis.error or "")
            assert bestand(uow_factory) == vor_dem_split

        jetzt = new_york(date(2026, 9, 4), 18)
        (ersetzt,) = RefetchBarsUseCase(
            SplittendeTws(jetzt), uow_factory, target_years=1, now=lambda: jetzt
        ).execute((APH,))
        assert not ersetzt.failed
        assert groesster_sprung(bestand(uow_factory)) < 1.01

        assert not tageslauf(uow_factory, date(2026, 9, 7)).failed

    def test_die_alte_reihe_traegt_den_bruch_vom_2_september(
        self, uow_factory: UowFactory
    ) -> None:
        """Gegenprobe: So ist der Schaden entstanden, mitten am Handelstag."""
        beschaedige_wie_vor_adr_0075(uow_factory)

        bars = bestand(uow_factory)
        bruch = next(b for a, b in pairwise(bars) if a.close / b.close > 1.5)
        assert bruch.start == new_york(date(2026, 9, 2), 13)

    def test_eine_beschaedigte_altreihe_findet_nur_verify_bars(
        self, uow_factory: UowFactory
    ) -> None:
        beschaedige_wie_vor_adr_0075(uow_factory)

        assert not tageslauf(uow_factory, date(2026, 9, 14)).failed

        jetzt = new_york(date(2026, 9, 14), 18)
        pruefung = VerifyBarsUseCase(SplittendeTws(jetzt), uow_factory)
        (vorher,) = pruefung.execute((APH,))
        assert vorher.comparison is not None
        assert vorher.comparison.deviations[-1].start == new_york(date(2026, 9, 2), 12, 45)

        RefetchBarsUseCase(
            SplittendeTws(jetzt), uow_factory, target_years=1, now=lambda: jetzt
        ).execute((APH,))
        (nachher,) = pruefung.execute((APH,))
        assert nachher.comparison is not None
        assert nachher.comparison.common > 0
        assert not nachher.deviates


class TestErsetzenInDerDatenbank:
    def test_ohne_commit_bleibt_die_alte_reihe(self, uow_factory: UowFactory) -> None:
        tageslauf(uow_factory, date(2026, 9, 2))
        vorher = bestand(uow_factory)

        with uow_factory() as uow:
            uow.intraday_bars.replace_all("APH", vorher[:1])

        assert bestand(uow_factory) == vorher

    def test_andere_aktien_bleiben_unberuehrt(self, uow_factory: UowFactory) -> None:
        tageslauf(uow_factory, date(2026, 9, 2))
        reihe = bestand(uow_factory)
        with uow_factory() as uow:
            uow.intraday_bars.add_all("MSFT", reihe[:3])
            assert uow.intraday_bars.replace_all("APH", reihe[:5]) == 5
            uow.commit()

        with uow_factory() as uow:
            assert len(uow.intraday_bars.list_for("APH")) == 5
            assert len(uow.intraday_bars.list_for("MSFT")) == 3

    def test_list_since_schliesst_den_beginn_ein(self, uow_factory: UowFactory) -> None:
        tageslauf(uow_factory, date(2026, 9, 2))
        reihe = bestand(uow_factory)

        with uow_factory() as uow:
            assert uow.intraday_bars.list_since("APH", reihe[-3].start) == reihe[-3:]


AUSGELIEFERT = Path(__file__).parents[3] / "config" / "default.yaml"


class MitschreibenderKanal:
    def __init__(self) -> None:
        self.gesendet: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> None:
        self.gesendet.append((subject, body))


class TestKommandos:
    @pytest.fixture
    def config(
        self, tmp_path: Path, database_url: str, engine: Engine, monkeypatch: pytest.MonkeyPatch
    ) -> str:
        monkeypatch.setenv("ATA_DATABASE_URL", database_url)
        (tmp_path / "config").mkdir()
        (tmp_path / "watchlists").mkdir()
        (tmp_path / "watchlists" / "w.txt").write_text("NYSE:APH,NASDAQ:MSFT", encoding="utf-8")
        pfad = tmp_path / "config" / "default.yaml"
        # Die ausgelieferte Konfiguration, nur ohne Wartezeit und mit einer
        # eigenen Watchlist: Der Tageslauf braucht sie vollstaendig.
        inhalt = yaml.safe_load(AUSGELIEFERT.read_text(encoding="utf-8"))
        inhalt["market_data"]["source"] = "stored"
        inhalt["market_data"]["ibkr"]["watchlist_directory"] = "watchlists"
        inhalt["market_data"]["ibkr"]["minimum_request_interval_seconds"] = 0
        pfad.write_text(yaml.safe_dump(inhalt), encoding="utf-8")
        return str(pfad)

    @pytest.fixture
    def tws(self, monkeypatch: pytest.MonkeyPatch) -> SplittendeTws:
        doppel = SplittendeTws(new_york(date(2026, 9, 14), 18))
        monkeypatch.setattr(cli, "build_ibkr_bar_source", lambda config: doppel)
        return doppel

    def test_verify_refetch_verify(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Die Abfolge aus der Betriebsanleitung."""
        beschaedige_wie_vor_adr_0075(uow_factory)
        verify = ["--config", config, "verify-bars", "--provider", "ibkr", "--symbols", "aph"]
        refetch = ["--config", config, "refetch-bars", "--provider", "ibkr", "--symbols", "APH"]

        assert main(verify) == 1
        assert "ABWEICHUNG" in capsys.readouterr().out

        # Fuenf Jahre gibt das Doppel nicht her -- wie bei einer jungen
        # Notierung genuegt, dass die neue Reihe die alte abdeckt.
        assert main(refetch) == 0
        assert "ersetzt" in capsys.readouterr().out

        assert main(verify) == 0
        assert "ok" in capsys.readouterr().out

    def test_ein_abriss_ergibt_rueckgabewert_1_und_aendert_nichts(
        self, config: str, tws: SplittendeTws, uow_factory: UowFactory
    ) -> None:
        beschaedige_wie_vor_adr_0075(uow_factory)
        vorher = bestand(uow_factory)
        tws.scheitert = True

        assert (
            main(["--config", config, "refetch-bars", "--provider", "ibkr", "--symbols", "APH"])
            == 1
        )
        assert bestand(uow_factory) == vorher

    @pytest.mark.parametrize("kommando", ["verify-bars", "refetch-bars"])
    def test_unbekannte_symbole_werden_abgelehnt(
        self,
        config: str,
        tws: SplittendeTws,
        kommando: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Ein Tippfehler darf keine fremde Reihe anlegen."""
        argumente = ["--config", config, kommando, "--provider", "ibkr", "--symbols"]

        assert main([*argumente, "APH,AHP"]) == 2
        assert "Nicht in der Watchlist: AHP" in capsys.readouterr().err
        assert main([*argumente, " , "]) == 2

    @pytest.mark.parametrize("kommando", ["verify-bars", "refetch-bars"])
    def test_ohne_tws_anbieter_wird_nichts_versucht(
        self, config: str, kommando: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert main(["--config", config, kommando, "--symbols", "APH"]) == 2
        assert "--provider ibkr" in capsys.readouterr().err

    def test_der_tageslauf_reicht_grund_und_meldung_durch(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        engine: Engine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Die Naht in ``command_dispatch``: Der Backfill sperrt, die Analyse
        nennt seinen Grund, und jemand erfaehrt davon.

        Ersetzt ist nur die Entscheidung, **ob** heute ein Lauf faellig ist.
        """
        tageslauf(uow_factory, date(2026, 9, 2))
        kanal = MitschreibenderKanal()
        monkeypatch.setattr(cli, "build_notifier", lambda config, secrets: kanal)

        class SofortigerLauf:
            def __init__(self, **bausteine: object) -> None:
                self._bausteine = bausteine

            def execute(self) -> object:
                backfill, analyse = self._bausteine["backfill"], self._bausteine["analyse"]
                assert callable(backfill)
                assert callable(analyse)
                backfill(None, None)
                analyse(new_york(date(2026, 9, 14), 12, 45), None)
                raise AssertionError("Bei einer von zwei Aktien gilt der Lauf als unvollstaendig")

        monkeypatch.setattr(cli, "DispatchDailyRunUseCase", SofortigerLauf)

        with pytest.raises(Exception, match="Nur 1 von 2 Aktien"):
            main(["--config", config, "dispatch", "--provider", "ibkr"])

        with engine.connect() as connection:
            zeilen = connection.execute(
                select(ProcessingErrorOrm.stock_symbol, ProcessingErrorOrm.message)
            )
            fehler = {zeile.stock_symbol: zeile.message for zeile in zeilen}
        assert "stimmt nicht mehr mit IBKR ueberein" in fehler["APH"]
        assert len(kanal.gesendet) == 1
        betreff, text = kanal.gesendet[0]
        assert betreff == "Kursreihe gesperrt: APH"
        assert "refetch-bars --provider ibkr --symbols \"APH\"" in text
