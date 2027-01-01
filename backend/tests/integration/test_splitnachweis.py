"""Ein Aktiensplit von Anfang bis Ende -- gegen echtes PostgreSQL (ADR 0075).

Nachgestellt ist der Fall Amphenol: 2:1, bereinigt gehandelt ab dem
2026-09-03. Ersetzt ist nur die TWS, und zwar durch ein Doppel, das tut, was
IBKR tut: Es bereinigt **zum Abrufzeitpunkt**.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.engine import Engine

from ai_trading_analyst import cli
from ai_trading_analyst.application.backfill_history import BackfillHistoryUseCase, SymbolBackfill
from ai_trading_analyst.application.bereitschaft import Bereitschaft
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
    """Liefert jede Reihe auf dem Niveau, das am Abrufzeitpunkt gilt.

    ``bereinigt_ab`` ist der Tag, von dem an auch die Zeit **vor** dem Split
    umgerechnet ankommt -- normalerweise der Stichtag selbst.

    Und jeder Tag traegt **eine Nachkorrektur**: Der Bar von 10:15 kommt am Tag
    selbst einen Cent hoeher an als spaeter. So misst es sich auf dem Server
    (AAPL: 28 von 6490 Bars), und daran darf keine gesunde Reihe scheitern.
    """

    def __init__(self, jetzt: datetime, bereinigt_ab: date = SPLIT_AB) -> None:
        self.jetzt = jetzt
        self.bereinigt_ab = bereinigt_ab
        self.scheitert = False
        self.nur_letzte_tage: int | None = None

    def _bars(self, bis: datetime, tage: int | None) -> Sequence[IntradayBar]:
        if self.scheitert:
            raise MarketDataProviderError("Verbindung zur TWS verloren")
        gewaehlt = list(handelstage(bis.astimezone(NEW_YORK).date()))
        tage = self.nur_letzte_tage or tage
        if tage is not None:
            gewaehlt = gewaehlt[-tage:]
        neu_bereinigt = self.jetzt.astimezone(NEW_YORK).date() >= self.bereinigt_ab
        bars = []
        for tag in gewaehlt:
            for index in range(26):
                start = new_york(tag, 9, 30) + timedelta(minutes=15 * index)
                if start + timedelta(minutes=15) > min(bis, self.jetzt):
                    continue
                # Vor dem Stichtag um 160, danach um 80 -- ausser IBKR
                # rechnet die Zeit davor bereits auf das neue Niveau um.
                kurs = 80.0 + (tag - ERSTER_TAG).days / 100 + index / 100
                if index == 3 and tag == self.jetzt.astimezone(NEW_YORK).date():
                    kurs += 0.01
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


def tageslauf(
    uow_factory: UowFactory, tag: date, bereinigt_ab: date = SPLIT_AB
) -> SymbolBackfill:
    """Der Backfill, wie er an diesem Tag um 13:01 New Yorker Zeit lief."""
    jetzt = new_york(tag, 13, 1)
    bericht = BackfillHistoryUseCase(
        SplittendeTws(jetzt, bereinigt_ab), uow_factory, now=lambda: jetzt
    ).execute((APH,))
    return bericht.results[0]


def bestand(uow_factory: UowFactory) -> Sequence[IntradayBar]:
    with uow_factory() as uow:
        return uow.intraday_bars.list_for("APH")


def beschaedige_wie_vor_adr_0075(uow_factory: UowFactory) -> None:
    """Der alte Backfill: anhaengen, was fehlt, ohne zu vergleichen.

    Bis zum 18. September, damit der Bruch ausserhalb der taeglichen
    Ueberlappung liegt -- so wie im Bestand auf dem Server.
    """
    for tag in (date(2026, 9, 2), date(2026, 9, 3), date(2026, 9, 18)):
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
            assert "bis 2026-09-01, gespeichert/geliefert 2.0000" in (ergebnis.error or "")
            assert bestand(uow_factory) == vor_dem_split

        jetzt = new_york(date(2026, 9, 4), 18)
        (ersetzt,) = RefetchBarsUseCase(
            SplittendeTws(jetzt), uow_factory, target_years=1, now=lambda: jetzt
        ).execute((APH,))
        assert not ersetzt.failed
        assert groesster_sprung(bestand(uow_factory)) < 1.01

        assert not tageslauf(uow_factory, date(2026, 9, 7)).failed

    def test_taegliche_nachkorrekturen_sperren_nichts(self, uow_factory: UowFactory) -> None:
        """Drei Wochen Tageslaeufe ohne Split: Jeder gespeicherte Tag enthaelt
        einen Schlusskurs, den IBKR spaeter anders nennt."""
        for tag in handelstage(date(2026, 6, 19)):
            assert not tageslauf(uow_factory, tag).blocked

        jetzt = new_york(date(2026, 6, 19), 18)
        (pruefung,) = VerifyBarsUseCase(
            SplittendeTws(jetzt), uow_factory, default_days=365, now=lambda: jetzt
        ).execute((APH,))
        assert pruefung.comparison is not None
        assert len(pruefung.comparison.deviations) == 14
        assert not pruefung.rebased

    def test_eine_einen_tag_verspaetete_bereinigung_faellt_am_folgetag_auf(
        self, uow_factory: UowFactory
    ) -> None:
        """Am Stichtag liefert IBKR die Vergangenheit noch auf altem Niveau: Der
        Vergleich besteht, der erste neue Tag landet im Bestand. Danach muss die
        Ueberlappung noch vor ihn zurueckreichen."""
        bereinigt_ab = date(2026, 9, 4)
        tageslauf(uow_factory, date(2026, 9, 2), bereinigt_ab)
        assert not tageslauf(uow_factory, date(2026, 9, 3), bereinigt_ab).blocked

        assert tageslauf(uow_factory, date(2026, 9, 4), bereinigt_ab).blocked

    def test_eine_gekuerzte_antwort_nach_einem_ausfall_deckt_den_split_nicht_zu(
        self, uow_factory: UowFactory
    ) -> None:
        """Der letzte Lauf war am 2. September mittags, der naechste nach zwei
        Wochen Ausfall, und die Antwort beginnt erst an diesem angebrochenen
        Tag. Ein ganzer gemeinsamer Tag fehlt -- und der uebernaechste Lauf
        reichte nicht mehr so weit zurueck, um den Bruch noch zu finden."""
        tageslauf(uow_factory, date(2026, 9, 2))
        jetzt = new_york(date(2026, 9, 16), 13, 1)
        tws = SplittendeTws(jetzt)
        tws.nur_letzte_tage = len([t for t in handelstage(jetzt.date()) if t >= date(2026, 9, 2)])

        (ergebnis,) = BackfillHistoryUseCase(tws, uow_factory, now=lambda: jetzt).execute(
            (APH,)
        ).results

        assert ergebnis.blocked
        assert "14 von 14 gemeinsamen Bars" in (ergebnis.error or "")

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

        assert not tageslauf(uow_factory, date(2026, 9, 21)).failed

        jetzt = new_york(date(2026, 9, 21), 18)
        pruefung = VerifyBarsUseCase(
            SplittendeTws(jetzt), uow_factory, default_days=365, now=lambda: jetzt
        )
        (vorher,) = pruefung.execute((APH,))
        assert vorher.comparison is not None
        # Der 2. September ist nur vormittags auf altem Niveau, also kein ganzer
        # Tag mehr. Der letzte ganze ist der Tag davor.
        assert vorher.comparison.rebased_days[0] == ERSTER_TAG
        assert vorher.comparison.rebased_days[-1] == date(2026, 9, 1)

        RefetchBarsUseCase(
            SplittendeTws(jetzt), uow_factory, target_years=1, now=lambda: jetzt
        ).execute((APH,))
        (nachher,) = pruefung.execute((APH,))
        assert nachher.comparison is not None
        assert nachher.comparison.common > 0
        assert not nachher.rebased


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
    def __init__(self, scheitert: bool = False) -> None:
        self._scheitert = scheitert
        self.gesendet: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> None:
        self.gesendet.append((subject, body))
        if self._scheitert:
            # Kein NotifierError: Auch was der Adapter nicht uebersetzt hat,
            # darf den Lauf nicht mitreissen.
            raise ValueError("Adresse nicht lesbar")


ZIELKERZE = new_york(date(2026, 9, 21), 12, 45)


class SeriellerLauf:
    """Der Dispatcher ohne die Frage, ob heute ein Lauf faellig ist."""

    def __init__(self, **bausteine: Any) -> None:
        self._backfill = bausteine["backfill"]
        self._analyse = bausteine["analyse"]

    def execute(self) -> None:
        self._backfill(None, None)
        self._analyse(ZIELKERZE, None)


class VerzahnterLauf(SeriellerLauf):
    """Der ausgelieferte Weg (ADR 0069), im unguenstigsten Takt.

    Nach der Freigabe von APH haelt der Backfill an, bis die Analyse schon bei
    der naechsten Aktie ist. Stuende der Sperrgrund erst **nach** der Freigabe
    bereit, laese die Analyse ihn hier sicher nicht mehr.
    """

    def execute(self) -> None:
        aph_ist_gelesen = threading.Event()

        class Beobachtet(Bereitschaft):
            def warte_auf(self, symbol: str) -> bool:
                if symbol != "APH":
                    aph_ist_gelesen.set()
                return super().warte_auf(symbol)

        bereitschaft = Beobachtet()

        def melde(symbol: str, geliefert: bool) -> None:
            bereitschaft.melde(symbol, geliefert=geliefert)
            if symbol == "APH":
                aph_ist_gelesen.wait(timeout=30)

        def hole_bars() -> None:
            try:
                self._backfill(melde, None)
            finally:
                bereitschaft.beende()

        faden = threading.Thread(target=hole_bars, daemon=True)
        faden.start()
        try:
            self._analyse(ZIELKERZE, bereitschaft)
        finally:
            faden.join()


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
        doppel = SplittendeTws(new_york(date(2026, 9, 21), 18))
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
        ausgabe = capsys.readouterr().out
        assert "ABWEICHUNG" in ausgabe
        # Der Splitfaktor ist keine einzelne Abweichung.
        assert "Groesste einzelne" not in ausgabe

        # Fuenf Jahre gibt das Doppel nicht her -- wie bei einer jungen
        # Notierung genuegt, dass die neue Reihe die alte abdeckt.
        assert main(refetch) == 0
        assert "ersetzt" in capsys.readouterr().out

        # Ein spaeterer Tag, damit die Nachkorrektur des juengsten sichtbar ist.
        tws.jetzt = new_york(date(2026, 9, 22), 18)
        assert main(verify) == 0
        ausgabe = capsys.readouterr().out
        assert "ok" in ausgabe
        assert "1 abweichende Schlusskurse (hoechstens 0.01" in ausgabe
        assert "Groesste einzelne Abweichung: 0.01" in ausgabe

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

    def test_was_nicht_geprueft_wurde_ergibt_rueckgabewert_1(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Eine gekuerzte Antwort und ein Ausfall sind kein 'alles in Ordnung'."""
        beschaedige_wie_vor_adr_0075(uow_factory)
        verify = ["--config", config, "verify-bars", "--provider", "ibkr", "--symbols", "APH"]

        tws.nur_letzte_tage = 1
        assert main(verify) == 1
        ausgabe = capsys.readouterr().out
        assert "UNGEPRUEFT" in ausgabe
        assert "Antwort gekuerzt" in ausgabe

        tws.scheitert = True
        assert main(verify) == 1
        assert "FEHLER" in capsys.readouterr().out

    def test_eine_leere_watchlist_ist_kein_bestanden(
        self, config: str, tws: SplittendeTws, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (Path(config).parents[1] / "watchlists" / "w.txt").write_text("", encoding="utf-8")

        assert main(["--config", config, "verify-bars", "--provider", "ibkr"]) == 2

    def test_das_kommando_backfill_nennt_die_gesperrte_aktie(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        tageslauf(uow_factory, date(2026, 9, 2))

        assert main(["--config", config, "backfill", "--provider", "ibkr"]) == 1
        assert "Kursreihe gesperrt (1): APH" in capsys.readouterr().out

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

    @pytest.mark.parametrize("verzahnt", [True, False])
    @pytest.mark.parametrize("kanal_scheitert", [True, False])
    def test_der_tageslauf_reicht_grund_und_meldung_durch(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        engine: Engine,
        monkeypatch: pytest.MonkeyPatch,
        verzahnt: bool,
        kanal_scheitert: bool,
    ) -> None:
        """Die Naht in ``command_dispatch``: Der Backfill sperrt, die Analyse
        nennt seinen Grund, und jemand erfaehrt davon.

        Ersetzt ist nur die Entscheidung, **ob** heute ein Lauf faellig ist.
        """
        tageslauf(uow_factory, date(2026, 9, 2))
        kanal = MitschreibenderKanal(scheitert=kanal_scheitert)
        monkeypatch.setattr(cli, "build_notifier", lambda config, secrets: kanal)
        monkeypatch.setattr(
            cli, "DispatchDailyRunUseCase", VerzahnterLauf if verzahnt else SeriellerLauf
        )

        # Eine von zwei Aktien ist weniger als die verlangten 90 Prozent. Der
        # Wortlaut belegt zugleich, dass die Analyse gelaufen ist -- auch dann,
        # wenn der Kanal die Meldung nicht annimmt.
        with pytest.raises(MarketDataProviderError, match="Nur 1 von 2 Aktien"):
            main(["--config", config, "dispatch", "--provider", "ibkr"])

        with engine.connect() as connection:
            zeilen = connection.execute(
                select(ProcessingErrorOrm.stock_symbol, ProcessingErrorOrm.message)
            )
            fehler = {zeile.stock_symbol: zeile.message for zeile in zeilen}
        assert "stimmt nicht mehr mit IBKR ueberein" in fehler["APH"]
        betreff, text = next(m for m in kanal.gesendet if m[0].startswith("Kursreihe"))
        assert betreff == "Kursreihe gesperrt: APH"
        assert 'refetch-bars --provider ibkr --symbols "APH"' in text

    def test_bei_live_bezug_gilt_die_sperre_des_bestands_nicht(
        self,
        config: str,
        tws: SplittendeTws,
        uow_factory: UowFactory,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Die Reihe kommt dann in einem Stueck von der TWS und steht auf einem
        Niveau -- was im Bestand liegt, rechnet niemand."""
        inhalt = Path(config).read_text(encoding="utf-8")
        Path(config).write_text(inhalt.replace("source: stored", "source: live"), encoding="utf-8")
        tageslauf(uow_factory, date(2026, 9, 2))
        monkeypatch.setattr(cli, "build_notifier", lambda config, secrets: MitschreibenderKanal())
        monkeypatch.setattr(cli, "DispatchDailyRunUseCase", SeriellerLauf)

        with contextlib.suppress(AttributeError):  # SeriellerLauf liefert kein Ergebnis
            main(["--config", config, "dispatch", "--provider", "ibkr"])

        assert "2 Aktien, 0 Kandidaten, 0 Fehler" in capsys.readouterr().out
