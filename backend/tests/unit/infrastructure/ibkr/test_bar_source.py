"""Die Teile der Barquelle, die ohne laufende TWS pruefbar sind.

Der eigentliche Verbindungsaufbau ist im Spike live gegen die TWS des
Projektinhabers belegt (``spikes/ibkr-marketdata/REPORT.md``, Frage 1 und 3)
und wird hier nicht nachgestellt -- ein Testdoppel fuer ``ib_async`` wuerde
nur die eigene Annahme ueber die Bibliothek pruefen.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from ai_trading_analyst.domain.analysis import ContractSpec
from ai_trading_analyst.domain.screening import IntradayBar
from ai_trading_analyst.infrastructure.ibkr.bar_source import (
    SUPPORTED_BAR_MINUTES,
    IbAsyncBarSource,
    IbkrBarSourceError,
    IbkrConnectionSettings,
    _ensure_event_loop_exists,
    duration_in_days,
    ibkr_bar_size,
    ibkr_duration,
)

UNBESETZTER_PORT = IbkrConnectionSettings(
    host="127.0.0.1", port=1, client_id=17, connect_timeout_seconds=1.0
)
AAPL = ContractSpec(symbol="AAPL", primary_exchange="NASDAQ")


class TestBarGroesse:
    def test_die_minute_steht_in_der_einzahl(self) -> None:
        assert ibkr_bar_size(1) == "1 min"

    @pytest.mark.parametrize("minutes", [3, 5, 15])
    def test_alles_darueber_in_der_mehrzahl(self, minutes: int) -> None:
        assert ibkr_bar_size(minutes) == f"{minutes} mins"

    def test_eine_nicht_unterstuetzte_groesse_faellt_sofort_auf(self) -> None:
        # 13 teilt 195 zwar ohne Rest, IBKR kennt diese Bar-Groesse aber nicht.
        with pytest.raises(ValueError, match="13-Minuten-Bars"):
            ibkr_bar_size(13)

    def test_jede_unterstuetzte_groesse_teilt_die_kerze_ohne_rest(self) -> None:
        assert all(195 % minutes == 0 for minutes in SUPPORTED_BAR_MINUTES)


class TestVerhaltenOhneErreichbareTws:
    """Der wichtigste Betriebsfall (ADR 0014, E2): Die TWS laeuft nicht.

    Beide Tests laufen gegen einen garantiert unbesetzten Port -- kein
    Netzwerkverkehr nach aussen, kein IBKR-Konto, keine laufende TWS.
    """

    def test_der_abruf_meldet_einen_klaren_verbindungsfehler(self) -> None:
        quelle = IbAsyncBarSource(UNBESETZTER_PORT, native_bar_minutes=15, duration="1 D")
        with pytest.raises(IbkrBarSourceError, match="Keine Verbindung zur TWS"):
            quelle.fetch_intraday_bars(AAPL)

    def test_auch_aus_einem_worker_thread_heraus(self) -> None:
        """FastAPI fuehrt synchrone Endpunkte in Worker-Threads aus.

        Ohne den vorbereiteten Event-Loop scheitert dort bereits der Aufbau
        des ib_async-Clients -- und zwar mit "There is no current event loop
        in thread" statt mit dem Hinweis auf die nicht gestartete TWS. Der
        produktive Weg waere damit unbenutzbar.
        """
        quelle = IbAsyncBarSource(UNBESETZTER_PORT, native_bar_minutes=15, duration="1 D")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(quelle.fetch_intraday_bars, AAPL)
            with pytest.raises(IbkrBarSourceError, match="Keine Verbindung zur TWS"):
                future.result()

    def test_close_ist_auch_ohne_bestehende_verbindung_gefahrlos(self) -> None:
        quelle = IbAsyncBarSource(UNBESETZTER_PORT, native_bar_minutes=15, duration="1 D")
        quelle.close()
        quelle.close()


class TestPacing:
    """IBKR sperrt bei mehr als 60 Historienanfragen je zehn Minuten die
    gesamte Verbindung. Der Abstand wird deshalb selbst eingehalten."""

    @staticmethod
    def _quelle(interval: float, uhr: list[float], geschlafen: list[float]) -> IbAsyncBarSource:
        def sleep(seconds: float) -> None:
            geschlafen.append(seconds)
            uhr[0] += seconds

        return IbAsyncBarSource(
            UNBESETZTER_PORT,
            native_bar_minutes=15,
            duration="1 D",
            minimum_request_interval_seconds=interval,
            sleep=sleep,
            monotonic=lambda: uhr[0],
        )

    def test_die_erste_anfrage_wartet_nicht(self) -> None:
        uhr: list[float] = [100.0]
        geschlafen: list[float] = []
        quelle = self._quelle(11.0, uhr, geschlafen)
        quelle._wait_for_pacing()
        assert geschlafen == []

    def test_eine_unmittelbar_folgende_anfrage_wartet_den_vollen_abstand(self) -> None:
        uhr: list[float] = [100.0]
        geschlafen: list[float] = []
        quelle = self._quelle(11.0, uhr, geschlafen)
        quelle._wait_for_pacing()
        quelle._wait_for_pacing()
        assert geschlafen == [11.0]

    def test_eine_ohnehin_verstrichene_wartezeit_wird_nicht_nachgeholt(self) -> None:
        uhr: list[float] = [100.0]
        geschlafen: list[float] = []
        quelle = self._quelle(11.0, uhr, geschlafen)
        quelle._wait_for_pacing()
        uhr[0] += 30.0  # der Abruf selbst hat laenger gedauert als der Abstand
        quelle._wait_for_pacing()
        assert geschlafen == []

    def test_abstand_null_schaltet_die_bremse_ab(self) -> None:
        uhr: list[float] = [100.0]
        geschlafen: list[float] = []
        quelle = self._quelle(0.0, uhr, geschlafen)
        quelle._wait_for_pacing()
        quelle._wait_for_pacing()
        assert geschlafen == []

    def test_die_wartezeit_wird_aufsummiert_statt_verworfen(self) -> None:
        """Die Zahl, an der haengt, ob Beschleunigen ueberhaupt etwas bringt.

        Bei rund 190 Symbolen und elf Sekunden Abstand ist der Backfill fast
        vollstaendig Warten -- aber belegt war das nirgends, weil die
        verschlafene Zeit bisher einfach verfiel.
        """
        uhr: list[float] = [100.0]
        quelle = self._quelle(11.0, uhr, [])

        quelle._wait_for_pacing()
        quelle._wait_for_pacing()
        quelle._wait_for_pacing()

        assert quelle.anfragen == 3
        assert quelle.verschlafene_sekunden == 22.0

    def test_nur_tatsaechliches_warten_zaehlt(self) -> None:
        """Ein Abruf, der laenger dauert als der Abstand, hat nichts
        verschlafen -- er hat gearbeitet."""
        uhr: list[float] = [100.0]
        quelle = self._quelle(11.0, uhr, [])

        quelle._wait_for_pacing()
        uhr[0] += 30.0
        quelle._wait_for_pacing()

        assert quelle.anfragen == 2
        assert quelle.verschlafene_sekunden == 0.0

    def test_ohne_bremse_wird_nichts_verschlafen(self) -> None:
        uhr: list[float] = [100.0]
        quelle = self._quelle(0.0, uhr, [])

        quelle._wait_for_pacing()
        quelle._wait_for_pacing()

        assert quelle.anfragen == 2
        assert quelle.verschlafene_sekunden == 0.0


class TestLaufenderBar:
    """Auf ``endDateTime=""`` antwortet IBKR bis zum Augenblick der Anfrage.

    Der letzte Bar einer waehrend der Sitzung gestellten Anfrage ist deshalb
    ein Zwischenstand. Fuer das Screening folgenlos -- die zugehoerige Kerze
    ist selbst unfertig --, fuer den Bestand fatal: Ein abgelegter Bar wird
    nie wieder ueberschrieben, der Zwischenstand bliebe fuer immer stehen.
    """

    JETZT = datetime(2026, 8, 14, 17, 7, tzinfo=UTC)  # 13:07 New Yorker Zeit

    def _quelle(self) -> IbAsyncBarSource:
        return IbAsyncBarSource(
            UNBESETZTER_PORT, native_bar_minutes=15, duration="1 D", now=lambda: self.JETZT
        )

    @staticmethod
    def _bar(start: datetime) -> IntradayBar:
        return IntradayBar(start=start, open=1.0, high=2.0, low=0.5, close=1.5, volume=100.0)

    def test_der_noch_laufende_bar_faellt_weg(self) -> None:
        """13:00 bis 13:15 ist um 13:07 noch nicht fertig."""
        bars = [
            self._bar(self.JETZT - timedelta(minutes=37)),  # 12:30, fertig
            self._bar(self.JETZT - timedelta(minutes=22)),  # 12:45, fertig
            self._bar(self.JETZT - timedelta(minutes=7)),  # 13:00, laeuft noch
        ]

        behalten = self._quelle()._without_running_bar(bars, self.JETZT)

        assert len(behalten) == 2
        assert behalten[-1].start == self.JETZT - timedelta(minutes=22)

    def test_ein_gerade_abgeschlossener_bar_bleibt(self) -> None:
        """Die Grenze liegt genau bei einer Bar-Laenge -- 12:52 ist fertig."""
        gerade_fertig = self._bar(self.JETZT - timedelta(minutes=15))

        behalten = self._quelle()._without_running_bar([gerade_fertig], self.JETZT)

        assert behalten == (gerade_fertig,)

    def test_ausserhalb_der_sitzung_bleibt_alles_stehen(self) -> None:
        """Nach Boersenschluss ist kein Bar mehr in Arbeit."""
        bars = [self._bar(self.JETZT - timedelta(hours=stunden)) for stunden in (5, 4, 3)]

        assert len(self._quelle()._without_running_bar(bars, self.JETZT)) == 3

    def test_eine_leere_lieferung_bleibt_leer(self) -> None:
        assert self._quelle()._without_running_bar([], self.JETZT) == ()


class TestRaster:
    """Am Anfang des Fensters schneidet IBKR ab.

    Statt beim naechsten Rasterpunkt zu beginnen, kam beim ersten
    Jahresabruf ueber 192 Symbole bei vieren ein Bar mit dem exakten
    Zeitstempel der Anfrage zurueck -- ``12:07:06`` statt ``12:15:00``. Ein
    solcher Bar laesst sich keiner Kerze zuordnen, und die Kerzenbildung
    weist deshalb die gesamte Reihe zurueck. Im Bestand machte er die Aktie
    dauerhaft unbrauchbar.
    """

    RASTER = datetime(2025, 8, 14, 16, 15, tzinfo=UTC)

    def _quelle(self) -> IbAsyncBarSource:
        return IbAsyncBarSource(
            UNBESETZTER_PORT,
            native_bar_minutes=15,
            duration="1 Y",
            now=lambda: datetime(2026, 8, 14, 16, 15, tzinfo=UTC),
        )

    @staticmethod
    def _bar(start: datetime) -> IntradayBar:
        return IntradayBar(start=start, open=1.0, high=2.0, low=0.5, close=1.5, volume=100.0)

    def test_der_abgeschnittene_erste_bar_faellt_weg(self) -> None:
        """Der beobachtete Fall: 12:07:06 statt 12:15:00."""
        abgeschnitten = self._bar(self.RASTER.replace(minute=7, second=6))
        sauber = [self._bar(self.RASTER + timedelta(minutes=15 * index)) for index in range(3)]

        behalten = self._quelle()._on_grid("WMT", [abgeschnitten, *sauber])

        assert list(behalten) == sauber

    def test_sekunden_ungleich_null_reichen_schon(self) -> None:
        """Auf der Viertelstunde, aber mit Sekunden -- ebenfalls kein Raster."""
        krumm = self._bar(self.RASTER.replace(second=36))

        assert self._quelle()._on_grid("XOM", [krumm]) == ()

    def test_eine_saubere_reihe_bleibt_unveraendert(self) -> None:
        bars = [self._bar(self.RASTER + timedelta(minutes=15 * index)) for index in range(26)]

        assert list(self._quelle()._on_grid("AAPL", bars)) == bars

    def test_das_verwerfen_wird_protokolliert(self, caplog: pytest.LogCaptureFixture) -> None:
        """Still verschwinden darf nichts -- sonst faellt eine systematisch
        krumme Lieferung nie auf."""
        krumm = self._bar(self.RASTER.replace(minute=7, second=6))

        with caplog.at_level("WARNING"):
            self._quelle()._on_grid("WMT", [krumm])

        assert "WMT" in caplog.text
        assert "Raster" in caplog.text

    def test_die_halbe_stunde_liegt_auf_dem_raster(self) -> None:
        """Die Sitzung beginnt um 09:30 -- 09:30, 09:45, 10:00 sind gueltig."""
        bars = [
            self._bar(datetime(2025, 8, 14, 13, 30, tzinfo=UTC)),
            self._bar(datetime(2025, 8, 14, 13, 45, tzinfo=UTC)),
            self._bar(datetime(2025, 8, 14, 14, 0, tzinfo=UTC)),
        ]

        assert len(self._quelle()._on_grid("AAPL", bars)) == 3


class TestZeitraumangabe:
    """Die Uebersetzung einer Tagesangabe in die Schreibweise der IBKR-API."""

    def test_tage_bleiben_tage(self) -> None:
        assert ibkr_duration(1) == "1 D"
        assert ibkr_duration(30) == "30 D"

    def test_bis_365_tage_sind_zulaessig(self) -> None:
        assert ibkr_duration(365) == "365 D"

    def test_darueber_wird_in_jahren_gerechnet(self) -> None:
        """Die API nimmt Tagesangaben nur bis 365 an."""
        assert ibkr_duration(366) == "2 Y"
        assert ibkr_duration(730) == "2 Y"
        assert ibkr_duration(731) == "3 Y"

    def test_aufgerundet_wird_bewusst(self) -> None:
        """Lieber ein paar Bars zu viel als eine Luecke -- doppelte werden
        beim Speichern ohnehin uebergangen."""
        assert ibkr_duration(400) == "2 Y"

    def test_null_tage_sind_kein_gueltiger_zeitraum(self) -> None:
        with pytest.raises(ValueError, match="mindestens 1"):
            ibkr_duration(0)


class TestZeitraumangabeInTage:
    """Die Gegenrichtung: Der Standardzeitraum steht in der Konfiguration in
    IBKR-Schreibweise, die Kuerzungspruefung des Backfills rechnet in Tagen."""

    def test_die_ausgelieferte_einstellung(self) -> None:
        assert duration_in_days("1 Y") == 365

    def test_alle_einheiten(self) -> None:
        assert duration_in_days("30 D") == 30
        assert duration_in_days("2 W") == 14
        assert duration_in_days("6 M") == 180

    def test_die_umkehrung_von_ibkr_duration(self) -> None:
        assert duration_in_days(ibkr_duration(30)) == 30
        assert duration_in_days(ibkr_duration(365)) == 365

    def test_eine_unbekannte_einheit_wird_abgelehnt(self) -> None:
        with pytest.raises(ValueError, match="keine IBKR-Zeitraumangabe"):
            duration_in_days("1 Jahr")

    def test_eine_angabe_ohne_einheit_wird_abgelehnt(self) -> None:
        with pytest.raises(ValueError, match="keine IBKR-Zeitraumangabe"):
            duration_in_days("365")

    def test_eine_angabe_ohne_zahl_wird_abgelehnt(self) -> None:
        with pytest.raises(ValueError, match="ganzen Zahl"):
            duration_in_days("ein Y")

    def test_null_ergibt_keinen_zeitraum(self) -> None:
        with pytest.raises(ValueError, match="keinen Zeitraum"):
            duration_in_days("0 D")


class TestFensterAbruf:
    """``fetch_window`` -- der Rueckwaertsgang fuer die Tiefenmessung (E2).

    Anders als ``fetch_intraday_bars`` endet die Anfrage nicht jetzt, sondern
    an einem frei gewaehlten Punkt der Vergangenheit. Der Verbindungsaufbau
    bleibt aussen vor (siehe Modulkopf); geprueft wird die Uebergabe an die
    Bibliothek und was danach mit den Bars geschieht.
    """

    JETZT = datetime(2026, 8, 23, 17, 7, tzinfo=UTC)

    class FakeIb:
        """Nur die drei Aufrufe, die ``_fetch`` an ``ib_async`` richtet."""

        def __init__(self, bars: list[object]) -> None:
            self._bars = bars
            self.calls: list[dict[str, object]] = []

        def qualifyContracts(self, stock: object) -> list[object]:  # noqa: N802
            return [stock]

        def reqHistoricalData(self, contract: object, **kwargs: object) -> list[object]:  # noqa: N802
            self.calls.append(kwargs)
            return self._bars

    class FakeBar:
        def __init__(self, start: datetime) -> None:
            self.date = start
            self.open = self.high = self.low = self.close = 1.0
            self.volume = 100.0

    def _quelle(self, ib: object) -> IbAsyncBarSource:
        quelle = IbAsyncBarSource(
            UNBESETZTER_PORT, native_bar_minutes=15, duration="1 Y", now=lambda: self.JETZT
        )
        quelle._connection = lambda: ib  # type: ignore[method-assign]
        quelle._qualified = lambda ib, contract: contract  # type: ignore[method-assign]
        return quelle

    def test_der_rand_wird_als_enddatum_uebergeben(self) -> None:
        rand = self.JETZT - timedelta(days=400)
        ib = self.FakeIb([])
        quelle = self._quelle(ib)

        quelle.fetch_window(AAPL, rand, 365)

        (aufruf,) = ib.calls
        assert aufruf["endDateTime"] == rand
        assert aufruf["durationStr"] == "365 D"

    def test_ohne_rand_bleibt_es_beim_bisherigen_abruf(self) -> None:
        ib = self.FakeIb([])
        quelle = self._quelle(ib)

        quelle.fetch_window(AAPL, None, 30)

        (aufruf,) = ib.calls
        assert aufruf["endDateTime"] == ""

    def test_ein_fenster_in_der_vergangenheit_verliert_keinen_bar(self) -> None:
        """Die Pruefung auf den laufenden Bar misst gegen *jetzt*.

        Im Rueckwaertsgang liegt jeder Bar Monate zurueck; sie greift dort
        also ohnehin nicht. Ausgeschaltet ist sie trotzdem -- sonst behauptete
        sie eine Aussage ueber ein Fenster, das laengst geschlossen ist.
        """
        rand = self.JETZT - timedelta(days=400)
        letzter = rand.replace(hour=19, minute=45, second=0, microsecond=0)
        ib = self.FakeIb([self.FakeBar(letzter - timedelta(minutes=15)), self.FakeBar(letzter)])

        geliefert = self._quelle(ib).fetch_window(AAPL, rand, 365)

        assert len(geliefert) == 2

    def test_ein_bar_der_waehrend_der_antwort_endet_ist_nicht_fertig(self) -> None:
        """Gefragt um 17:14:59,6, geantwortet um 17:15:00,2: Der 17:00-Bar kam
        als Zwischenstand an. Gespeichert bliebe er fuer immer stehen (ADR
        0075, Punkt 7)."""
        uhr = [datetime(2026, 8, 14, 17, 14, 59, 600_000, tzinfo=UTC)]
        laufend = datetime(2026, 8, 14, 17, 0, tzinfo=UTC)

        class LangsameIb(self.FakeIb):  # type: ignore[name-defined, misc]
            def reqHistoricalData(self, contract: object, **kwargs: object) -> list[object]:  # noqa: N802
                uhr[0] += timedelta(seconds=0.6)
                antwort: list[object] = super().reqHistoricalData(contract, **kwargs)
                return antwort

        quelle = self._quelle(
            LangsameIb([self.FakeBar(laufend - timedelta(minutes=15)), self.FakeBar(laufend)])
        )
        quelle._now = lambda: uhr[0]

        geliefert = quelle.fetch_intraday_bars(AAPL)

        assert [bar.start for bar in geliefert] == [laufend - timedelta(minutes=15)]

    @pytest.mark.parametrize(("sekunden", "fertig"), [(299, False), (300, True)])
    def test_ein_bar_zaehlt_erst_nach_dem_sicherheitspuffer(
        self, sekunden: int, fertig: bool
    ) -> None:
        """300 Sekunden sind die Grenze, auf der der Dispatcher startet: Um
        12:50:00 muss der letzte Bar der Zielkerze dabei sein."""
        ende = datetime(2026, 8, 14, 16, 45, tzinfo=UTC)
        quelle = IbAsyncBarSource(
            UNBESETZTER_PORT,
            native_bar_minutes=15,
            duration="1 Y",
            now=lambda: ende + timedelta(seconds=sekunden),
            safety_buffer_seconds=300,
        )
        ib = self.FakeIb([self.FakeBar(ende - timedelta(minutes=15))])
        quelle._connection = lambda: ib  # type: ignore[method-assign]
        quelle._qualified = lambda ib, contract: contract  # type: ignore[method-assign]

        assert bool(quelle.fetch_intraday_bars(AAPL)) is fertig

    def test_das_raster_gilt_auch_im_rueckwaertsgang(self) -> None:
        """IBKR schneidet am Anfang des Fensters ab -- hier bei jedem Fenster."""
        rand = self.JETZT - timedelta(days=400)
        sauber = rand.replace(hour=14, minute=30, second=0, microsecond=0)
        ib = self.FakeIb([self.FakeBar(sauber.replace(minute=22, second=6)), self.FakeBar(sauber)])

        geliefert = self._quelle(ib).fetch_window(AAPL, rand, 365)

        assert [bar.start for bar in geliefert] == [sauber]


class TestLesemodus:
    """Die Verbindung meldet sich im Lesemodus an (ADR 0079) und ohne Kontoabruf.

    Das ist die eine Ausnahme vom Modulkopf: Geprueft wird nicht, wie
    ``ib_async`` eine Verbindung aufbaut, sondern nur, was dieses Programm
    dabei **verlangt**. Ohne beide Angaben fragt die Bibliothek beim Aufbau
    Orders und Kontostaende ab. Orders lehnt die TWS bei eingeschaltetem
    "Read-Only API" ab, und jeder Aufbau wartet bis zum Timeout; bleiben die
    Kontostaende aus, steht die Kontonummer in einer ERROR-Zeile.
    """

    def test_die_verbindung_wird_lesend_aufgebaut(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Schon der Import verlangt einen Event-Loop; ohne diese Zeile laeuft
        # der Test nur, wenn ein frueherer ihn angelegt hat.
        _ensure_event_loop_exists()
        import ib_async

        aufrufe: list[dict[str, object]] = []

        class FakeIb:
            def connect(self, *args: object, **kwargs: object) -> None:
                aufrufe.append(kwargs)

        monkeypatch.setattr(ib_async, "IB", FakeIb)
        quelle = IbAsyncBarSource(UNBESETZTER_PORT, native_bar_minutes=15, duration="1 Y")

        quelle._connection()

        (aufruf,) = aufrufe
        assert aufruf["readonly"] is True
        assert aufruf["fetchFields"] == ib_async.StartupFetchNONE
        assert aufruf["clientId"] == UNBESETZTER_PORT.client_id
