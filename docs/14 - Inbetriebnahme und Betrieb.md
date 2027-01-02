# Inbetriebnahme und Betrieb

Zielumgebung ist der Windows Server, auf dem auch die TWS läuft. Dieses
Dokument ist die Abnahme- und Betriebsanleitung: Was einmalig einzurichten ist,
in welcher Reihenfolge abgenommen wird, und was im laufenden Betrieb zu tun
bleibt.

Die fachlichen Entscheidungen dahinter stehen in
[ADR 0014](adr/0014-ibkr-produktivintegration-freigegeben.md) (IBKR als
Datenquelle), [ADR 0018](adr/0018-kein-windows-autologon.md) (kein Autologon)
und [ADR 0019](adr/0019-trading-day-dispatcher.md) (Dispatcher).

---

# Grundsatz der Abnahme

Die Stufen werden **in dieser Reihenfolge** abgenommen, und jede hat ein
Abbruchkriterium. Schlägt eine Stufe fehl, wird nicht weitergegangen — sonst
treten Fehler aus Konfiguration, Datenbank, TWS und Kerzenbildung gleichzeitig
auf und lassen sich nicht mehr auseinanderhalten.

Alle Befehle laufen in PowerShell aus dem Verzeichnis `backend`.

---

# Stufe A — Umgebung

Voraussetzung: Python 3.13 und PostgreSQL sind installiert. Auf dem
Entwicklungsrechner laeuft 3.12 -- `requires-python` laesst beide zu, und die
CI prueft beide. Wer hier 3.12 einrichtet, bekommt eine Umgebung, die nicht
der geprueften Serverumgebung entspricht.

```powershell
py -3.13 --version
Get-Service -Name postgresql*
git pull
```

Die virtuelle Umgebung gegen die **aktuelle** Lock-Datei nachziehen. Das ist
auch dann nötig, wenn sie schon existiert: Mit dem Research Agent sind
Abhängigkeiten dazugekommen.

```powershell
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.lock.txt
.venv\Scripts\python.exe -m pip install --no-deps -e .
```

Installiert wird ausschließlich über die Lock-Datei mit Hash-Verifikation, nie
über eine Versionsauflösung auf dem Server
([ADR 0008](adr/0008-reproduzierbare-installation.md)).

**Abbruch, wenn:** die Installation Hash-Fehler meldet. Dann ist die Lock-Datei
nicht die, die zum ausgecheckten Stand gehört.

---

# Stufe B — Datenbank und Geheimnisse

Datenbank und Rolle anlegen, falls noch nicht vorhanden:

```powershell
psql -U postgres -c "CREATE ROLE ata WITH LOGIN PASSWORD '<passwort>';"
psql -U postgres -c "CREATE DATABASE ai_trading_analyst OWNER ata;"
psql -U postgres -c "ALTER ROLE ata CREATEDB;"
```

> **Der Datenbankname ist ein Beispiel, kein Festwert.** Maßgeblich ist, was
> in `ATA_DATABASE_URL` steht — die Anwendung und seit dem 2026-10-10 auch
> die Sicherungsskripte lesen ihn von dort. Wer hier einen anderen Namen
> wählt, trägt ihn in die `.env` ein und muss nirgends sonst etwas ändern.
> Auf diesem Server heißt die Datenbank **nicht** `ai_trading_analyst`; ein
> Vorgabewert in `sicherung.ps1` hat deshalb einmal eine Sicherung gekostet.
>
> `CREATEDB` braucht nur die Zählprobe, für ihre Wegwerfdatenbank.

Die `.env` gehört ins **Projektwurzelverzeichnis**, nicht nach `backend`. Sie
wird von dort gelesen, unabhängig davon, aus welchem Verzeichnis ein Kommando
startet.

```powershell
copy ..\.env.example ..\.env
```

Für den Betrieb ist genau eine Variable zwingend:

| Variable | Wann nötig |
|---|---|
| `ATA_DATABASE_URL` | **immer** |
| `ATA_FINNHUB_API_KEY` | erst ab Stufe G, Schritt 1 |
| `ATA_EDGAR_CONTACT` | sobald `fundamentals.provider` auf `edgar` steht |
| `ATA_LLM_API_KEY` | erst ab Stufe G, Schritt 2 |
| `ATA_SESSION_SECRET` | erst mit dem Dashboard — heute ohne Wirkung |
| `ATA_NOTIFICATION_TOKEN` | erst ab Stufe H (Telegram, [ADR 0024](adr/0024-benachrichtigungskanal-telegram.md)) |

Die `.env` ist von `.gitignore` ausgeschlossen und darf nie committet werden.

`ATA_EDGAR_CONTACT` ist die Kontaktadresse, die die SEC im `User-Agent`
verlangt — **kein Zugangsdatum**, EDGAR kennt keinen Schlüssel. Sie steht
trotzdem hier und nicht in `config/default.yaml`: Dieses Repository ist
öffentlich, und eine private Mailadresse gehört nicht hinein. Ohne sie
antwortet die SEC mit 403; der Tageslauf bricht deshalb ab, **bevor** der
halbstündige Backfill beginnt, statt danach.

**Seit ADR 0043 hat sich der Finnhub-Abschnitt verschoben.** Host und
Zeitgrenze stehen jetzt unter `finnhub:` statt unter `earnings_filter.finnhub`,
weil sie zwei Endpunkten gehören. Wer eine eigene Konfigurationsdatei über
`ATA_CONFIG_FILE` einsetzt, muss sie nachziehen — der alte Schlüsselort lässt
den Start mit einem Fehler über einen unbekannten Konfigurationsschlüssel
abbrechen, statt still auf Voreinstellungen zurückzufallen.

Stand bis zum 2026-08-30 war die Adresse von Hand in `config/default.yaml`
eingetragen. Wer diesen Zustand auf dem Server noch vorfindet, verwirft die
lokale Änderung und setzt stattdessen die Variable — eine wieder eingefügte
`contact`-Zeile lässt den Start jetzt mit einem Fehler über einen unbekannten
Konfigurationsschlüssel abbrechen.

Dann das Schema:

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
.venv\Scripts\python.exe -m alembic current
```

**Abbruch, wenn:** `alembic current` nicht den **aktuellen Head der
Migrationskette** meldet, oder wenn Alembic mehr als einen Head sieht. Welche
Revision das ist, sagt das Repository selbst — die Anleitung nennt bewusst keine
feste Kennung, weil jede weitere Migration sie überholt:

```powershell
.venv\Scripts\python.exe -m alembic heads
```

Die Ausgabe von `alembic heads` und die von `alembic current` müssen dieselbe
Revision nennen. **Welche Kennung das ist, spielt keine Rolle** — sie ändert
sich mit jeder neuen Migration, und dieses Dokument nennt sie deshalb
absichtlich nicht mehr. Maßgeblich ist allein, dass beide Befehle dasselbe
melden und dass `alembic heads` genau eine Zeile ausgibt.

> **Falle:** Meldet Alembic „Revision … is present more than once" oder mehrere
> Heads, liegen Dubletten im Verzeichnis `migrations/versions/` — typischerweise
> Kopien nach dem Muster `…_backtest_results 2.py`, wie Sync- und Kopierwerkzeuge
> sie anlegen. Sie registrieren dieselbe Revision ein zweites Mal und lassen
> `upgrade head` mit „Multiple head revisions are present" scheitern. Solche
> Dateien sind zu entfernen; `git status` zeigt sie als untracked an.

---

# Stufe C — Trockenlauf ohne TWS

Beweist die Kette Konfiguration → Watchlist → Domain → Datenbank, bevor die TWS
als Fehlerquelle dazukommt.

Zuerst die Watchlist. Sie kontaktiert die TWS nicht und liest nur die Dateien
aus `watchlists/`:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli watchlist
```

Dann die Datenbank durch die Anwendung hindurch:

```powershell
# In einem ersten Fenster:
.venv\Scripts\python.exe -m uvicorn ai_trading_analyst.main:app

# In einem zweiten:
Invoke-RestMethod -Method Get -Uri http://127.0.0.1:8000/api/v1/system/readiness
Invoke-RestMethod -Method Get -Uri http://127.0.0.1:8000/api/v1/analysis-runs
```

`readiness` muss `ready` und `ok` melden — damit ist die Datenbank
nachgewiesen über die Anwendung erreichbar, nicht nur über `psql`. Der `GET`
antwortet auf einer frischen Installation mit einer leeren Seite
(`total: 0`); das ist der Beweis, dass der Lesepfad steht.

> **Diese Stufe erzeugt seit dem 2026-09-01 keinen Analyse-Lauf mehr.** Sie
> tat es über `POST /api/v1/analysis-runs`, und diesen Endpunkt gibt es nicht
> mehr: Er lief mit den Anbietern aus der Konfiguration — auf dem Server also
> den Fixtures — und hätte einen Lauf aus erfundenen Werten in die
> Produktivdatenbank geschrieben, ununterscheidbar von einem echten
> ([ADR 0053](adr/0053-lese-api-kein-lauf-ueber-http.md)). Über die
> Kommandozeile geht es nicht: Die Kommandos `screen` und `dispatch` sind
> IBKR-Kommandos und weisen einen Lauf mit `fixture` ausdrücklich ab
> (Rückgabewert 2).
>
> Die Kette Konfiguration → Watchlist → Domain → PostgreSQL ist damit auf
> diesem Rechner nicht mehr *vor* der TWS bewiesen, sondern erst in Stufe F.
> Geprüft ist sie weiterhin — `backend/tests/integration/test_full_run.py`
> fährt genau diese Kette mit Fixtures gegen ein echtes PostgreSQL, in jedem
> CI-Lauf. Wer den Beweis auch auf dem Server will, braucht dafür ein eigenes
> Kommando; es gibt bewusst keines.

**Abbruch, wenn:** die Watchlist leer ist oder `readiness` nicht `ready`
meldet.

---

# Stufe D — Erster TWS-Kontakt

Die TWS braucht eine **angemeldete Sitzung** und wird nach dem sonntäglichen
Neustart von Hand gestartet ([ADR 0018](adr/0018-kein-windows-autologon.md),
[ADR 0014](adr/0014-ibkr-produktivintegration-freigegeben.md), Einschränkung E2).

Einstellungen → API → Settings:

- **"Enable ActiveX and Socket Clients"** aktivieren.
- **Client-ID 17 freihalten.** Läuft an derselben TWS eine weitere Anwendung,
  braucht jede ihre eigene ID. Seit 2026-12-27 gibt es keine weitere mehr
  ([ADR 0079](adr/0079-tws-ohne-zweite-anwendung.md)).
- **"Read-Only API" aktivieren.** Der Analyzer verbindet sich im Lesemodus und
  braucht keine Orderrechte; der Schalter ist die zweite Sperre neben der im
  Code. Bis 2026-12-27 blieb er aus, weil die Trade Automation Toolbox über
  dieselbe TWS echte Orders übertrug — kommt wieder eine handelnde Anwendung
  dazu, muss er wieder aus (ADR 0079).
- Port 7496 (TWS Live). Paper 7497, IB Gateway 4001 bzw. 4002.

Erster Abruf bewusst mit **einem** Symbol, damit ein Fehler in Sekunden statt in
einer halben Stunde sichtbar wird:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli screen --provider ibkr `
    --source live --symbols AAPL --details --no-pacing
```

`--details` zeigt Schlusskurs, RSI, RSI-MA, EMA5 und EMA20 der letzten Kerze.
**Diese Werte gegen den Chart abgleichen.** Das ist die Gelegenheit, die
freigegebenen Gate-G1-Parameter ([ADR 0010](adr/0010-gate-g1-freigegeben.md))
gegen die Realität zu prüfen, bevor sie in einen Bestand einfließen.

**Abbruch, wenn:** die Indikatorwerte vom Chart abweichen. Dann ist zuerst zu
klären, ob die Kerzenbildung oder die Parametrisierung abweicht — kein Backfill
auf zweifelhafter Rechnung.

---

# Stufe E — Historischer Backfill

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli backfill --provider ibkr
```

IBKR lässt 60 Historienanfragen je zehn Minuten zu und sperrt bei Überschreitung
die Verbindung. Zwischen zwei Anfragen liegen deshalb 11 Sekunden; bei rund 190
Symbolen dauert ein vollständiger Lauf gut eine halbe Stunde. Die TWS muss
durchgehend stehen.

Ein Abbruch ist unkritisch: Das Speichern ist über `(symbol, start)` idempotent,
ein erneuter Start holt nur die Lücke. Aufzuräumen gibt es nichts.

Auf zwei Meldungen achten, die der Backfill selbst ausgibt:

- **Gekürzte Antwort** — die Antwort enthält deutlich weniger Historie als
  angefragt. So kürzt IBKR stillschweigend.
- **Späterer Ansatz** — die Antwort beginnt *später* als der letzte gespeicherte
  Bar. Dann klafft zweifelsfrei eine Lücke dazwischen.

Beides wird gezielt nachgeholt:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli backfill --provider ibkr `
    --symbols AAPL --from 2026-01-01
```

`--from` füllt nur, was fehlt. Bereits gespeicherte Bars bleiben unverändert —
die Ablage lässt Dubletten fallen, damit ein wiederholter Lauf nichts anrichtet.

> **Reichweite des Bestands:** Der erste Lauf holt den konfigurierten Zeitraum
> (`market_data.ibkr.history_duration`, ausgeliefert `1 Y`). Für den täglichen
> Lauf genügt das mit Abstand — der Warm-up braucht 250 Kerzen, also rund 125
> Handelstage. Für die Aussagekraft der Backtest-Kennzahlen ist es weniger, als
> `backtesting.history_years` (5) unterstellt. Wie damit umzugehen ist, steht in
> [ADR 0027](adr/0027-historientiefe-messen-vor-anspruch.md) — gemessen wird
> zuerst, siehe den nächsten Abschnitt. Kein Teil der Inbetriebnahme.

**Abbruch, wenn:** mehr als eine Handvoll Symbole ohne Daten zurückkommt.

## Zwischenschritt: Historientiefe messen (optional)

Kein Abnahmekriterium. Das Kommando beantwortet die offene Frage aus
[ADR 0027](adr/0027-historientiefe-messen-vor-anspruch.md): Wie weit gibt IBKR
die Historie in 15-Minuten-Auflösung überhaupt her? Es **legt nichts ab** und
braucht deshalb keine Datenbank — nur die laufende TWS.

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli history-depth --provider ibkr `
    --symbols AAPL,MSFT,KO
```

Drei Titel genügen, und die Auswahl ist nicht beliebig: Ein lange notierter
Standardwert zeigt die Grenze des Anbieters, eine jüngere Notierung zeigt nur
ihre eigene kurze Börsenhistorie. Ohne `--symbols` nimmt das Kommando die
ersten drei Titel der Watchlist; ausdrücklich genannte Symbole werden dagegen
alle gemessen — die Zahl begrenzt nur `--limit`.

Das Kommando arbeitet sich je Aktie Fenster für Fenster zurück, bis IBKR nichts
mehr liefert. Mit dem ausgelieferten Abstand von 11 Sekunden dauert das für drei
Titel wenige Minuten; die Laufzeitschätzung steht vor dem ersten Abruf am
Bildschirm.

Entscheidend ist die Spalte **Grenze** im Bericht:

| Grenze | Bedeutung |
|---|---|
| `provider_exhausted` | IBKR gab nichts mehr her — das ist die gesuchte Tiefe |
| `no_progress` | IBKR antwortete, kam aber nicht weiter zurück — auch hier ist Schluss |
| `window_limit` | die eigene Reißleine hat gegriffen — die Tiefe ist nur eine **Untergrenze**, mit `--max-windows` höher ansetzen |
| `error` | Abruf gescheitert — ebenfalls nur eine Untergrenze, die Meldung steht darunter |

Das Ergebnis der ersten Messung steht in
[ADR 0028](adr/0028-historientiefe-gemessen.md): mindestens 17,4 Jahre, alle
drei Titel an der Reißleine. `backtesting.history_years: 5` ist damit belegt
und bleibt.

## Zwischenschritt: Tiefen-Backfill (einmalig, Wochenendlauf)

Der Batch aus [ADR 0028](adr/0028-historientiefe-gemessen.md). Er füllt den
Bestand **rückwärts** auf `backtesting.history_years` auf — der tägliche
`backfill` verlängert ihn nach vorn, dieser nach hinten.

Erst ein Probelauf über wenige Titel:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli deepen-history --provider ibkr `
    --symbols AAPL,MSFT
```

Dann die volle Watchlist. **Das dauert rund elf Stunden** — 190 Aktien × 5
Fenster bei 11 Sekunden Abstand und etwa 30 Sekunden Übertragung je Fenster.
Der Lauf gehört auf einen Freitagabend:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli deepen-history --provider ibkr
```

**Ein Abbruch ist unkritisch, und zwar ausdrücklich auch der nächtliche
TWS-Neustart.** Jedes Fenster wird sofort abgelegt; der Ansatzpunkt ist der
älteste gespeicherte Bar und wandert mit jedem Fenster zurück. Ein erneuter
Start setzt genau dort an. Aufzuräumen gibt es nichts.

Ein zweiter Lauf kostet für jede Aktie, die den Zielzeitraum **erreicht hat**,
keine einzige Anfrage: Sie meldet „war schon tief genug". Das Kommando lässt
sich deshalb bedenkenlos wiederholen, solange noch Aktien fehlgeschlagen sind.

Eine Ausnahme, die man kennen muss: Aktien, deren Börsenhistorie **kürzer** ist
als der Zielzeitraum, erreichen ihn nie. Sie kosten bei jedem Wiederholen eine
Anfrage und bleiben dauerhaft in der Liste „Unter dem Zielzeitraum" stehen.
Das ist richtig so — der Lauf kann nicht wissen, ob IBKR morgen mehr liefert —,
aber es heißt: **Nicht wiederholen, bis diese Liste leer ist.** Sie wird es bei
einer jungen Notierung nie. Maßgeblich ist allein die Zeile
„Fehlgeschlagen".

Am Ende auf zwei Zeilen achten:

- **Fehlgeschlagen** — Aktien, bei denen Abruf oder Ablage scheiterten.
  Einfach erneut starten; sie setzen dort an, wo sie aufhörten.
- **Unter dem Zielzeitraum** — Aktien, für die IBKR nicht so weit zurück
  liefert. Bei einer Neuemission erwartbar und **kein Fehler**: Die
  Kennzahlen dieser Aktien tragen ihren tatsächlichen `history_start`.

Der Bestand wächst dabei erheblich — rund 33.000 Bars je Aktie für fünf
Jahre, bei voller Watchlist etwa 6,3 Millionen Zeilen. Für PostgreSQL
unkritisch, aber beim Sichern zu bedenken.

## Zwischenschritt: Datenausschnitt für den Golden Master ziehen (optional)

Ebenfalls kein Abnahmekriterium. Der Golden Master
(`backend/tests/golden`) bewacht das Rechenverfahren von Screener und
Backtest gegen unbeabsichtigte Änderungen. Seine eingefrorenen Bars sind
**erzeugt, nicht gemessen** — der reale Bestand liegt nur hier auf dem
Server. Ein echter Ausschnitt lässt sich danebenlegen:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli export-bars `
    --symbols AAPL,MSFT --output tests\golden\data --since 2025-01-02
```

Das Kommando liest nur; der Bestand bleibt unverändert. Je Symbol entsteht
eine `<symbol>.bars.csv`. Danach einmalig aufzeichnen und beides committen —
**auf einem kleinen Branch mit Pull Request**, nicht direkt: `dev` ist
geschützt ([ADR 0031](adr/0031-merge-schutz-aktiv.md)), ein Commit darauf
würde beim Push abgewiesen:

```powershell
$env:ATA_GOLDEN_MASTER_RECORD = "1"
.venv\Scripts\python.exe -m pytest tests\golden
Remove-Item Env:\ATA_GOLDEN_MASTER_RECORD
```

Die Reihe muss über 250 Kerzen hinausreichen — darunter antwortet die
Kandidatenprüfung ausnahmslos mit `UNKNOWN_DATA_INCOMPLETE`, und die
Aufzeichnung enthielte nichts. Ein Test hält das fest.

## Zwischenschritt: Contract-Antworten einfrieren (einmalig, A2-M7)

Ebenfalls kein Abnahmekriterium — aber der Schritt, der eine ganze
Fehlerklasse abdeckt, die heute niemand bemerken würde: **die stille
Formatänderung eines Anbieters.** Alle Adaptertests laufen gegen
selbstgeschriebene Antworten. Benennt Finnhub morgen ein Feld um, sind sie
weiterhin grün, und der Tageslauf liefert `INSUFFICIENT_DATA`. Für EDGAR ist
je eine echte Antwort eingefroren
(`backend/tests/unit/infrastructure/edgar/data/`); für Finnhub und die
IBKR-Optionskette fehlt sie.

Die Dateien werden hier auf dem Server gezogen, weil hier die Zugänge liegen
— und wie beim Golden Master **auf einem kleinen Branch mit Pull Request**,
nicht direkt auf `dev` ([ADR 0031](adr/0031-merge-schutz-aktiv.md)).

### Die beiden Finnhub-Antworten

Reines HTTP, also genügt `curl.exe`. Der Schlüssel steht seit
[ADR 0044](adr/0044-geheimnisse-an-der-log-senke-schwaerzen.md) im Kopf, nicht
in der Adresse — er landet damit **weder in der Datei noch in der
Kommandohistorie der Shell**. `-o` statt einer Umleitung, damit die Bytes
unverändert ankommen.

> **Der Schlüssel steht in der `.env`, nicht in der Umgebung der Shell.** Die
> Anwendung liest ihn über `Secrets`; `curl` tut das nicht. Ohne die erste
> Zeile unten geht ein **leerer** Header hinaus, und Finnhub antwortet
> `{"error":"Please use an API key."}` — in die Zieldatei, nicht auf den
> Bildschirm. Am 2026-09-01 auf dem Server genau so passiert.

```powershell
$env:ATA_FINNHUB_API_KEY = (Select-String -Path ..\.env `
    -Pattern '^\s*ATA_FINNHUB_API_KEY\s*=\s*(.+)$').Matches[0].Groups[1].Value.Trim().Trim('"').Trim("'")

$ziel = "tests\unit\infrastructure\finnhub\data"
New-Item -ItemType Directory -Force -Path $ziel | Out-Null
$von = (Get-Date).ToString("yyyy-MM-dd")
$bis = (Get-Date).AddDays(90).ToString("yyyy-MM-dd")

curl.exe -s -H "X-Finnhub-Token: $env:ATA_FINNHUB_API_KEY" `
    -o "$ziel\calendar-earnings-AAPL.json" `
    "https://finnhub.io/api/v1/calendar/earnings?symbol=AAPL&from=$von&to=$bis"

curl.exe -s -H "X-Finnhub-Token: $env:ATA_FINNHUB_API_KEY" `
    -o "$ziel\recommendation-AAPL.json" `
    "https://finnhub.io/api/v1/stock/recommendation?symbol=AAPL"
```

Beide Dateien vor dem Commit **ansehen** (`Get-Content`): Enthält der Kalender
im gewählten Fenster keinen Termin, ist die Liste leer — dann ist die
Aufzeichnung wertlos und das Fenster gehört verlängert oder ein anderes Symbol
gewählt. Und ein `-s`-`curl` schreibt auch eine Fehlerantwort klaglos in die
Datei; sie fällt nur beim Hinsehen auf.

### Die IBKR-Optionskette

Für die TWS gibt es kein `curl`. Der Mitschnitt hängt deshalb im Programm
zwischen Adapter und Schnittstelle und schreibt weg, was auf die drei Abrufe
zurückkam. Er ist **passiv**: Ein Lauf mit `--record` und einer ohne liefern
dieselbe Analyse.

Bei laufender TWS, im Fenster zwischen 12:50 und 14:50 New Yorker Zeit —
außerhalb liefert der Live-Modus keine Greeks mehr:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli options --symbol AAPL `
    --provider ibkr --market-data-provider ibkr `
    --record tests\unit\infrastructure\ibkr\data\optionskette-AAPL.json
```

Bricht der Lauf ab, weil kein Verfallstermin im Fenster liegt, entsteht die
Datei trotzdem — dann mit der Terminliste und ohne Notierungen. Auch das ist
ein brauchbarer Fall, aber kein vollständiger: Für den Contract-Test wird
eine Aufzeichnung **mit** `option_quotes` gebraucht.

Die Datei enthält Kurse und Kontraktdaten eines öffentlich gehandelten
Papiers — nichts Kontobezogenes, keine Zugangsdaten, keine Order.

## Zwischenschritt: Reichweite des Handelskalenders messen (optional)

Kein Abnahmekriterium, sondern die Messung, die die Entscheidung E4 getragen
hat. Sie ist gefallen: Der Kalender reicht nicht, die Wochentagsnäherung
bleibt ([ADR 0030](adr/0030-wochentagsnaeherung-bleibt.md)). Das Kommando
bleibt trotzdem — IBKRs Fenster ist eine Eigenschaft des Anbieters, keine
Naturkonstante, und die Messung lässt sich damit ohne Aufwand wiederholen.

Der Earnings-Filter zählt Handelstage bis zum nächsten
Termin heute über eine **Wochentagsnäherung**: Montag bis Freitag gelten als
Handelstage, Börsenfeiertage bleiben unberücksichtigt
([ADR 0020](adr/0020-earnings-filter-status-und-handelstagskalender.md), L2/L3). Die Näherung
zählt damit zu hoch — der Termin erscheint weiter weg, und der Filter
schließt seltener aus, als er sollte.

Ob der echte Kalender sie ersetzen kann, hängt an einer einzigen Zahl:
Reicht IBKRs `liquidHours` so weit voraus wie das Ausschlussfenster?

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli calendar-reach --provider ibkr
```

Das Kommando liest nur; es braucht keine Datenbank und legt nichts ab.
Gefragt wird stellvertretend das erste Symbol der Watchlist — die
Handelszeiten gelten für die Börse, nicht für das einzelne Papier. Mit
`--symbols AAPL` lässt sich ein anderes wählen.

Gebraucht werden **elf** künftige Handelstage, nicht zehn: Der Filter
schließt aus bis einschließlich 20 Kerzen, die Entscheidung fällt also erst
einen Handelstag danach. Die Schlusszeile sagt, ob der Kalender so weit
reicht. Meldet sie zusätzlich ein „ABER", reicht er für die
Ausschlussentscheidung, aber nicht für die Zahl `candles_until_earnings`,
die auch für nicht ausgeschlossene Titel gespeichert wird.

**Gemessen am 2026-08-24** (Referenzkontrakt NVDA): vier künftige
Handelstage gegen elf gebrauchte. Ein abweichendes Ergebnis wäre ein neues
ADR, kein Nachtrag zu ADR 0030.

## Zwischenschritt: Chartauswertung gegenprüfen (optional)

Kein Abnahmekriterium, sondern eine Gelegenheit. Sobald der Bestand steht,
lässt sich die deterministische Chartauswertung für einzelne Symbole ansehen
([ADR 0025](adr/0025-deterministische-chartauswertung-und-zonen.md)):

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli technical --provider ibkr `
    --symbols AAPL,MSFT
```

`--provider ibkr` ist nötig: Ausgeliefert steht `market_data.provider` auf
`fixture`, und der Fixture-Anbieter kennt nur seine eigenen Kunstsymbole —
ohne die Übersteuerung bricht das Kommando mit einem entsprechenden Hinweis
ab. Wie bei `backfill` und `backtest` wird der Anbieter bewusst nicht
stillschweigend umgestellt.

Ausgegeben werden die wirksamen Zonenparameter, Trend, RSI, Lage zu
EMA5/EMA20, ATR, die jüngsten Hoch- und Tiefpunkte und die Unterstützungs-/
Widerstandszonen mit Spanne, Stärke, Berührungszahl, letzter Bestätigung und
Abstand zum Kurs.

Das Kommando rechnet ausschließlich auf dem gespeicherten Bestand, nie gegen
die TWS — die TWS muss also **nicht** laufen, und es kann nichts stören. Ein
Symbol muss aber in der Watchlist stehen **und** über `backfill` gefüllt
sein; passt kein einziges, zeigt das Kommando die verfügbaren Symbole an.

Die Zonenparameter in `config/default.yaml` (Abschnitt `technical_analysis`)
sind bewusst Konventionen und keine gemessenen Optima. Wer die Zonen neben dem
Chart in der TWS betrachtet und sie für zu breit, zu eng oder zu zahlreich
hält, zieht `zone_tolerance_pct`, `min_touches` oder `max_zones_per_side`
entsprechend nach. Ein neuer Lauf zeigt die Wirkung sofort; gespeicherte
Ergebnisse bleiben davon unberührt — sie führen ihre eigenen Parameter mit.

Worauf beim Vergleich zu achten ist:

- **Zonen überlappen einander nicht.** Tun sie es doch, stimmt etwas nicht.
- **Die Stärke folgt der Zahl der Wendepunkte**, nicht der Berührungen. Eine
  Zone mit einem Wendepunkt und vielen Berührungen ist eine Preisregion, die
  der Kurs durchläuft — sie soll `WEAK` sein.
- Ein nie wieder angelaufenes Verlaufshoch bildet **keine** Zone
  (`min_touches`). Es steht als „jüngstes Hoch" in derselben Ausgabe.
- Eine Zone mit **einem** Wendepunkt und vielen Berührungen ist bekanntes
  Rauschen in Kursnähe — der Kurs läuft dort durch, statt umzukehren. Sie ist
  als `WEAK` gekennzeichnet, belegt aber einen Platz je Seite. Siehe ADR 0025,
  „Negativ / offen".

### Die KI-Einordnung dazu

Mit `--interpret` ordnet der Technical Agent dieselbe Auswertung qualitativ
ein ([ADR 0026](adr/0026-technical-agent-ki-einordnung.md)):

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli technical --provider ibkr `
    --symbols AAPL,MSFT --interpret --agent-provider anthropic --show-prompt
```

`--agent-provider` ist bewusst getrennt von `--provider`: Letzteres steuert
die Marktdaten, Ersteres das Sprachmodell. Ausgeliefert steht
`technical_agent.provider` auf `fixture`; ohne die Übersteuerung läuft eine
Attrappe, die immer dasselbe antwortet — nützlich als Rauchtest der
Verdrahtung, aussagelos für den Inhalt. `none` liefert stattdessen die
gekennzeichnete Lücke des abgeschalteten Agenten. Mit `anthropic` kostet jeder Aufruf
Geld; das Protokoll weist Token und geschätzte Kosten je Symbol aus.

`--show-prompt` gibt aus, was dem Modell übergeben wurde. Es lohnt sich beim
ersten Mal: Man sieht schwarz auf weiß, dass dort nur der fertige Snapshot
steht — keine Rohkerzen, keine Signale, kein Earnings- oder
Research-Ergebnis.

Worauf beim Vergleich zu achten ist:

- **Die Einordnung darf keiner Zahl widersprechen**, die darüber steht. Ein
  als stark beschriebener Trend bei `Trend: SIDEWAYS` ist ein Prompt-Fehler,
  kein Geschmacksurteil.
- **Eine `WEAK`-Zone mit vielen Berührungen darf nicht als starker Halt
  gelesen werden.** Genau dafür steht die Auslegungsregel im Prompt; greift
  sie nicht, gehört sie geschärft.
- **Steht bei Chance/Risiko `NOT_ASSESSABLE`, während oben eine Zahl steht**,
  stimmt etwas nicht. Umgekehrt setzt der Adapter `NOT_ASSESSABLE` selbst
  durch, wenn die Zahl fehlt — das ist Absicht und kein Fehler.
- Es dürfen **keine Zahlen im Fazit** auftauchen, die nicht in der
  Modelleingabe stehen.

### Zwischenschritt: `temperature=0` verifizieren (optional, einmalig)

Offener Punkt E12 ② aus dem Audit vom 2026-08-23. ADR 0026 hält fest, dass
zwei Läufe auf identischer Eingabe für AAPL einmal `MEDIUM` und einmal `HIGH`
als Fehlsignalrisiko ergaben, bei Konfidenz 0,55 und 0,65 — **aber mit drei
verschiedenen Prompt-Fassungen.** Sie waren damit nicht vergleichbar.

Zwei aufeinanderfolgende Läufe mit derselben Fassung zeigen es:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli technical --provider ibkr `
    --symbols AAPL --interpret --agent-provider anthropic
.venv\Scripts\python.exe -m ai_trading_analyst.cli technical --provider ibkr `
    --symbols AAPL --interpret --agent-provider anthropic
```

Zu vergleichen sind die sechs Einstufungen und die Konfidenz. Die API sagt
keine bitgleiche Ausgabe zu — „reproduzierbar genug" trifft es, nicht
„deterministisch". Das Ergebnis gehört als `### Nachtrag` in ADR 0026, so oder
so: Auch „stabil" ist ein Messergebnis.

Kosten: zwei Aufrufe des günstigen Modells, zusammen rund einen Cent.

---

# Stufe F — Erster Tageslauf und Aufgabenplanung

An einem Handelstag **zwischen 12:50 und 14:50 New Yorker Zeit** von Hand.
Beide Grenzen sind echt: Vor 12:50 ist der Sicherheitspuffer nach Kerzenschluss
noch nicht abgelaufen und der Lauf meldet „zu früh" (Rückgabewert 0, aber ohne
Ergebnis); nach 14:50 ist die Nachholfrist
(`scheduler.max_catch_up_seconds`, zwei Stunden) abgelaufen, und der Lauf endet
mit Rückgabewert 1 samt Überfälligkeitsmeldung.

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli dispatch --provider ibkr
echo $LASTEXITCODE
```

Erwartet: Rückgabewert 0 und ein neuer Analyse-Lauf in der Datenbank.
Anschließend **denselben Aufruf ein zweites Mal** — er muss sofort und ohne
zweiten Lauf enden. Das prüft die Idempotenz über `dispatcher_runs`.

## Eintrag in der Windows-Aufgabenplanung

Das ist die **einzige Stelle im ganzen System mit einer deutschen Uhrzeit**, und
sie steht bewusst hier und nicht im Code.

| Feld | Wert |
|---|---|
| Trigger | Täglich, Mo–Fr, Beginn **17:30**, Wiederholung alle **15 Minuten** für **4 Stunden** |
| Programm | `C:\...\backend\.venv\Scripts\python.exe` |
| Argumente | `-m ai_trading_analyst.cli dispatch --provider ibkr` |
| Starten in | `C:\...\backend` |

Die Argumente wachsen mit den Stufen G und H mit; der vollständige
produktive Befehl steht **nur** im Stufe-H-Block „In die Aufgabenplanung
übernehmen", der tatsächlich geschaltete Stand im Abschnitt Betriebszustand.

Das Fenster ist absichtlich großzügig: 12:50 New Yorker Zeit liegen normalerweise
auf 18:50 unserer Zeit, in den zwei bis drei Wochen, in denen die USA und Europa
an verschiedenen Tagen umstellen, aber auf 17:50. Beide Fälle liegen darin.

Der Auslöser ist dumm, das Programm entscheidet: Der Dispatcher rechnet in
`America/New_York`, holt Feiertage und verkürzte Handelstage aus IBKRs
Handelszeiten und endet an den meisten Starts nach wenigen Millisekunden.

## Rückgabewerte

| Wert | Bedeutung |
|---|---|
| 0 | Lauf durchgeführt — oder nichts zu tun (zu früh, kein Handelstag, bereits erledigt) |
| 1 | Versucht und gescheitert (Daten unvollständig, TWS nicht erreichbar), oder Nachholfrist abgelaufen |
| 2 | Konfigurations- oder Umgebungsfehler; erneutes Starten hilft nicht |
| 130 | Abgebrochen |

„Nichts zu tun" ist bewusst 0: Bei 15-Minuten-Takt wäre alles andere ein
Protokoll voller Fehlschläge, in dem der echte nicht mehr auffiele. Die
Aufgabenplanung meldet damit nur, was wirklich schiefging.

> **Die 2 hat einen zweiten Absender: `argparse`.** Ein fehlerhafter
> Argumentstring — ein Schalter ohne seinen Wert, ein Tippfehler im Namen —
> endet ebenfalls mit 2, und zwar **bevor eine einzige Zeile dieses Programms
> läuft**. In der Spalte „Letztes Ausführungsergebnis" ist das von einem
> echten Konfigurationsfehler nicht zu unterscheiden, und die Begründung geht
> nach `stderr`, das unter der Aufgabenplanung ins Leere läuft.
>
> Am 2026-09-22 stand `--log-file` ohne Pfad in den Argumenten. Ergebnis:
> rund 17 Startversuche zwischen 11:30 und 15:30, keine Zeile in
> `dispatcher_runs`, keine Meldung — ein verlorener Handelstag, lautlos.
>
> **Nach jeder Änderung an den Argumenten den vollständigen String einmal von
> Hand ausführen** und `$LASTEXITCODE` ansehen. Eine 2 heißt dann: Er ist nie
> bei diesem Programm angekommen. Von Hand steht die Begründung auf der
> Konsole.

**Abnahmekriterium:** Ein vollständiger Handelstag ohne manuellen Eingriff.

---

# Stufe G — Produktive Anbieter

Erst wenn Stufe F über mindestens einen Handelstag trägt. **Alle sechs**
Analyseanbieter stehen in `config/default.yaml` auf `fixture` und werden **nicht
dort** umgestellt: Der produktive Schalter gehört in die Argumente der
Aufgabenplanung, damit ein `git pull` auf dem Server keinen lokalen Diff
vorfindet.

| Anbieter | Schalter | Braucht | Kosten je Kandidat |
|---|---|---|---|
| Earnings-Termine | `--earnings-provider finnhub` | `ATA_FINNHUB_API_KEY` | keine |
| Fundamentaldaten | `--fundamentals-provider edgar` | `ATA_EDGAR_CONTACT` | keine |
| Analystenempfehlungen | `--ratings-provider finnhub` | `ATA_FINNHUB_API_KEY` | keine |
| Optionsanalyse | `--options-provider ibkr` | TWS + Optionsmarktdaten-Abo ([ADR 0048](adr/0048-optionsanalyse-im-tageslauf.md)) | keine |
| Technical Agent | `--technical-agent-provider anthropic` | `ATA_LLM_API_KEY` | ~0,005 USD |
| Research Agent | `--research-provider anthropic` | `ATA_LLM_API_KEY` | ~0,52–0,58 USD |

**Jeder weggelassene Schalter lässt seinen Berichtsabschnitt auf den
Fixture-Werten stehen** — und die sehen dort wie ein Ergebnis aus, nicht wie
eine Lücke. Die Fixture-Fundamentaldaten liefern für jedes Symbol dieselben
erfundenen Zahlen; erkennbar sind sie nur an der offensichtlich unechten
Vorgangsnummer `0000000000-00-000000`. Die Fixture-Analystenempfehlungen
verraten sich an der Quelle `fixture` am Ergebnis.

Für die zwei LLM-Agenten gibt es als dritten Wert **`none`**
([ADR 0051](adr/0051-research-im-dauerbetrieb-abgeschaltet.md)): Er schaltet
den Agenten bewusst ab — der Abschnitt erscheint als gekennzeichnete Lücke
(`UNAVAILABLE`, Grund `provider_disabled`) statt als Fixture-Schein-Ergebnis,
der Score gewichtet die fehlende Komponente um. Kostet nichts, braucht keinen
Schlüssel. Das ist der richtige Wert für einen Scharfbetrieb, der einen der
beiden Modellaufrufe nicht bezahlen will; `fixture` ist es nicht.

Die drei kostenlosen Schalter — Earnings, Fundamentaldaten und
Analystenempfehlungen — können zusammen eingeschaltet werden; die beiden
ersten teilen sich sogar den Finnhub-Schlüssel. Die beiden Modellaufrufe
lohnen einzeln: Der Technical Agent kostet rund einen halben Cent je
Kandidat, der Research Agent das Hundertfache.

## Schritt 1 — Earnings-Termine über Finnhub

> **Erst die Aufgabenplanung anhalten.** Seit Stufe F läuft sie alle 15 Minuten
> und hat den Tageslauf um diese Uhrzeit meistens schon erledigt. Ein manueller
> Aufruf endete dann mit „bereits erledigt" und Rückgabewert 0, ohne Finnhub
> auch nur anzufassen — der Schritt sähe grün aus und hätte nichts geprüft.

`ATA_FINNHUB_API_KEY` setzen, die Aufgabe in der Aufgabenplanung deaktivieren,
dann im Fenster zwischen 12:50 und 14:50 New Yorker Zeit von Hand:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli dispatch --provider ibkr `
    --earnings-provider finnhub
```

Ist der Tageslauf bereits erledigt, hilft nur der nächste Handelstag — ein
erledigter Lauf wird nicht wiederholt, und das ist beabsichtigt.

Danach die Aufgabe mit dem ergänzten Argument wieder aktivieren.

Quelle und akzeptierte Einschränkungen stehen in
[ADR 0017](adr/0017-finnhub-fuer-earnings-und-ratings.md), das Statusmodell in
[ADR 0020](adr/0020-earnings-filter-status-und-handelstagskalender.md). Die
kostenlose Stufe genügt.

Ein fehlender oder leerer Schlüssel bricht den Lauf **vor** dem Backfill ab
(Rückgabewert 2). Das ist Absicht: Erst dahinter bemerkt, hätte er eine halbe
Stunde lang Daten geholt und dann einen Abend voller degradierter Kandidaten
erzeugt.

## Schritt 1b — Analystenempfehlungen über Finnhub

Derselbe Schlüssel, derselbe Host, ein zweiter Endpunkt
([ADR 0043](adr/0043-analystenempfehlungen-statt-kurszielen.md)). Kostenlos,
kein Modellaufruf — deshalb zuerst die Einzelprobe, die **keine**
Aufgabenplanung anzuhalten braucht:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli ratings --symbol AAPL `
    --provider finnhub
```

Erwartet werden bis zu vier Monatsstände mit der Verteilung `S-Buy` bis
`S-Sell`. Kommt `UNKNOWN` mit Grund `no_coverage`, führt Finnhub das Symbol
nicht — das ist **kein Fehler** und wird auch nicht als „keine Meinung"
gewertet; der Berichtspunkt fehlt dann begründet.

**Kursziele erscheinen nicht und werden nicht kommen.** Der Endpunkt dafür ist
kostenpflichtig, und keine Score-Komponente braucht sie (ADR 0043).
Berichtspunkt 9 bleibt deshalb dauerhaft „eingeschränkt".

Danach in die Argumente der Aufgabenplanung übernehmen:
`--ratings-provider finnhub`.

## Schritt 2 — Research Agent über Anthropic

> **Der Dauerbetrieb fährt seit dem 2026-09-01 `--research-provider none`**
> (Kostenentscheidung, siehe Betriebszustand). Dieser Schritt bleibt die
> **Einzelprobe** — und der Weg für den, der die Recherche später dauerhaft
> scharf schalten will: in Stufe H `none` durch `anthropic` ersetzen
> (~0,52–0,58 USD je Kandidat mit freiem Earnings-Fenster).

Zuerst eine **Einzelprobe** mit sichtbarer Kostenschätzung, nicht gleich der
ganze Lauf:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli research --provider anthropic `
    --symbol AAPL
```

Ein echter Aufruf kostet Geld. Das Budget je Aktie steht in `config/default.yaml`
unter `research` und ist in [ADR 0023](adr/0023-research-agent-zitierarchitektur.md)
begründet; die Notbremse zwischen zwei Anfragen ist
`max_input_tokens_per_symbol`.

Wer nach der Einzelprobe dauerhaft scharf schalten will, ersetzt im
Aufgabenplanungs-Eintrag aus Stufe H `--research-provider none` durch
`--research-provider anthropic` — nichts sonst ändert sich.

---

# Stufe H — Benachrichtigungskanal (F10)

Kann unabhängig von Stufe G eingerichtet werden, sobald Stufe F über mindestens
einen Handelstag getragen hat. Kanal, Trennung von Geheimnis und Adresse sowie
die Fehlerisolation stehen in
[ADR 0024](adr/0024-benachrichtigungskanal-telegram.md).

### Bot anlegen

In Telegram mit **@BotFather** chatten, `/newbot` senden, Namen vergeben. Die
Antwort enthält den Bot-Token (`123456789:AAExxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`)
— das ist das Geheimnis.

### Chat-ID ermitteln

Dem neuen Bot in Telegram eine beliebige Nachricht schreiben, dann:

```powershell
Invoke-RestMethod -Uri "https://api.telegram.org/bot<TOKEN>/getUpdates"
```

Die Antwort enthält `message.chat.id` — das ist **kein Geheimnis**, nur eine
Adresse, und gehört in `--telegram-chat-id`, nicht in `.env`.

### Geheimnis setzen und Einzelprobe

`ATA_NOTIFICATION_TOKEN` in der `.env` setzen. Der Dispatcher selbst eignet
sich **nicht** für die Probe: Er erreicht die Meldelogik nur bei einem
überfälligen Lauf, und den gibt es bei einer frisch aufgesetzten
`dispatcher_runs`-Tabelle nicht — an einem Tag ohne fälligen oder offenen Lauf
endet `dispatch` schon bei der Handelstagsprüfung, ohne den Kanal je
anzufassen. Stattdessen den Kanal direkt ansprechen:

```powershell
.venv\Scripts\python.exe -c "from ai_trading_analyst.config import NotificationsConfig, TelegramConfig, Secrets; from ai_trading_analyst.infrastructure.notifications import build_notifier; build_notifier(NotificationsConfig(channel='telegram', telegram=TelegramConfig(chat_id='<CHAT_ID>')), Secrets()).send('Testmeldung', 'Einzelprobe Stufe H.')"
```

**Abbruch, wenn:** die Nachricht nicht in Telegram ankommt, oder der Aufruf mit
einem Fehler endet, bevor überhaupt etwas versucht wurde — dann fehlt
`ATA_NOTIFICATION_TOKEN` oder die Chat-ID, und der Fehler benennt, welches.

### In die Aufgabenplanung übernehmen

```
-m ai_trading_analyst.cli dispatch --provider ibkr --earnings-provider finnhub --fundamentals-provider edgar --ratings-provider finnhub --options-provider ibkr --technical-agent-provider anthropic --research-provider none --notification-channel telegram --telegram-chat-id <CHAT_ID> --dashboard-export cloudflare --log-file var/logs/tageslauf.log
```

> **`--log-file` braucht seinen Pfad.** Der Schalter allein ist kein
> Schalter — er erwartet ein Argument, und ohne dieses bricht `argparse` mit
> Rückgabewert 2 ab, **bevor dieses Programm läuft**. Siehe den Kasten unter
> „Rückgabewerte": Genau das hat am 2026-09-22 einen Handelstag gekostet.

`--research-provider none` ist Absicht, kein vergessener Schalter: Die
Recherche ist der einzige teure Modellaufruf und bleibt im Dauerbetrieb
bewusst abgeschaltet (Beschluss vom 2026-09-01, siehe Betriebszustand) —
ihr Berichtspunkt erscheint als gekennzeichnete Lücke, nicht als
Fixture-Schein-Ergebnis. Scharf schalten: `none` durch `anthropic` ersetzen.

Dies ist die **einzige Stelle mit dem vollständigen Befehl** — die
Stufe-F-Tabelle zeigt bewusst nur den Ausgangszustand, und welcher Stand
tatsächlich geschaltet ist, sagt der Abschnitt Betriebszustand.

Zwei Arten von Meldungen kommen künftig an:

- **Ausgefallener Lauf** — Handelstag, Kerzenzeitpunkt, Ursache. Keine Kurse,
  keine Analyseergebnisse (ADR 0024).
- **Erfolgreicher Lauf** — Anzahl der Kandidaten, der Link zum Lauf im
  Dashboard, je Kandidat Symbol, Wende-Punkte, Zahl der Kaufsignale,
  **beide Scores und die Empfehlungsstufe**, das Fehlsignalrisiko als Stufe,
  der Hinweis auf einen unbekannten Berichtstermin und der Put-Vorschlag.
  Sortiert nach Swing-Score absteigend, damit bei einer Kürzung die besten
  Kandidaten stehen bleiben.
  Genannt werden nur Kandidaten **ab drei Wende-Punkten**
  ([ADR 0081](adr/0081-meldung-ab-drei-wendepunkten.md)); alle anderen sind
  gespeichert und stehen im Dashboard unter „Nicht gemeldet, zu wenige
  Wende-Punkte“. Die Schwelle steht in `notifications.min_turning_points`.
  Was sonst in der Meldung steht und was nicht, legen
  [ADR 0055](adr/0055-put-vorschlag-und-signalzahl-in-der-ergebnismeldung.md) und
  [ADR 0065](adr/0065-oberflaechen-build-im-exportschritt-und-dashboard-link.md)
  fest.

Ein Lauf ohne Kandidaten ab der Schwelle meldet sich nicht, solange
`notifications.send_when_no_candidates` auf `false` steht. Nach der Messung in
ADR 0081 trifft das etwa jeden vierten Handelstag.

---

# Stufe I — Der Analysebericht

Voraussetzung: Stufe F ist durch, es gab mindestens einen Lauf mit
Kandidaten.

Zuerst die Migration, sonst bricht der erste Lauf beim Speichern ab:

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
```

Dann die Lauf-ID heraussuchen und den Bericht ansehen:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli report --run <lauf-id>
```

Die Lauf-ID steht in der Ausgabe des Tageslaufs („Analyse-Lauf <id>: …") und
in der Tabelle `analysis_runs`.

`--symbol AAPL` zeigt nur einen Kandidaten, `--format json` das gespeicherte
Dokument unverändert, `--output <datei>` schreibt statt zu drucken. Der volle
Text eines Kandidaten umfasst mehrere hundert Zeilen — das ist der
vollständige Bericht aus Doc 10, Paragraph 6.12, kein Auszug.

Worauf beim ersten Mal zu achten ist:

- **Alle achtzehn Punkte müssen erscheinen**, durchnummeriert. Seit Sprint 5
  sind auch Put-Strategien, beide Scores und die Empfehlung gefüllt; im
  Dauerbetrieb steht dafür Punkt 8 (Nachrichten) als gekennzeichnete Lücke
  mit Grund `provider_disabled` — die Recherche läuft bewusst abgeschaltet
  ([ADR 0051](adr/0051-research-im-dauerbetrieb-abgeschaltet.md)).
- **Punkt 5 muss eine Signalstatistik tragen.** Ist er leer, reichte die
  Historie im Betrachtungsfenster nicht — dann fehlt ein Backfill.
- **Punkt 1 sollte den Unternehmensnamen nennen.** Fehlt er, führt das
  SEC-Symbolverzeichnis das Symbol nicht; bei Nicht-US-Titeln ist das
  erwartbar.
- **Kein Punkt darf leer sein, ohne dass darunter eine Begründung steht.**

**Abbruch, wenn:** der Befehl „Kein Lauf mit der ID …" meldet — dann ist die
ID falsch. „Keine Berichte zu Lauf … — 0 Kandidaten" ist dagegen kein Fehler,
sondern ein Lauf ohne Treffer.

---

# Stufe J — Das Dashboard

Erst wenn Stufe I trägt: Das Dashboard zeigt gespeicherte Läufe und
Berichte, es erzeugt keine. Es ist **ausschließlich im eigenen Netz
erreichbar** — keine Portweiterleitung am Router, keine Anmeldung
([ADR 0049](adr/0049-dashboard-mvp-nur-lan.md)).

## Schritt 1 — Node prüfen oder installieren

```powershell
node --version
npm --version
```

Node läuft **nicht als Dienst** — es gibt keinen dauerhaften Node-Prozess und
keinen zweiten Port ([ADR 0052](adr/0052-dashboard-als-statischer-export.md)).
Es wird aber an zwei Stellen gebraucht: zum **Bauen** der Oberfläche, und seit
Stufe L **im Tageslauf**, wo der Exportschritt den Datenbaum mit `wrangler`
zum Anbieter sendet (Nachtrag zu ADR 0052 vom 2026-09-18). Ohne Node gibt es
keinen Export und der Baum bleibt liegen — die API und der Tageslauf laufen
aber weiter.

**Gebraucht wird Node 22 (LTS) — dieselbe Hauptversion, mit der die CI baut**
(`.github/workflows/ci.yml`, Job „Frontend"; `@types/node` im
`package.json` steht ebenfalls auf 22). Mit einer anderen Hauptversion zu
bauen hieße, einen Export auszuliefern, den die CI nie geprüft hat.

**Innerhalb von 22 mindestens 22.19.0.** So viel verlangen `wrangler`
(seit 4.173, eingesetzt ist 4.177) und das mitgebrachte `undici` 8 (Stand
2026-12-27, `npm audit fix`). Eine ältere 22er-Fassung **bricht den Bau
nicht ab**: `npm ci` warnt nur (`EBADENGINE`), und `npm run build` braucht
`undici` gar nicht. Scheitern würde erst der Upload im Tageslauf: Der
Exportschritt startet `wrangler` am Starter vorbei, der die Fassung sonst
prüfen würde (`wrangler_befehl` in `infrastructure/publishing/upload.py`),
und `undici` bricht dann beim Laden mit `Cannot read properties of
undefined (reading 'bind')` ab — ihm fehlt `zlib.createZstdDecompress`.
Dasselbe gilt für Node 23 bis 23.7, obwohl die Zahl größer ist. Zeigt
`node --version` weniger als 22.19, die Installation unten erneut
ausführen; sie holt die jüngste 22er-LTS-Fassung.

Fehlt Node, holt das folgende die jüngste 22er-LTS-Fassung und installiert
sie still:

```powershell
$ProgressPreference = 'SilentlyContinue'
$ziel = "$env:TEMP\node-installer.msi"

$index = Invoke-RestMethod https://nodejs.org/dist/index.json -UseBasicParsing
$fassung = ($index | Where-Object { $_.version -like 'v22.*' -and $_.lts })[0].version
Invoke-WebRequest "https://nodejs.org/dist/$fassung/node-$fassung-x64.msi" `
    -OutFile $ziel -UseBasicParsing
Start-Process msiexec.exe -Wait -ArgumentList "/i `"$ziel`" /qn /norestart"
```

**Danach ein neues PowerShell-Fenster öffnen:** Der Installer setzt `PATH`,
und die laufende Sitzung kennt ihn nicht.

## Schritt 2 — Export bauen

```powershell
cd C:\...\frontend
npm ci
npm run build
```

Ergebnis ist der Ordner `frontend\out`. Er ist nicht eingecheckt und
entsteht auf jedem Rechner neu.

> **`index.html` nicht per Doppelklick öffnen.** Der Browser lädt sie dann
> als `file://`, und die Seite verweist auf ihre JavaScript-Bündel unter
> `/_next/static/…` — absolute Pfade, die dort ins Leere zeigen. React startet
> nie, und die Seite bleibt **dauerhaft** bei „Wird geladen …" stehen, ohne
> Fehlermeldung: Was zu sehen ist, ist der vorgerenderte Ausgangszustand. Es
> lädt nicht lange, es lädt gar nicht. Auch die API wäre von dort nicht
> erreichbar — es gibt keine Herkunft, die auf sie zeigt. Der Export gehört
> hinter den Dienst aus Schritt 3.

## Schritt 3 — Dienst zur Probe starten

```powershell
cd C:\...\backend
.venv\Scripts\python.exe -m uvicorn ai_trading_analyst.main:app --host 0.0.0.0 --port 8000
```

`ai_trading_analyst.main:app` ist der richtige Einstiegspunkt und nicht
`presentation.api.app:create_app`: Nur der Weg über `build_app()` verdrahtet
Datenbank **und** Dashboard-Ordner. Die Fabrik direkt gestartet, liefert eine
API ohne beides.

Dann lokal `http://127.0.0.1:8000/` öffnen. Die Tagesübersicht muss den
letzten Lauf zeigen; `http://127.0.0.1:8000/api/v1/system/readiness` muss
`ready` melden. Bleibt die Seite leer, sagt die Readiness, auf welcher Seite
es klemmt.

> `--host 0.0.0.0` bindet an **alle** Schnittstellen. Das ist der Preis
> dafür, dass die Adresse des Servers per DHCP wechseln darf; abgeschirmt
> wird über die Firewallregel aus Schritt 4 und darüber, dass am Router kein
> Port weitergeleitet ist. Wer eine feste Adresse hat, darf sie hier
> stattdessen eintragen.

## Schritt 4 — Firewall nur für das eigene Netz öffnen

In einer PowerShell **als Administrator**:

```powershell
New-NetFirewallRule -DisplayName "AI Trading Analyst Dashboard" `
  -Direction Inbound -Protocol TCP -LocalPort 8000 -Profile Private -Action Allow
```

`-Profile Private` ist die eigentliche Absicherung: Die Regel gilt nur im
als privat eingestuften Netz. Steht das Serviernetz auf „Öffentlich", greift
sie nicht — dann ist die Netzwerkeinstufung zu korrigieren und **nicht** das
Profil zu erweitern.

## Schritt 5 — Autostart

| Feld | Wert |
|---|---|
| Trigger | **Bei Systemstart** |
| Programm | `C:\...\backend\.venv\Scripts\python.exe` |
| Argumente | `-m uvicorn ai_trading_analyst.main:app --host 0.0.0.0 --port 8000` |
| Starten in | `C:\...\backend` |
| Einstellungen | „Task beenden, falls er länger läuft als" **deaktivieren** |

Anders als der Dispatcher ist das ein **Dauerprozess** — der erste des
Systems. Er braucht keine TWS und keine angemeldete Sitzung; fällt er aus,
fehlt nur die Anzeige, nicht die Analyse.

**Abnahmekriterium:** Von einem anderen Gerät im eigenen Netz zeigt
`http://<server>:8000/` die Tagesübersicht des letzten Laufs — und aus dem
Mobilfunknetz (WLAN aus) ist die Adresse **nicht** erreichbar.

---

# Stufe K — Das Dashboard außerhalb des Servers

**Entschieden und in Betrieb.** [ADR 0060](adr/0060-dashboard-ausserhalb-des-servers.md)
ist am 2026-09-17 angenommen; der Proof of Concept beim Anbieter ist
abgenommen. Diese Stufe beschreibt den Teil, der **ohne** Anbieter läuft:
den Datenbaum auf dem Server erzeugen und nachsehen, ob er trägt. Der Weg
nach draußen steht in **Stufe L**. Stufe J bleibt in beiden Fällen unberührt,
und der Server bekommt nichts Eingehendes — die einzige neue Verbindung geht
ausgehend.

Der Gedanke kehrt Stufe J um: Nicht der Nutzer kommt zum Server, sondern die
Ergebnisse gehen zum Nutzer. Der Server schreibt nach jedem Lauf einen
Datenbaum aus denselben lesenden Endpunkten, die auch das LAN-Dashboard
nutzt, und verschlüsselt ihn. Entschlüsselt wird erst im Browser.

## Schritt 0 — Den Stand einspielen

Diese Stufe bringt eine neue Abhängigkeit mit: `cryptography`, für
AES-256-GCM. Fehlt sie, bricht der Exportbefehl schon beim Import ab. Der Weg
ist der gewöhnliche aus „Aktualisierung" weiter unten:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer\backend
git pull
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.lock.txt
.venv\Scripts\python.exe -m pip install --no-deps -e .
```

Eine Datenbankmigration gehört **nicht** dazu. Der Export liest ausschließlich;
er legt kein Schema an und schreibt keine Zeile.

**Seit dem Upload aus dem Exportschritt gehört ein zweiter Befehl dazu**, und
er ist leicht zu vergessen: `wrangler` liegt als Entwicklungsabhängigkeit im
Frontend, und `git pull` allein installiert nichts.

```powershell
cd ..\frontend
npm ci
```

Fehlt er, schreibt der Tageslauf den Baum weiterhin, sendet ihn aber nicht —
und meldet „Dashboard nicht gesendet". Der Grund steht dann im Protokoll und
nennt genau diesen Handgriff.

## Schritt 1 — Passphrase erzeugen und ablegen

Lang und zufällig, nicht ausgedacht — sie wird nie getippt, sondern kommt
aus dem Passwortmanager:

```powershell
# 32 Bytes aus dem kryptographischen Zufallsgenerator, als Base64.
# Das Ergebnis in den Passwortmanager, und nur dorthin.
$bytes = [byte[]]::new(32)
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
if (-not ($bytes | Where-Object { $_ -ne 0 })) {
    throw "Der Zufallsgenerator hat nichts geliefert -- nichts uebernehmen."
}
[Convert]::ToBase64String($bytes)
```

**Nicht `RandomNumberGenerator::Fill`.** Die statische Methode gibt es erst ab
.NET Core 2.1; Windows PowerShell 5.1 laeuft auf dem .NET Framework und kennt
sie nicht. Der Aufruf scheitert dort, laesst das Byte-Array unberuehrt --
und die naechste Zeile kodiert dann pflichtschuldig 32 Nullbytes zu einer
Zeichenfolge, die wie eine Passphrase aussieht (`AAAA...=`). Genau deshalb
steht die Pruefung darueber im Block: Ein Fehlschlag soll abbrechen und nicht
etwas Brauchbares vortaeuschen. `Create()` und `GetBytes()` gibt es in beiden
Welten.

**Nicht `Get-Random`.** Der zieht aus `System.Random` — einem Generator für
Simulationen, nicht für Geheimnisse. Für eine Passphrase, die das einzige
Schloss vor den Daten ist, ist der Unterschied der ganze Punkt. Wer den
Passwortmanager selbst erzeugen lässt, ist ebenso richtig bedient.

Danach in die `.env` im Projektwurzelverzeichnis, zu den übrigen
`ATA_`-Werten:

```
ATA_DASHBOARD_EXPORT_PASSPHRASE=<die erzeugte Zeichenfolge>
```

**Wer sie verliert, verliert die Anzeige, nicht die Daten** — die liegen in
der Datenbank auf dem Server. Ein Wechsel der Passphrase schreibt den ganzen
Datenbaum neu; die alten Dateien verschwinden dabei.

## Schritt 2 — Die Oberfläche im Zero-Knowledge-Modus bauen

> **Seit ADR 0065 (2026-09-19) übernimmt das der Exportschritt:**
>
> ```powershell
> cd C:\Users\Administrator\Documents\TradingViewAnalyzer\backend
> .venv\Scripts\python.exe -m ai_trading_analyst.cli publish --full --dashboard-export cloudflare
> ```
>
> Er baut die Oberfläche im Zero-Knowledge-Modus nach `frontend\out-verschluesselt`,
> leert das veröffentlichte Verzeichnis außer `data\`, kopiert den Bau hinein und
> schreibt und sendet dann den Baum — alles unter der Exportsperre. Mit
> `--full --ohne-build` schreibt er nur den Baum neu. `frontend\out` (LAN-Build)
> bleibt unberührt. Die Handarbeit unten beschreibt, was der Schritt tut.

Das ist ein **anderer Build** als der aus Stufe J: Er nimmt ausschließlich
Chiffrat an und kennt keine API. Das Verfahren ist Eigenschaft des Builds und
steht in keiner Datei, die neben den Daten liegt — wer beim Anbieter
schreiben darf, kann damit keinen Klartextmodus einschalten.

```powershell
cd C:\...\frontend
$env:NEXT_PUBLIC_DATENMODUS = "verschluesselt"
npm run build
Remove-Item Env:\NEXT_PUBLIC_DATENMODUS
```

**Der Zero-Knowledge-Build landet in `frontend\out-verschluesselt`**, der
LAN-Build aus Stufe J in `frontend\out` — seit ADR 0065 zwei Verzeichnisse,
nichts überschreibt sich. Von Hand hieße das: das Ergebnis in das
Verzeichnis kopieren, das später hinausgeht, und dabei den Datenbaum stehen
lassen.

```powershell
New-Item -ItemType Directory -Force ..\var\dashboard | Out-Null

# Die alte Oberflaeche zuerst weg, den Datenbaum aber stehen lassen.
# **Das Sternchen am Pfad und -Force sind beide noetig.** Ohne das Sternchen
# ist -Exclude versionsabhaengig und loescht im schlimmsten Fall 'data' mit;
# -Force nimmt versteckte Eintraege mit. Die Buendel von Next tragen einen
# Hash je Bau -- ohne dieses Aufraeumen gingen die Buendel jedes frueheren
# Baus mit hinaus.
Get-ChildItem ..\var\dashboard\* -Force -Exclude data | Remove-Item -Recurse -Force

Copy-Item -Recurse -Force out-verschluesselt\* ..\var\dashboard\
```

In dasselbe `var\dashboard` schreibt Schritt 3 gleich den Datenbaum unter
`data\`. Der Exportschritt fasst dabei **nur** `data\` an — die Oberfläche
daneben bleibt unberührt, und beides zusammen ist genau das, was später als
ein Deployment hinaufginge.

Sobald der Weg nach draußen steht, gehört das in ein Skript; solange die
Entscheidung aussteht, ist es Handarbeit unter Aufsicht.

## Schritt 3 — Den Datenbaum schreiben

```powershell
cd C:\...\backend
.venv\Scripts\python.exe -m ai_trading_analyst.cli publish --directory var\dashboard
```

**Kein `--provider` nötig, und das ist Absicht.** Die Kerzen für den Chart
kommen immer aus dem Bestand in der Datenbank, nie von einem Anbieter — der
Export zeigt an, was gerechnet wurde, und beschafft nichts. Voraussetzung ist
deshalb ein gefüllter Bestand aus dem Backfill. Findet der Export zu **keiner
einzigen** Aktie eine Kursreihe, bricht er ab, statt einen Stand ohne Charts
zu schreiben.

Die Ausgabe nennt, wie viele Dateien entstanden, wie viele unverändert
blieben und wie viele entfernt wurden. Beim ersten Mal ist alles neu; beim
zweiten Aufruf muss **genau eine** Datei neu geschrieben werden — das
Manifest, es trägt den Zeitpunkt.

## Schritt 4 — Nachsehen, was dort liegt

```powershell
# Die Dateinamen sagen nichts:
Get-ChildItem var\dashboard\data | Select-Object -First 5 Name, Length

# Der Klartextkopf ist die einzige lesbare Datei -- er nennt Salt und
# Rundenzahl, damit der Browser den Schluessel ableiten kann:
Get-Content var\dashboard\data\manifest.head.json

# Und keine einzige Datei enthaelt ein Symbol im Klartext:
Select-String -Path var\dashboard\data\* -Pattern "AAPL" -List
```

**Rechnen Sie mit einer knappen Viertelstunde.** Auf dem Server gemessen
(2026-09-09, 190 Aktien): **784 Sekunden**, rund 4 Sekunden je Aktie, 685
Dateien, 29 MB.

Der Löwenanteil ist der Validierungschart: Der Export baut ihn je Aktie neu
— dieselbe Indikatorrechnung wie im Screener, dazu die Kandidatenprüfung an
jedem Entscheidungspunkt — und zwar über die **gesamte** Historie im
Bestand. `market_data.ibkr.history_duration` (1 Y) begrenzt nur den
regelmäßigen Lückenschluss; der einmalige Tiefen-Backfill (ADR 0028) hat den
Bestand bis 2021 gefüllt.

**Nicht die Kerzen sind der Kostentreiber, sondern die Bars darunter.** Bei
`timeframe_minutes: 195` und einer 390-Minuten-Sitzung entstehen zwei Kerzen
je Handelstag — fünf Jahre sind rund 2.500 Kerzen, also genau so viele wie
auf dem Entwicklungsrechner. Gelesen werden dafür aber rund **33.000 native
15-Minuten-Bars je Aktie** aus PostgreSQL (ADR 0028), die erst zu diesen
Kerzen aggregiert werden. Das ist der Unterschied zwischen 0,4 und 4
Sekunden, nicht eine tiefere Historie. Verschlüsseln und Schreiben fallen
daneben kaum ins Gewicht.

**Der zweite Aufruf ist genauso teuer.** „Nur Änderungen" bezieht sich auf
das Schreiben, nicht auf das Rechnen: Ob ein Chart sich geändert hat, weiß
der Export erst, wenn er ihn gebaut und seine Prüfsumme gebildet hat. Das
Inkrementelle spart Schreibvorgänge und später Übertragung — keine
Rechenzeit. Für den Tageslauf heißt das: gut eine Viertelstunde am Ende
jedes Laufs, jeden Tag.

**Abnahmekriterien dieser Stufe:** Die letzte Suche findet nichts. Der Kopf
nennt `PBKDF2-HMAC-SHA256`, `AES-256-GCM` und mindestens 600.000 Runden. Der
zweite Aufruf aus Schritt 3 schreibt nur das Manifest neu. Und der
Zustandsvermerk (`var\dashboard.zustand.json`) liegt **außerhalb** des
Verzeichnisses, das später hochgeladen würde — er enthält die Zuordnung von
Pfad zu Dateiname.

## Schritt 4b — Einmal wirklich hineinsehen

Alles bis hier beweist, dass der Baum vollständig und undurchsichtig ist. Es
beweist **nicht**, dass ihn jemand benutzen kann. Dieser Schritt ist der
einzige, der die beiden Hälften außerhalb der Tests zusammenbringt.

Der Datenbaum liegt bereits neben der Oberfläche aus Schritt 2, beides unter
`var\dashboard`. Es fehlt nur ein Webserver davor — die Seite lädt ihre
Dateien per `fetch`, und das geht über `file://` nicht.

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer\var\dashboard
..\..\backend\.venv\Scripts\python.exe -m http.server 8099 --bind 127.0.0.1
```

**`--bind 127.0.0.1` ist nicht optional.** Ohne die Angabe lauscht der
Server auf allen Schnittstellen, die Windows-Firewall fragt nach, und aus
einer Abnahme wird eine Netzwerkänderung. So bleibt es beim eigenen Rechner:
keine Regel, kein offener Port nach außen, Stufe J unberührt.

Dann im Browser des Servers **`http://localhost:8099/`** öffnen. Die Adresse
ist ebenfalls nicht beliebig: `crypto.subtle` — die Entschlüsselung im
Browser — steht nur in einem *sicheren Kontext* zur Verfügung. `localhost`
und `127.0.0.1` gelten als sicher, die LAN-Adresse des Servers **nicht**.
Über `http://192.168.x.x:8099` erschiene das Passphrase-Feld und die
Entschlüsselung scheiterte an einer Stelle, die nichts mit dem Datenbaum zu
tun hat.

Am Ende `Strg+C`. Der Webserver ist für diesen Blick da und für nichts sonst.

**Was zu prüfen ist:**

| # | Prüfung | Erwartung |
|---|---|---|
| 1 | Die Seite fragt nach einer Passphrase | Nur der Zero-Knowledge-Build tut das. Erscheint stattdessen sofort ein Dashboard, liegt der LAN-Build im Verzeichnis — Schritt 2 wiederholen |
| 2 | Eine **falsche** Passphrase eingeben | Verständliche Fehlermeldung, kein Absturz, keine leere Seite. Danach lässt sich die richtige eingeben |
| 3 | Die richtige Passphrase, mit Blick auf die Uhr | Der Stand öffnet sich. Die Dauer ist die Schlüsselableitung — Bezugswert für AK16 |
| 4 | Die Kopfzeile „Stand" | Nennt Datum des Laufs und Zeitpunkt des Exports. Zeigt sie einen älteren Lauf als erwartet, hat der Export einen alten Stand erwischt |
| 5 | Die Liste „ohne Chart" in derselben Zeile | Sollte leer oder kurz sein. Stehen dort alle Aktien, kommen die Kerzen nicht aus dem Bestand (siehe Schritt 3) |
| 6 | Eine Aktie mit Chart öffnen | Kerzen, EMA und RSI werden gezeichnet. **Einen Schlusskurs gegen die Datenbank gegenprüfen** — das ist die einzige Prüfung, die echte von plausiblen Zahlen unterscheidet |
| 7 | Berichte und Backtests aufrufen | Dieselben Zahlen wie im LAN-Dashboard bzw. in der API |
| 8 | Einen **neuen Tab** auf dieselbe Adresse öffnen | Fragt erneut nach der Passphrase. Sie wird bewusst nirgends abgelegt |
| 9 | Entwicklerwerkzeuge, Reiter „Netzwerk", Seite neu laden | Die angeforderten Dateinamen sind Hexfolgen ohne Bezug zum Symbol, die Antworten sind Binärdaten. Kein einziger lesbarer JSON-Körper außer `manifest.head.json` |
| 10 | Reiter „Konsole" | Keine Fehler |

**Abnahmekriterium dieser Stufe:** Prüfung 6 und Prüfung 9 zusammen. Die
erste zeigt, dass echte Daten ankommen; die zweite, dass unterwegs nichts
davon lesbar war.

Was hier **nicht** geprüft werden kann, ist AK16: die Dauer auf dem
Smartphone. Dazu müsste der Baum erreichbar sein, und das ist er erst mit
einem Anbieter.

## Schritt 5 — Im Tageslauf einschalten (erst nach Schritt 4)

**An `config/default.yaml` wird nichts angefasst.** Der Pfad steht seit dem
2026-09-18 ausgeliefert darin (`directory: var/dashboard`) — er verrät nichts
und schaltet nichts ein, solange `target` auf `none` steht. Bis dahin stand er
auf `null`, und das war ein Fehler: Der Schalter unten wäre auf einen
Konfigurationsfehler gelaufen und hätte den **ganzen Tageslauf** mit
Rückgabewert 2 abgebrochen, vor dem Screening.

**Geschaltet wird über die Aufgabenplanung**, wie bei den Anbietern auch. Dem
Eintrag aus Stufe F kommt dafür ein Argument hinzu:

```
--dashboard-export cloudflare
```

**Drei Werte, und die mittlere Stufe ist die nützliche Rückfallebene:**

| Wert | Was geschieht |
|---|---|
| `cloudflare` | Baum schreiben **und** senden. Das ist der produktive Stand — aber erst, wenn Stufe L steht |
| `directory` | Baum nur schreiben. Für einen Server ohne Token, ein klemmendes Werkzeug oder eine Leitung, die gerade nicht will |
| `none` | Notausschalter |

Danach schreibt der Tageslauf den Baum am Ende jedes Laufs selbst und sendet
ihn. Ein Fehlschlag hält den Lauf nicht an — er kommt als eigene
Telegram-Meldung und steht im Protokoll. **Die Meldung sagt, wie weit es kam:**

| Meldung | Lage |
|---|---|
| „Dashboard nicht aktualisiert" | Der Baum wurde nicht geschrieben. Draußen und auf dem Server steht derselbe alte Stand |
| „Dashboard nicht gesendet" | Der Baum liegt geschrieben auf dem Server, draußen steht der vorige Stand. Der Server ist voraus |
| „Dashboard: Vorschau-Adressen aktiv" | Alles ist hinausgegangen — aber der Anbieter hat Vorschau-Adressen vergeben, und ältere Fassungen wären darüber erreichbar. **Das ist ein Sicherheitsbefund**, siehe Stufe L, Schritt 4a |

Keine der drei nennt Inhalte, einen Link oder die Adresse des Dashboards
([ADR 0040](adr/0040-inhalt-der-ergebnismeldung.md), ADR 0060/E6).

**Das ist zugleich der Notausschalter:** `--dashboard-export none` in der
Aufgabenplanung, speichern, fertig. Der Tageslauf läuft weiter, nur der
Snapshot bleibt aus. Die Konfigurationsdatei wird dafür nicht angefasst — sie
ist im öffentlichen Repository versioniert. Wer nur den **Weg nach draußen**
stillegen will, nicht den Export, nimmt `directory`.

---

# Stufe L — Der Weg nach draußen: Cloudflare Workers mit Access

**Abgenommen am 2026-09-17.** Der Datenbaum steht bei Cloudflare hinter der
GitHub-Anmeldung, und alle Abnahmekriterien sind erfüllt: Ohne Anmeldung
kommt niemand an Inhalte (geprüft am Rechner, am Smartphone im Mobilfunknetz
und mit abgebrochener Anmeldung), die Passphrase öffnet den Stand, ein
Schlusskurs stimmt mit der Datenbank überein, im Netzwerkreiter stehen nur
opake Namen und Binärantworten — und **AK16 ist erfüllt**: Vom Eingeben der
Passphrase bis zum sichtbaren Stand vergeht auf dem Smartphone **unter einer
Sekunde**, gegen ein Ziel von zwei.

Damit ist die Behauptung von ADR 0060 belegt: Echte Daten kommen an, und
unterwegs war nichts davon lesbar.

**Die Sicherheits-Header sind seit dem 2026-09-17 dabei** — sie liegen als
`frontend/public/_headers` im Repository und werden von `next build` nach
`out-verschluesselt/` kopiert, gehen also mit jedem Upload mit. Workers liest
die Datei und liefert sie selbst nicht aus. Der Upload aus dem Exportschritt
heraus ist seit dem 2026-09-18 gebaut, der Bau der Oberfläche seit ADR 0065.

Diese Stufe setzt die Anbieterentscheidung um
([Anbieterevaluation](requirements/f12-hosting-anbieter-evaluation.md),
2026-09-09: Cloudflare Pages mit Cloudflare Access). Sie ist zugleich
Phase 2 des Proof of Concept aus Abschnitt 11 des
[Spike-Berichts](requirements/f12-externes-hosting-spike.md) — erst wenn sie
durch ist, kann ADR 0060 angenommen werden.

**Die Reihenfolge ist hier die halbe Sicherheit.** Der Datenbaum geht als
Letztes hinauf. Vorher steht eine Attrappe dort, und an ihr wird geprüft,
ob die Zugriffsregel wirklich greift. Wer zuerst hochlädt und dann absichert,
hat den Stand in der Zwischenzeit öffentlich stehen — und was einmal
abgerufen wurde, holt keine Regel zurück.

**Aus Pages wurde ein Worker, und das ist gut so.** Diese Stufe war für
Cloudflare Pages geschrieben. Die Konsole legt über „Create application"
inzwischen einen **Worker mit statischen Dateien** an, erkennbar an der
Adresse `<name>.<konto>.workers.dev` statt `<name>.pages.dev`; Cloudflare
empfiehlt Workers ausdrücklich für neue Projekte. Für diesen Zweck ist der
Worker **der bessere Ort**: Eine einzige Einstellung schützt alle seine
Adressen einschließlich der Vorschauen — die Falle mit den zwei
Anwendungen, die Pages hatte, entfällt —, und Vorschau-Adressen lassen sich
ganz abschalten. Alle Schritte sind darauf umgestellt und gegen die
Cloudflare-Dokumentation geprüft (Stand 2026-09-17).

**Die Menüpfade sind Stand 2026-09-17.** Cloudflare hat die Konsole
mehrfach umgebaut und „Zero Trust" in „Cloudflare One" umbenannt; ein
Menüpunkt, der hier nicht mehr zu finden ist, ist wahrscheinlich verschoben
und nicht verschwunden. Maßgeblich ist dann die Cloudflare-Dokumentation,
nicht diese Seite.

**Keine Geheimnisse in den Chat.** Passphrase, API-Token und
Wiederherstellungscodes bleiben im Passwortmanager. Für Rückfragen genügt
immer die Fehlermeldung ohne den Wert.

## Schritt 1 — Ein eigenes Cloudflare-Konto

**Ein neues Konto, nicht ein vorhandenes.** Der Grund steht in der
Anbieterevaluation: Das Recht `Cloudflare Pages: Edit` gilt **kontoweit**
und lässt sich nicht auf ein Projekt einengen. In einem Konto, das nur
dieses eine Projekt enthält, sind „kontoweit" und „projektweit" dasselbe —
ein gestohlenes Token kostet dann nichts außerhalb dieses Dashboards.
Liegen dort auch andere Domains, kostet es die.

Beim ersten Aufruf von **Zero Trust** verlangt Cloudflare einen
**Teamnamen**; daraus wird `<team>.cloudflareaccess.com`, und dort landet
die Anmeldemaske. Der Name gehört deshalb zu T9: **nichtssagend**, kein
Bezug zu Trading, Börse, Aktien oder zum eigenen Namen. Er lässt sich
später nur mit Mühe ändern.

Wählen Sie den **Free**-Tarif von Zero Trust. Er deckt 50 Nutzer; gebraucht
wird einer.

## Schritt 2 — Identitätsanbieter festlegen (offene Frage O3)

Access braucht eine Stelle, die die Anmeldung durchführt. Eingebaut ist
**One-time PIN** — ein Einmalcode per E-Mail. Entscheidung **E2** wollte
das ausdrücklich nur als Rückfall, weil damit das E-Mail-Postfach der
einzige Faktor ist.

**Gewählt: GitHub als Identitätsanbieter** (Entscheidung des Inhabers vom
2026-09-10, damit ist O3 beschieden). Das Konto existiert bereits — dasselbe,
in dem dieses Repository liegt —, es kann Passkeys und Authenticator-App,
und es entsteht keine neue Identität, die gepflegt werden muss.

Die Einrichtung hat zwei Hälften: eine OAuth-Anwendung bei GitHub, und der
Eintrag davon in Zero Trust. **Der Teamname aus Schritt 1 muss dafür
feststehen** — er steckt in der Rückruf-Adresse.

**Bei GitHub** unter *Settings → Developer settings → OAuth Apps → New OAuth
App*:

| Feld | Wert |
|---|---|
| Application name | Was bei der Anmeldung angezeigt wird. Nichtssagend halten (T9) |
| Homepage URL | `https://<team>.cloudflareaccess.com` |
| Authorization callback URL | `https://<team>.cloudflareaccess.com/cdn-cgi/access/callback` |

Registrieren, die **Client ID** notieren, dann ein **Client secret**
erzeugen. Beides in den Passwortmanager — das Secret erscheint nur einmal.

**In Cloudflare One** (vormals Zero Trust) unter *Integrations → Identity
providers → Add new identity provider → GitHub*: die Client ID in das Feld **App ID**, das Secret in **Client
secret**, speichern, dann **Finish setup** — dort erteilt GitHub den Zugriff
auf Organisationen und E-Mail-Adressen.

### Die Prüfung, und warum sie vor der Zugriffsregel kommt

Neben der angelegten Anmeldemethode steht **Test**. Diesen Knopf drücken
und die zurückgegebene Identität ansehen.

**Der Grund ist eine Falle, die sonst erst beim Aussperren auffällt:** Die
Zugriffsregel in Schritt 4 lässt genau **eine E-Mail-Adresse** zu. Welche
Adresse GitHub zurückgibt, hängt aber von den Einstellungen des Kontos ab —
wer *Keep my email addresses private* gesetzt hat, wird unter Umständen mit
einer `users.noreply.github.com`-Adresse geführt. Steht in der Regel dann
die private Adresse, meldet Access folgerichtig ab, und zwar jedes Mal.

Deshalb: **Die Adresse, die der Test anzeigt, ist die Adresse, die in die
Regel gehört** — nicht die, die man erwartet hätte.

**Was man dabei wissen sollte:** Damit hängen Repository und Dashboard an
demselben Konto. Wer es übernimmt, hat beides. Das Repository ist
öffentlich und das Dashboard Chiffrat — der Schaden ist begrenzt, aber die
Kopplung ist real. Wer sie nicht will, nimmt ein zweites Konto bei einem
Identitätsanbieter; dann ist O3 damit beschieden.

**Vor dem nächsten Schritt:** Zwei-Faktor-Anmeldung im gewählten Konto
prüfen und die Wiederherstellungscodes in den Passwortmanager legen. Ohne
sie sperrt ein verlorenes Telefon das Dashboard dauerhaft aus.

## Schritt 3 — Der Worker, mit einer Attrappe

**Im Browser, nicht auf dem Server.** Die Attrappe braucht keine
Kommandozeile und keine Anmeldung auf dem Server. Ein früherer Entwurf sah
`npx wrangler login` vor — das hinterlegt eine **breite** Anmeldung
dauerhaft im Benutzerprofil des Servers, mit weit mehr Rechten als das
eingeengte Token aus Schritt 5.

Auf dem Rechner, an dem der Browser läuft, einen Ordner `attrappe` mit
einer einzigen Datei `index.html`:

```html
<h1>leer</h1>
```

In der Cloudflare-Konsole unter **Workers & Pages → Create application →
Get started → Drag and drop your files** den Ordner hineinziehen und
bereitstellen. Heraus kommt ein Worker unter
`<name>.<konto>.workers.dev`.

**Beide Namen landen in der Adresse und sind öffentlich:** der des Workers
und die Konto-Subdomain, die Cloudflare aus dem Kontonamen ableitet. Beide
nichtssagend halten (E6, T9).

## Schritt 4 — Die Zugriffsregel

### 4a — Vorschau-Adressen abschalten

Jede neue Version eines Workers bekommt eine eigene Vorschau-Adresse
(`<kennung>-<name>.<konto>.workers.dev`). Gebraucht wird hier keine — der
Upload geht direkt auf den Produktivstand. Und jede, die es nicht gibt, muss
auch niemand absichern.

Im Worker unter **Settings → Domains & Routes → Preview URLs → Disable**.

**Die Probe darauf ist zweideutig, und das sollte man wissen.** Eine
Vorschau-Adresse lautet
`<Versionskennung verkürzt>-<Worker>.<Konto>.workers.dev`. Ruft man eine
selbst gebildete auf und bekommt „nicht gefunden", kann das heißen, dass
die Vorschauen aus sind — oder dass die Adresse falsch geraten war. Von
außen ist beides nicht zu unterscheiden.

**Verlässlich ist erst Schritt 6b:** `wrangler` nennt nach dem Upload die
Vorschau-Adresse der neuen Version, wenn es eine gibt. Nennt es keine,
sind die Vorschauen aus — und mit `"preview_urls": false` in der
Konfigurationsdatei sind sie es danach ohnehin.

**Am 2026-09-17 so geprüft:** Die Ausgabe nannte nur die
`workers.dev`-Adresse und keine Vorschau-Adresse. Damit ist der Punkt
erledigt.

**Das ist mehr als Aufräumen.** Wegen des stabilen Salts stehen alle je
hochgeladenen Fassungen unter demselben Schlüssel. Abgeschaltete
Vorschau-Adressen machen alte Versionen **unerreichbar**, auch wenn
Cloudflare sie weiter aufbewahrt. Ob sich alte Versionen darüber hinaus
löschen lassen, ist nicht dokumentiert und bleibt ein Punkt für den PoC.

### 4b — Den Worker hinter Access stellen

Im Worker unter dem Reiter **Access → Protect this Worker behind Access →
All traffic**. Die Einstellung schützt nach Cloudflares Beschreibung
**jede** Adresse des Workers: `workers.dev`, Vorschauen, Routen und eigene
Domains.

**Die Falle dieser Stufe steht hier, und sie ist schlimmer als die von
Pages.** Als Richtlinie bietet die Schnellauswahl **Cloudflare account**
und **Email domain** an. „Email domain" lässt jeden zu, der eine
bestätigte Adresse unter dieser Domain hat. Bei einem Freemail-Anbieter
sind das **Millionen Menschen** — die Anmeldung wäre formal eingerichtet
und praktisch offen. **Hier „Cloudflare account" wählen**, nie „Email
domain". Das ist der sichere Ausgangspunkt, nicht das Ziel.

### 4c — Die Anwendung auf genau eine Person schärfen

Die Schnelleinstellung legt im Hintergrund eine Access-Anwendung an, die
sich in **Cloudflare One unter Access controls → Applications** bearbeiten
lässt. Dort:

- **Policy:** die Regel „Cloudflare account" ersetzen durch Action
  **Allow**, Include → **Emails** → genau die Adresse, die der Test in
  Schritt 2 angezeigt hat (P1). Nicht ergänzen, **ersetzen** — Access
  lässt durch, wer **irgendeine** Regel erfüllt.
- **Login methods:** nur **GitHub**. Steht One-time PIN daneben offen, ist
  die Anmeldung so stark wie das schwächere von beidem (E2).
- **Session Duration:** 24 Stunden (8.3).

**Zwei Editoren, und man landet leicht im falschen.** Die Regel (wer darf)
ist eine **Richtlinie** und wird im Richtlinien-Editor gepflegt; die
Anmeldemethoden und die Sitzungsdauer gehören dagegen zur **Anwendung** —
dort im Abschnitt *Configure how users will authenticate*. Im
Richtlinien-Editor sucht man sie vergeblich.

Im Richtlinien-Editor außerdem darauf achten, dass **keine leere
Include-Zeile** stehen bleibt („Selector is… / Value is…"). Sie tut
vermutlich nichts, aber eine Zugriffsregel ist die falsche Stelle für
„vermutlich" — mit dem Papierkorb daneben entfernen.

Eine gespeicherte Richtlinie wirkt erst, wenn sie **an der Anwendung
hängt**. Dort unter *Access policies* die neue anhängen und die alte
„Cloudflare account" **entfernen**.

### Die Prüfung, ohne die dieser Schritt nichts wert ist

**Ein privates Fenster:**

```
https://<name>.<konto>.workers.dev
```

Erwartet wird die Anmeldemaske unter `<team>.cloudflareaccess.com` mit
**GitHub als einziger Möglichkeit** — nicht die Attrappe. Nach der
Anmeldung erscheint `leer`.

Dasselbe **vom Smartphone aus dem Mobilfunknetz**. Und einmal mit einem
**anderen** GitHub-Konto oder ohne Anmeldung abbrechen: Dann darf `leer`
nicht erscheinen.

**Abnahmekriterium:** Ohne Anmeldung kein Inhalt, und mit einer fremden
Identität auch nicht — geprüft in einem Fenster ohne Sitzung.

## Schritt 5 — Das Token für den Server

Erst jetzt, und mit möglichst wenig Rechten. In der Cloudflare-Konsole unter
*My Profile → API Tokens → Create Token → Create Custom Token*:

- Permissions: **Account → Workers Scripts → Edit**
- Account Resources: **Include → dieses eine Konto**
- TTL: ein Ablaufdatum setzen, damit ein vergessenes Token nicht ewig gilt

**Nicht die Vorlage „Edit Cloudflare Workers" nehmen.** Sie bringt
KV-, R2- und Routen-Rechte mit, die hier niemand braucht.

**Am 2026-09-17 auf dem Server bestätigt:** `Workers Scripts: Edit` allein
genügt für `wrangler deploy`, sofern `CLOUDFLARE_ACCOUNT_ID` gesetzt ist —
weitere Rechte wie `Account Settings: Read` oder `Memberships: Read`
braucht es dafür nicht.

Dazu die **Konto-Kennung** (Account ID) aus der Übersicht des Kontos. Sie
ist kein Geheimnis, gehört aber ebenfalls nicht ins Repository.

Das Token erscheint **genau einmal** und kommt in den Passwortmanager. Seit
der Exportschritt den Upload übernimmt, kommt es **außerdem in die `.env`**
im Projektwurzelverzeichnis, zusammen mit Konto-Kennung und Worker-Namen:

```
ATA_DASHBOARD_PUBLISH_TOKEN=<das Token>
ATA_DASHBOARD_PUBLISH_ACCOUNT=<die Konto-Kennung>
ATA_DASHBOARD_PUBLISH_WORKER=<der Worker-Name, NUR der Name>
ATA_DASHBOARD_URL=https://<worker>.<subdomain>.workers.dev/   # fuer den Link in der Meldung (ADR 0065); der erste Namensteil muss dem Worker-Namen entsprechen
```

> **Die Falle beim Worker-Namen**, am 2026-09-18 bei der Abnahme
> hineingetappt: Dort gehört **nur der Name** hinein, nicht die Adresse.
> Heißt der Worker `abc-def.konto-xy.workers.dev`, steht in der `.env`
> `abc-def` — Konto-Subdomain und `.workers.dev` setzt der Anbieter selbst
> dazu. Erlaubt sind Kleinbuchstaben, Ziffern, Bindestrich und Unterstrich.
>
> Der Exportschritt prüft das seither selbst und bricht **vor** dem Upload
> ab. Das ist mehr als Bequemlichkeit: Die Meldung des Werkzeugs nennt den
> falschen Wert, und der geht durch die Schwärzung der Protokolle — auf dem
> Server stand `got "***"`, und damit war nicht zu erkennen, was fehlte.

**Das ist eine bewusste Verschlechterung, und sie ist den Handbetrieb
wert.** Bis hierher lag das Token nur im Passwortmanager und wurde je
Sitzung eingegeben; jetzt liegt es auf der Platte des Servers. Dagegen
stehen drei Dinge: Es kann nur den Inhalt ersetzen, nicht die Anmeldung
abschalten (N19); es hat ein Ablaufdatum; und die `.env` liegt, wo
ohnehin schon die Passphrase des Datenbaums und die Datenbankverbindung
liegen — wer sie lesen kann, hat den Server. Ein Upload, der jede Nacht
eine Eingabe verlangt, wäre kein Upload.

Die beiden anderen Werte sind **keine Geheimnisse im Wortsinn**. Sie stehen
trotzdem hier und nicht in `config/default.yaml`: Worker-Name und
Konto-Subdomain sind zusammen die Adresse des Dashboards, und der Name ist
absichtlich nichtssagend gewählt (T9) — im öffentlichen Repository hätte das
seinen Sinn verloren. Dieselbe Lage wie bei `ATA_EDGAR_CONTACT`.

**Was das Token nicht kann, und das ist der Punkt:** Es darf den Worker
neu bereitstellen. Die Access-Anwendung davor darf es **nicht** anfassen.
Wer es stiehlt, kann den Inhalt ersetzen — nicht die Anmeldung abschalten
(N19).

## Schritt 6 — Hochladen, zuerst noch einmal die Attrappe

### 6a — Die Konfigurationsdatei, außerhalb des Repositorys

`wrangler deploy` braucht für den unbeaufsichtigten Betrieb eine
Konfigurationsdatei — die Kurzform `--assets` funktioniert laut
Dokumentation **nur interaktiv**. Die Datei nennt den Worker beim Namen,
und Name plus Konto-Subdomain **sind** die Adresse des Dashboards. In einem
öffentlichen Repository wäre sie auffindbar (T9). Sie liegt deshalb unter
`var\`, das `.gitignore` ausschließt.

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
New-Item -ItemType Directory -Force var\cloudflare, var\attrappe | Out-Null
Set-Content var\attrappe\index.html "<h1>leer</h1>"
```

Dann `var\cloudflare\wrangler.jsonc` anlegen — **mit absolutem Pfad**.
Mit einem relativen greift der Befehl ins Leere, sobald man schon im
Zielverzeichnis steht, und der Fehler scrollt beim nächsten Befehl weg.
Wie sich das äußert, steht am Ende dieses Schritts.

Inhalt, `<name>` durch den Namen des Workers ersetzen:

```jsonc
{
  "name": "<name>",
  "compatibility_date": "2026-09-17",
  "workers_dev": true,
  // Ausdruecklich, und das ist die Falle dieser Datei: preview_urls folgt
  // ohne Angabe dem Wert von workers_dev, also true. Ein Upload ohne diese
  // Zeile schaltete die in Schritt 4a abgeschalteten Vorschauen
  // stillschweigend wieder ein.
  "preview_urls": false,
  "assets": { "directory": "../attrappe" }
}
```

### 6b — Die Attrappe über den Server hochladen

**Warum noch einmal die Attrappe:** Dieser Durchgang prüft alles, was neu
ist — Token, Konfiguration, `wrangler` auf Windows — und vor allem, ob der
Upload an der Absicherung aus Schritt 4 etwas ändert. Geht dabei etwas
schief, steht draußen `leer` und nicht der Datenbaum.

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer\var\cloudflare

# Das Token ueber Read-Host, nicht als Zeile: Windows PowerShell 5.1
# schreibt jede eingegebene Befehlszeile in eine Verlaufsdatei auf der
# Platte -- auch eine mit dem Token darin. Die Eingabe ueber Read-Host
# landet dort nicht.
$eingabe = Read-Host "Cloudflare-Token" -AsSecureString
$env:CLOUDFLARE_API_TOKEN = [System.Net.NetworkCredential]::new("", $eingabe).Password
$env:CLOUDFLARE_ACCOUNT_ID = "<Konto-Kennung>"
$env:WRANGLER_SEND_METRICS = "false"

npx wrangler@4 deploy

Remove-Item Env:\CLOUDFLARE_API_TOKEN
Remove-Variable eingabe
```

Beim ersten Aufruf fragt `npx`, ob es `wrangler` herunterladen darf.
`@4` hält die Hauptversion fest; ab 4.34 gilt die Grenze von 20.000 Dateien
je Version.

Die Ausgabe nennt das Asset-Verzeichnis, das `wrangler` tatsächlich gelesen
hat. **Der Pfad in `assets.directory` wird relativ zur Konfigurationsdatei
aufgelöst** (am 2026-09-17 so beobachtet), und weil der Aufruf ohnehin aus
deren Verzeichnis kommt, stimmen beide Lesarten überein.

### Wenn etwas schiefgeht

**`fetch failed`, und im Protokoll steht `"configFileType":"none"`.** Dann
hat `wrangler` die Konfigurationsdatei nicht gefunden und ist in seine
Selbsterkennung gelaufen, die Vorlagen aus dem Netz holt — der Netzwerkfehler
ist die Folge, nicht die Ursache. Nachsehen, ob die Datei wirklich im
Arbeitsverzeichnis liegt.

**`fetch failed` ohne diesen Eintrag.** Dann erst die Erreichbarkeit prüfen,
und zwar getrennt für PowerShell und Node:

```powershell
(Invoke-WebRequest https://api.cloudflare.com/client/v4/ -UseBasicParsing).StatusCode
node -e "fetch('https://api.cloudflare.com/client/v4/').then(r=>console.log('HTTP',r.status)).catch(e=>console.log('FEHLER:',e.message))"
```

Ein **HTTP 400** ist hier das *gute* Ergebnis: Es ist Cloudflares Antwort auf
einen Aufruf ohne Endpunkt und belegt, dass die Verbindung steht.

**Nur ein einzelnes Sternchen nach `Read-Host`.** Dann ist das Token nicht
angekommen — `Read-Host -AsSecureString` zeigt eines je Zeichen, bei einem
Token also um vierzig. Prüfbar mit `$env:CLOUDFLARE_API_TOKEN.Length`, was
nur eine Zahl ausgibt.

**Prüfung nach dem Upload, alle drei:**

1. **Privates Fenster** auf die Adresse: weiterhin erst GitHub, dann `leer`.
2. Im Worker unter **Settings → Domains & Routes**: Preview URLs stehen
   weiterhin auf **disabled**.
3. Unter **Access** ist der Worker weiterhin geschützt.

Schlägt eine davon fehl, geht der Datenbaum nicht hinauf.

### 6c — Der echte Datenbaum, aus dem Exportschritt

**Ab hier macht es der Server selbst.** Die Schritte 6a und 6b bleiben, was
sie waren: die Erstinbetriebnahme mit der Attrappe, bei der man zusieht. Der
echte Datenbaum geht über den Exportschritt hinaus, und der bringt sein
eigenes `wrangler.jsonc` mit — er schreibt es vor jedem Upload neu nach
`var\dashboard.upload\`. Die handgepflegte Datei aus 6a bleibt unangetastet
und wird dafür **nicht** verwendet.

Das ist der Grund dafür: Die Zeile `"preview_urls": false` steht damit als
Konstante im Code statt in einer Datei, die von Hand stimmen muss. Sie ist
die einzige Sperre davor, dass alle je hochgeladenen Fassungen wieder
erreichbar werden (Schritt 7).

Voraussetzungen: die drei Werte in der `.env` (Schritt 5) und `npm ci` im
Frontend (Stufe K, Schritt 0). Dann von Hand:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer\backend

# Erst ohne Netz: schreibt den Baum, sendet ihn nicht.
.venv\Scripts\python.exe -m ai_trading_analyst.cli publish --dashboard-export directory

# Und dann wirklich.
.venv\Scripts\python.exe -m ai_trading_analyst.cli publish --dashboard-export cloudflare
```

**Der Schalter ist nötig, und das ist Absicht.** In `config/default.yaml`
steht `target: none` — geschaltet wird über die Aufgabenplanung, weil die
Datei im öffentlichen Repository versioniert ist. `publish` ohne Schalter
folgt dieser Datei und meldet deshalb „Der Dashboard-Export ist
abgeschaltet". Derselbe Schalter, derselbe Wertevorrat wie bei `dispatch`.

Die Ausgabe nennt Dateizahlen, die Versionskennung und die Dauer. **Sie darf
keine Vorschau-Adresse nennen** — täte sie es, bräche der Befehl mit
„Vorschau-Adressen vergeben" ab, und zwar nach dem Upload: Der Baum ist dann
draußen, aber zu sichtbar. Diese Probe hängt an der Form der Adresse
(`<kennung>-<name>.<konto>.workers.dev` gegen `<name>.<konto>.workers.dev`)
und nicht am Wortlaut des Werkzeugs; eine Umformulierung der nächsten
Fassung lässt sie kalt.

`var\dashboard` enthält seit Stufe K die Oberfläche im Zero-Knowledge-Build
und darunter `data\` mit dem verschlüsselten Baum. Der Zustandsvermerk liegt
daneben und geht **nicht** mit hinauf, die erzeugte Konfiguration ebenso
wenig. **Fehlen `index.html` oder `_headers` im Verzeichnis, geht gar nichts
hinaus** — sonst läge draußen Chiffrat ohne Oberfläche oder eine Seite ohne
ihre Sicherheits-Header, und beides fiele erst spät auf. Beide entstehen in
Stufe K, Schritt 2, nicht im Exportschritt.

`/aktie/` findet `aktie/index.html` von selbst: Die Voreinstellung
`auto-trailing-slash` bildet genau das ab, was der statische Export mit
`trailingSlash: true` erzeugt.

**Abnahmekriterien** — dieselben wie in Stufe K, Schritt 4b, nur diesmal
über das Netz und vom Smartphone:

- Nach der GitHub-Anmeldung erscheint die Passphrase-Abfrage.
- Die Passphrase öffnet den Stand; ein Chart zeigt echte Kurse.
- Im Reiter *Netzwerk* nur opake Dateinamen und Binärantworten.
- Die Dauer bis zum geöffneten Stand auf dem Smartphone (**AK16**, Ziel:
  unter zwei Sekunden) — die Messung, die bisher nicht möglich war.

### Die Sicherheits-Header

Sie liegen als `frontend/public/_headers` im Repository und kommen über
`next build` in den Export; hochzuladen ist nichts Zusätzliches. Nach dem
ersten Upload einmal prüfen — Entwicklerwerkzeuge, Reiter *Netzwerk*, das
Dokument anklicken, Antwort-Header:

- `Content-Security-Policy` mit `default-src 'none'` und
  `frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`
- `Strict-Transport-Security` mit einem `max-age` im Jahresbereich
- bei einer Datei unter `/data/` zusätzlich `Cache-Control: no-store`

Die Dateien unter `/data/` erscheinen im Netzwerkreiter erst **nach** der
Passphrase — vorher hat die Seite nur ihr eigenes HTML geholt.

**Zwei Zugeständnisse stehen darin, beide gemessen und begründet.**
`script-src` erlaubt `'unsafe-inline'`: Next legt je Seite sieben
Inline-Skripte mit den RSC-Nutzdaten ab, die sich mit jedem Build ändern.
Hashes wären nur über einen Generator zu halten, dessen Fehler das Dashboard
beim Anbieter unbrauchbar machte. `style-src` erlaubt es ebenfalls, weil
`recharts` zur Laufzeit `style`-Attribute auf die SVG-Elemente setzt.

**Das Zugeständnis öffnet zwei Senken, nicht eine**, und beide sind heute
verschlossen: eingeschleustes rohes HTML — das Frontend setzt nirgends
welches ein, React maskiert jeden Berichtstext — und **`javascript:`-URLs**,
die `script-src` bewertet und `'unsafe-inline'` erlaubt. Jedes `href` und
`src` hat heute ein konstantes Präfix. Die zweite Bedingung fällt, sobald
Quellen-URLs aus Berichten klickbar werden; das ist bei „Quellenbindung" der
naheliegende nächste Schritt, und der Berichtstext stammt aus einem
Sprachmodell.

Ein Test in `frontend/src/lib/sicherheitsheader.test.ts` bewacht beides: die
Richtlinie selbst und die Annahme, auf der das Zugeständnis ruht — wer
`dangerouslySetInnerHTML` einführt, bekommt einen roten Test mit der
Begründung.

**Am 2026-09-17 beim Anbieter geprüft:** Die Konsole bleibt leer, es wird
also nichts blockiert; alle Header stehen am Dokument, `Cache-Control:
no-store` an den Dateien unter `/data/`; und der Kursverlauf zeichnet
unverändert — das war die Probe auf `style-src`, denn `recharts` hätte ohne
das Zugeständnis seine Größen nicht setzen können.

**Wogegen diese Header nicht helfen:** gegen einen gestohlenen Deploy-Token.
Wer beim Anbieter schreiben darf, ersetzt `_headers` mit demselben Upload.
Dagegen steht die Zugriffsregel, die außerhalb des Deployments liegt.

## Schritt 7 — Alte Versionen

**Löschen lassen sie sich nicht, erreichbar sind sie aber auch nicht.**
Jeder Upload ist eine neue Version des Workers, und Cloudflare bewahrt sie
auf; ein Weg, einzelne zu löschen, ist nicht dokumentiert. Erreichbar wäre
eine alte Version nur über ihre Vorschau-Adresse — und die sind seit
Schritt 4a abgeschaltet und bleiben es dank `"preview_urls": false`.

Das ist der Grund, warum diese Zeile in der Konfigurationsdatei die
wichtigste ist: Wegen des stabilen Salts stehen alle je hochgeladenen
Fassungen unter demselben Schlüssel.

**Die Prüfung sitzt seit dem Upload aus dem Exportschritt dort drin.** Zwei
Dinge tut er, und das erste ist das stärkere:

1. Er **schreibt** `"preview_urls": false` vor jedem Upload selbst. Die Zeile
   ist damit eine Konstante im Code und keine Datei, die von Hand stimmen
   muss. Ein Test bewacht sie: Wer sie auf `true` dreht, bekommt zwei rote
   Tests.
2. Er **liest** danach die Ausgabe und meldet jede `*.workers.dev`-Adresse,
   deren erstes Namensglied nicht der Worker-Name ist. Das ist die
   Kanarienvogel-Schicht darüber, falls Cloudflare seine Vorgaben ändert —
   sie kommt als Telegram-Meldung „Dashboard: Vorschau-Adressen aktiv".

Bei einem Upload von Hand über 6a/6b — der Attrappen-Übung — bleibt die
Prüfung Handarbeit: *Settings → Domains & Routes*, Preview URLs auf
*disabled*.

## Schritt 8 — Die Notfallkarte

In den Passwortmanager, neben die Passphrase:

| Lage | Handgriff |
|---|---|
| Verdacht auf Datenabfluss | In Cloudflare One die Richtlinie der Anwendung leeren oder auf **Block** stellen — wirkt sofort, braucht keinen Upload |
| Token verloren | Token in der Konsole widerrufen; Inhalt und Anmeldung bleiben unberührt. Danach ein neues erzeugen und `ATA_DASHBOARD_PUBLISH_TOKEN` in der `.env` ersetzen — bis dahin meldet jeder Lauf „Dashboard nicht gesendet" |
| Token abgelaufen | Dasselbe. Das Ablaufdatum steht in der Konsole; die Meldung kommt am Tag danach von selbst |
| Upload klemmt, Grund unklar | `--dashboard-export directory` in der Aufgabenplanung. Der Baum wird weiter geschrieben, nur nicht gesendet — draußen bleibt der letzte gute Stand stehen |
| Passphrase verloren oder verraten | Neue erzeugen, `.env` ändern, dann aus `…\backend`: `.venv\Scripts\python.exe -m ai_trading_analyst.cli publish --full --dashboard-export cloudflare` (schreibt **und** sendet in einem Zug). **Die alten Versionen bleiben bei Cloudflare unter dem alten Schlüssel liegen** — wer sie loswerden will, löscht den **ganzen Worker** und legt einen neuen mit anderem Namen an (dann ab Schritt 3) |
| Alles abschalten | Worker in der Konsole löschen (*Settings → Delete*); der Server merkt davon nichts |
| Server soll nicht mehr exportieren | `--dashboard-export none` in der Aufgabenplanung (Stufe K, Schritt 5) |

## Was danach noch offen ist

**Nichts mehr an der Kette selbst.** Entscheidung **E4** ist umgesetzt:
`wrangler` läuft als Unterprozess aus dem Exportschritt heraus, die Prüfung
der Vorschau-Adressen sitzt darin, die Sicherheits-Header sind seit dem
2026-09-17 dabei. Geschaltet wird über Stufe K, Schritt 5.

Zwei Handgriffe bleiben bewusst Handarbeit:

- **Die Oberfläche baut niemand nächtlich.** Der Tageslauf schreibt nur den
  Baum. Gebaut wird sie mit `publish --full` (ADR 0065), das den
  Zero-Knowledge-Build nach `var\dashboard` legt. Der Upload prüft, dass
  `index.html` und `_headers` dort liegen, und geht sonst gar nicht erst los.
  Nach jeder Änderung am Frontend gehört `publish --full` also wiederholt — sonst geht
  eine alte Oberfläche mit neuen Daten hinaus.
- **Alte Worker-Versionen löscht niemand**, weil Cloudflare es nicht
  anbietet (Schritt 7).

# Laufender Betrieb

## Betriebszustand

**Seit dem 2026-09-01 läuft die Aufgabenplanung täglich** (Eintrag aus
Stufe F, Argumente aus Stufe H). Geschaltet sind: Marktdaten `ibkr`,
Earnings-Termine `finnhub`, Analystenempfehlungen `finnhub`,
Fundamentaldaten `edgar`, Optionsanalyse `ibkr`, Technical Agent
`anthropic`, Research **`none`** (bewusst abgeschaltet — Kostenentscheidung;
die Einzelprobe aus Stufe G Schritt 2 bleibt der Weg für gezielte
Recherchen), Meldung `telegram`.

**Die TWS dient seit dem 2026-12-27 nur noch diesem Programm.** Die Trade
Automation Toolbox läuft nicht mehr; die Ruhezeiten sind abgeschaltet, und
„Read-Only API" ist einzuschalten
([ADR 0079](adr/0079-tws-ohne-zweite-anwendung.md)).

Maßgeblich ist der Argumentstring des Aufgabenplanungs-Eintrags auf dem
Server — dieser Absatz beschreibt ihn nur. Ändert sich der geschaltete
Stand, wird er hier nachgeführt; vor dem 2026-09-01 gab es keinen
automatischen Tageslauf, nur manuell gestartete.

**Der Dashboard-Dienst läuft noch nicht.** Er ist gebaut und beschrieben
(Stufe J), auf dem Server aber noch nicht eingerichtet. Diese Zeile wird
umgeschrieben, sobald er dort steht — bis dahin gibt es genau einen
geplanten Vorgang, den Tageslauf.

**Die Protokolldatei läuft seit dem 2026-09-22.** `logging.file` steht in
der ausgelieferten Konfiguration weiterhin auf `null`; geschaltet ist sie
über `--log-file var/logs/tageslauf.log` in den Argumenten der
Aufgabenplanung — dasselbe Muster wie bei den Anbietern und beim Export, und
aus demselben Grund: Ein Eintrag in der versionierten Datei hinterließe auf
dem Server einen dauerhaften lokalen Diff, den jedes `git pull` vorfindet.

Der Pfad wird gegen die **Projektwurzel** aufgelöst, nicht gegen das
Arbeitsverzeichnis. Die Datei liegt also unter
`C:\Users\Administrator\Documents\TradingViewAnalyzer\var\logs\`, auch wenn
„Starten in" auf `backend` zeigt. `var/logs` legt der Lauf selbst an,
die Rotation begrenzt den Platz auf 5 × 20 MiB.

**Der Export nach draußen läuft seit dem 2026-09-18 im Tageslauf**
(Stufen K und L, [ADR 0060](adr/0060-dashboard-ausserhalb-des-servers.md)
angenommen am 2026-09-17). `dashboard_export.target` steht in der
ausgelieferten Konfiguration weiterhin auf `none`; geschaltet ist er über
`--dashboard-export` in den Argumenten der Aufgabenplanung.

> **Er kostet mehr als die Einzelmessung erwarten ließ.** Am ersten
> produktiven Tag dauerte der Abschnitt hinter `completed_at`
> **42,7 Minuten** — gegenüber 784 Sekunden, die Stufe K Schritt 4 für das
> bloße Schreiben gemessen hatte. Der Gesamtlauf stieg damit von rund 53
> auf **103 Minuten**.
>
> Der Unterschied liegt nicht am Schreiben, sondern am Rechnen: Der Export
> baut bei jedem Lauf **jeden je gelaufenen Analyse-Lauf** neu und holt **je
> historischem Bericht eine eigene Abfrage**. Dieser Anteil wächst mit jedem
> Handelstag, unabhängig davon, wieviel sich geändert hat. Siehe Abschnitt
> „Wo die Zeit eines Laufs bleibt"; die Zerlegung dieses Abschnitts steht
> noch aus.

## Nach jedem Serverneustart

Die TWS von Hand starten und anmelden. Ohne angemeldete Sitzung entscheidet der
Dispatcher nicht einmal, ob heute ein Handelstag ist — er meldet Rückgabewert 1
und versucht es beim nächsten Start erneut, bis die Nachholfrist abläuft.

## Sicherung

Doc 10 §15 fordert ein tägliches Datenbank-Backup mit Restore-Test. Das
MVP setzt davon die einfache Stufe um: **ein täglicher `pg_dump` über die
Aufgabenplanung, in einen eigenen Ordner auf demselben Laufwerk.**

> **Bewusste Einschränkung** (Beschluss vom 2026-09-01): Die Ablage liegt
> *nicht* außerhalb des primären Datenvolumes, wie Doc 10 §15 es als
> Zielbild nennt. Sie schützt gegen Softwarefehler, Fehlbedienung und eine
> kaputte Migration — **nicht** gegen den Ausfall der Platte selbst.
>
> **Die Neubewertung liegt vor.** Die Bedingung „nach stabilem Betrieb" ist
> erfüllt; [ADR 0070](adr/0070-sicherung-ausser-haus.md) beantwortet die
> Frage (Objektspeicher, Schreibrecht ohne Löschrecht, Verschlüsselung gegen
> einen öffentlichen Schlüssel, neunzig Tage). Der Anbieter ist seit dem
> 2026-10-09 entschieden: **AWS S3**. Die Umsetzung steht unten unter
> „Die Sicherung außer Haus"; **bis der dortige Task läuft, gilt dieser
> Absatz unverändert weiter.**

### Die Ablage zuerst festlegen

`C:\ata-backups`. Ein Laufwerk `D:` gibt es auf diesem Server **nicht** —
die früheren Beispiele in diesem Dokument nannten `D:\backups\ata`, und das
war nie ausführbar. Aufgefallen ist es am **2026-10-09**, beim ersten
Handlauf überhaupt: Das Skript endete korrekt mit Rückgabewert 2 und „Ein
Laufwerk mit dem Namen D ist nicht vorhanden."

> **Das ist derselbe Befund wie AUDIT-003-002, nur eine Ebene tiefer.** Dort
> war das Verfahren beschrieben und der Task nie eingetragen; hier war der
> Pfad beschrieben und nie angelegt. Eine Anleitung, die niemand einmal
> ausgeführt hat, ist eine Vermutung.

Vor einer Änderung des Pfades erst nachsehen, was es gibt:

```powershell
Get-PSDrive -PSProvider FileSystem |
  Select-Object Name, @{n='Frei_GB';e={[int]($_.Free/1GB)}}
```

**Warum `C:` vertretbar ist, obwohl dort auch PostgreSQL liegt:** Die lokale
Sicherung deckt den Fall „gestern ging etwas kaputt" — da zählt
Geschwindigkeit. Gegen den Verlust der Platte wirkt sie ohnehin nicht, und
das sagt der Kasten unten auch. Diesen Fall deckt seit
[ADR 0070](adr/0070-sicherung-ausser-haus.md) die Auslagerung. Ein zweites
Laufwerk wäre für den schnellen Wiederanlauf besser und bleibt die bessere
Wahl, sobald eines da ist.

Platzbedarf: vierzehn Tage × einige hundert Megabyte, also **rund 5 GB**.
Läuft `C:` voll, nimmt das den Tageslauf mit.

**Der Pfad steht an drei Stellen und muss überall gleich sein:** im
Sicherungs-Task (`-Ziel`), in der Zählprobe (`-Quelle`) und beim Wächter
(`--backup-dir`). Weicht die dritte ab, meldet der Wächter jede Nacht eine
fehlende Sicherung, die es gibt.

### Zugang und Passwort: aus `ATA_DATABASE_URL`

**Nichts anzulegen.** Die Skripte lesen Rechner, Port, Rolle, Datenbankname
und Passwort aus derselben Quelle wie die Anwendung — erst die
Umgebungsvariable `ATA_DATABASE_URL`, sonst die `.env` im
Projektwurzelverzeichnis (`scripts\datenbank-zugang.ps1`). Das Passwort geht
über `PGPASSWORD` in der Prozessumgebung weiter, nie über eine
Kommandozeile und nie in die Task-Argumente — die sind im Aufgabenplaner für
jeden lesbar, der den Rechner sieht.

> **Warum nicht ein Vorgabewert im Skript.** Bis zum 2026-10-10 stand dort
> `ai_trading_analyst` als Standard. Diese Datenbank gibt es auf dem Server
> nicht, und der erste Handlauf endete mit *„Datenbank »ai_trading_analyst«
> existiert nicht"*. Ein fest verdrahteter Name ist eine Behauptung über eine
> Umgebung, die das Skript nicht kennt; der Zugang der Anwendung ist dagegen
> per Definition richtig — läuft der Tageslauf, stimmt er.
>
> Es gibt deshalb **keinen Ersatzwert**: Fehlt `ATA_DATABASE_URL`, bricht das
> Skript mit Rückgabewert 2 ab. Ein geratener Datenbankname ist schlimmer als
> keiner, weil er wie eine Sicherung aussieht.

Eine `pgpass.conf` ist nicht mehr nötig. Liegt eine, greift sie weiterhin,
wenn die URL kein Passwort trägt oder `-Datenbank`/`-Benutzer` ausdrücklich
überschrieben werden.

**Kein Aufruf fragt interaktiv.** Alle tragen `--no-password`: In der
Aufgabenplanung gibt es keine Konsole, und eine Eingabeaufforderung hieße
dort, dass der Vorgang bis zum Zeitlimit **hängt** statt mit einer Meldung
zu scheitern.

### Ein Recht für die Zählprobe

Die Zählprobe legt eine Wegwerfdatenbank an. Dafür braucht die Rolle das
Recht `CREATEDB` — ohne es endet sie mit *„keine Berechtigung, um Datenbank
zu erzeugen"*. Einmalig, als `postgres`:

```powershell
& $psql --username=postgres --dbname=postgres --command="ALTER ROLE ata CREATEDB;"
```

Die Alternative ist `-VerwaltungsBenutzer postgres` an der Zählprobe, dann
wird aber jedes Mal das Superuser-Passwort gebraucht. `CREATEDB` an die
Anwendungsrolle zu geben ist das kleinere Übel: Es erlaubt das Anlegen neuer
Datenbanken, nicht den Zugriff auf fremde.

### Die Skripte

Sie liegen **im Repository** unter `scripts\` und wandern damit mit `git
pull` mit. Anders als die `.env` enthalten sie kein Geheimnis — es steht in
der `.env` bzw. in der Umgebung, nicht im Skript. Ein Sicherungsskript, das
nur auf einem Rechner existiert und nirgends versioniert ist, wäre selbst
ein Ausfallrisiko.

| Skript | Zweck |
|---|---|
| `scripts\sicherung.ps1` | täglicher Dump, Lesbarkeitsprüfung, Aufräumen alter Stände |
| `scripts\sicherung-probe.ps1` | Zählprobe: Wiederherstellung in eine Wegwerfdatenbank |
| `scripts\sicherung-extern-probe.ps1` | Zählprobe der **externen** Kopie; läuft nicht auf dem Server |
| `scripts\postgres-werkzeuge.ps1` | findet `pg_dump`, `pg_restore` und `psql`; von den anderen eingebunden |
| `scripts\s3-ziel.ps1` | zerlegt eine S3-URI in Eimer und Objektschlüssel |
| `scripts\datenbank-zugang.ps1` | liest den Zugang aus `ATA_DATABASE_URL` — dieselbe Quelle wie die Anwendung |
| `scripts\pruefe-postgres-werkzeuge.ps1` | prüft die Werkzeugsuche und die Syntax **aller** Skripte hier |
| `scripts\pruefe-sicherung.ps1` | prüft die Leitplanken der Auslagerung |

> **Die PostgreSQL-Werkzeuge liegen auf diesem Server nicht im Suchpfad.**
> Der Installer trägt sein `bin`-Verzeichnis nicht zwangsläufig ein; ein
> blankes `psql` endet mit „wurde nicht als Name eines Cmdlet … erkannt".
> Die Skripte suchen deshalb selbst: erst ein ausdrücklich genanntes
> `-PgBin`, dann den Suchpfad, zuletzt
> `C:\Program Files\PostgreSQL\<Fassung>\bin` in der neuesten Fassung.
> Finden sie nichts, enden sie mit Rückgabewert 2 und sagen, was fehlt —
> statt mitten in der Nacht an einem Tippfehler-artigen Fehler zu scheitern.
>
> Liegen die Werkzeuge woanders:
> `powershell.exe -NoProfile -File scripts\sicherung.ps1 -Ziel C:\ata-backups -PgBin "D:\pgsql\bin"`

Erster Lauf von Hand, um zu sehen, dass er trägt:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
powershell.exe -NoProfile -File scripts\sicherung.ps1 -Ziel C:\ata-backups
echo $LASTEXITCODE
```

Erwartet: `0`, eine erste Zeile, die Datenbank, Rechner, Rolle **und die
Quelle des Zugangs** nennt, dann „Sicherung erfolgreich" mit Größenangabe und
eine `.dump`-Datei im Zielordner. **Rückgabewert 2 heißt: keine brauchbare
Sicherung** — der Grund steht darüber und zusätzlich in
`sicherung.log` neben den Dumps.

Zwei Eigenschaften des Skripts, die den Unterschied machen:

- Es **prüft den Dump auf Lesbarkeit** (`pg_restore --list`), nicht nur auf
  Vorhandensein. Ein abgebrochener Schreibvorgang hinterlässt ebenfalls eine
  Datei.
- Es **räumt erst nach einer erfolgreichen Sicherung auf.** Umgekehrt
  löschte ein fehlgeschlagener Lauf die letzten funktionierenden Stände.
- Eine **abgebrochene Datei bleibt liegen** — absichtlich, als Zeuge. Die
  Zählprobe und der Wächter übergehen beide alles unter 1 KiB; ohne diese
  Schranke probte die Zählprobe die Ruine eines gescheiterten Dumps und
  meldete „0,0 MB", wie am 2026-10-10 geschehen.

### In die Aufgabenplanung

| Feld | Wert |
|---|---|
| Name | `AI Trading Analyst — Sicherung` |
| Trigger | Täglich, Beginn **23:45** (siehe unten) |
| Programm | `powershell.exe` |
| Argumente | `-NoProfile -File C:\Users\Administrator\Documents\TradingViewAnalyzer\scripts\sicherung.ps1 -Ziel C:\ata-backups` |

Anders als der Tageslauf braucht diese Aufgabe **keine** angemeldete Sitzung
— sie spricht nur PostgreSQL an, nicht die TWS. „Unabhängig von der
Benutzeranmeldung ausführen" ist hier richtig.

> **Warum 23:45 und nicht 22:00.** Das Dispatch-Fenster endet um 21:30, aber
> der Lauf selbst dauert seit dem Export-Umbau **103 Minuten** (siehe
> Betriebszustand). Ein um 21:30 gestarteter Versuch arbeitet damit bis
> gegen 23:15. Eine Sicherung um 22:00 träfe ihn mitten in der Arbeit.
>
> Gesichert wird **nach** dem Lauf, nicht davor. Der entscheidende Grund ist
> die Unveränderlichkeit: Läufe schreiben anfügend, Migrationen laufen von
> Hand — der Tageslauf **kann** den Vortagesstand nicht beschädigen, eine
> Vorher-Sicherung schützte also vor nichts. Umgekehrt entsteht der einzige
> unersetzliche Neubestand des Tages **im** Lauf: die rund 400
> Optionsnotierungen, die es nie wieder gibt
> ([ADR 0058](adr/0058-optionsvorschlaege-im-rueckblick.md)).

Die Spalte **„Letztes Ausführungsergebnis"** im Aufgabenplaner ist das
einzige Signal, das ohne Zutun sichtbar wird. Sie zeigt genau den
Rückgabewert des Skripts; deshalb meldet es einen Fehlschlag als 2 und nicht
als 0.

### Zählprobe

Einmal bei der Einrichtung, danach bei jedem Pflegetermin:

```powershell
powershell.exe -NoProfile -File scripts\sicherung-probe.ps1 -Quelle C:\ata-backups
```

Das Skript stellt den jüngsten Dump in die Wegwerfdatenbank
`ata_restore_probe` wieder her, zählt `intraday_bars`, `analysis_runs`,
`stock_reports` und `stocks`, stellt die Produktivzahlen daneben und wirft
die Wegwerfdatenbank wieder weg — auch nach einem Abbruch.

**Die Produktivdatenbank wird nie beschrieben.** Der Zielname steht fest im
Skript und ist kein Parameter: Ein Parameter ließe sich mit dem
Produktivnamen belegen, und das Skript löscht seine Zieldatenbank am Ende.

Seither hinzugekommene Läufe erklären eine Differenz zwischen beiden Spalten.
Eine Null erklärt nichts.

**Abnahmekriterium:** ein automatisch entstandener Dump und eine
durchgespielte Zählprobe.

### Die Sicherung außer Haus

Umsetzung von [ADR 0070](adr/0070-sicherung-ausser-haus.md). Die lokale
Sicherung oben bleibt unverändert — die Auslagerung ist ein **zusätzliches
Glied derselben Kette**, kein zweiter Task:

**Dump → Lesbarkeitsprüfung → Verschlüsseln → Hochladen → Aufräumen.**

Hochgeladen wird nur, was `pg_restore --list` schon als lesbar bestätigt hat.
Eine abgebrochene Datei außer Haus zu tragen wäre schlimmer als keine: Sie
sähe dort wie eine Sicherung aus.

#### 1. Der Schlüssel, bevor irgendetwas hochgeht

[`age`](https://github.com/FiloSottile/age/releases) herunterladen
(`age-windows-amd64.zip`), entpacken, Verzeichnis notieren. Dann **einmal**
ein Schlüsselpaar erzeugen — am besten auf dem Arbeitsrechner, nicht auf dem
Server:

```powershell
age-keygen -o ata-age.key
```

Die Datei enthält beides:

```
# public key: age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p
AGE-SECRET-KEY-1GFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPQ4EGAEA
```

| Teil | Wohin |
|---|---|
| `age1…` (öffentlich) | in die Task-Argumente auf dem Server |
| `AGE-SECRET-KEY-1…` (privat) | **nur** in den Passwortmanager und auf die Notfallkarte aus Stufe L |

> **Geht der private Schlüssel verloren, sind alle externen Sicherungen
> wertlos.** Es gibt keine Hintertür — das ist der Zweck des Verfahrens. Er
> gehört neben `ATA_DASHBOARD_EXPORT_PASSPHRASE`.
>
> Umgekehrt ist es kein Fehler, dass auf dem Server **nur** der öffentliche
> Teil liegt: Wer ihn dort findet, kann verschlüsseln und nichts lesen. Das
> Skript weist einen privaten Schlüssel an dieser Stelle deshalb ab.

#### 2. Der Eimer bei AWS

Drei Einstellungen, die nur zusammen wirken — eine allein genügt nicht.
Object Lock muss **bei der Anlage** eingeschaltet werden:

```bash
aws s3api create-bucket --bucket ata-sicherung \
    --region eu-central-1 \
    --create-bucket-configuration LocationConstraint=eu-central-1 \
    --object-lock-enabled-for-bucket

aws s3api put-object-lock-configuration --bucket ata-sicherung \
    --object-lock-configuration \
    'ObjectLockEnabled=Enabled,Rule={DefaultRetention={Mode=GOVERNANCE,Days=90}}'

aws s3api put-public-access-block --bucket ata-sicherung \
    --public-access-block-configuration \
    'BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true'
```

Die Aufbewahrungsfrist steht damit **am Eimer** und nicht im Skript. Das ist
der Punkt: Eine Frist im Skript kann der ändern, der das Skript ändern kann.

Gelöscht wird durch eine Lebenszyklusregel, nicht durch den Server — der hat
dieses Recht ja gerade nicht.

**Hier liegt eine Falle, und sie kostet die doppelte Aufbewahrung.** Object
Lock verlangt Versionierung, der Eimer ist also versioniert. In einem
versionierten Eimer löscht `Expiration.Days` **nichts**: Es setzt eine
Löschmarkierung und macht die Fassung damit nur „nicht mehr aktuell". Die
Bytes räumt erst `NoncurrentVersionExpiration` weg — und deren Uhr beginnt
genau dann. Zweimal 100 Tage heißen also 200 Tage Speicher und 200 Tage
Rechnung.

Deshalb zwei Regeln. Die erste setzt bei 100 Tagen die Markierung und räumt
die Fassung einen Tag später weg; die zweite beseitigt die Markierung, die
sonst für immer stehen bliebe. Beides muss getrennt stehen:
`ExpiredObjectDeleteMarker` und `Expiration.Days` dürfen sich keine Regel
teilen.

```bash
aws s3api put-bucket-lifecycle-configuration --bucket ata-sicherung \
    --lifecycle-configuration '{"Rules":[
      {"ID":"neunzig-tage","Status":"Enabled","Filter":{"Prefix":""},
       "Expiration":{"Days":100},
       "NoncurrentVersionExpiration":{"NoncurrentDays":1}},
      {"ID":"marken-aufraeumen","Status":"Enabled","Filter":{"Prefix":""},
       "Expiration":{"ExpiredObjectDeleteMarker":true}}]}'
```

**Die 100 statt 90** sind der Abstand zur Aufbewahrungsfrist: Die
Löschmarkierung selbst wäre von Object Lock nie aufgehalten worden, das
Wegräumen der Fassung dagegen schon. Zehn Tage Luft sind billiger als eine
Regel, die Fehler erzeugt, die niemand liest.

> **GOVERNANCE und nicht COMPLIANCE.** `COMPLIANCE` kann niemand aufheben,
> auch nicht das Root-Konto. Gegen die Bedrohung, um die es hier geht, wirkt
> `GOVERNANCE` genauso: Der Angreifer hat die Zugangsdaten des Servers, und
> die tragen `s3:BypassGovernanceRetention` nicht. Was `COMPLIANCE`
> zusätzlich abdeckt, ist die Übernahme des AWS-Kontos selbst; was es kostet,
> ist die Unumkehrbarkeit jeder Fehlkonfiguration — ein versehentlich
> hochgeladenes Objekt ist neunzig Tage unlöschbar und wird neunzig Tage
> bezahlt. Die Begründung steht im Nachtrag zu ADR 0070.

#### 3. Der Zugang, der nur schreiben darf

Ein eigener IAM-Benutzer, **nicht** der eigene Administrationszugang. Die
Richtlinie nennt genau ein erlaubtes Recht und verbietet die gefährlichen
ausdrücklich — ein `Deny` wiegt bei AWS jedes `Allow` auf, auch ein später
versehentlich hinzugefügtes:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    { "Sid": "NurAnlegen",
      "Effect": "Allow",
      "Action": "s3:PutObject",
      "Resource": "arn:aws:s3:::ata-sicherung/*" },
    { "Sid": "NichtsAnderes",
      "Effect": "Deny",
      "Action": [
        "s3:GetObject", "s3:DeleteObject", "s3:DeleteObjectVersion",
        "s3:PutObjectRetention", "s3:PutObjectLegalHold",
        "s3:BypassGovernanceRetention", "s3:PutBucketPolicy",
        "s3:PutLifecycleConfiguration", "s3:PutObjectLockConfiguration"
      ],
      "Resource": [
        "arn:aws:s3:::ata-sicherung", "arn:aws:s3:::ata-sicherung/*" ] }
  ]
}
```

`s3:PutObjectRetention` steht mit im `Deny`, weil es sonst die Frist aus
Punkt 2 wieder aushebeln könnte — der Server darf die Aufbewahrung seiner
eigenen Sicherung nicht verkürzen.

> Das Skript lädt mit `aws s3api put-object` hoch und nicht mit `aws s3 cp`.
> Der Grund ist **nicht**, dass `s3 cp` Leserechte bräuchte — das tut es
> entgegen einer naheliegenden Annahme nicht. Der Grund ist Eindeutigkeit:
> genau eine Anfrage, kein Transfermanager, bei einem Fehlschlag genau eine
> Ursache.
>
> Der Preis sind **5 GiB als Obergrenze** eines einzelnen PutObject. Der Dump
> liegt heute bei einigen hundert Megabyte. Wird es eng, ist
> `s3api create-multipart-upload` der Weg — damit die Fehlermeldung
> `EntityTooLarge` um zwei Uhr nachts einordenbar ist.

Die Zugangsdaten gehören in die Umgebung des Dienstkontos, **nicht** in die
Task-Argumente — dasselbe Argument wie beim Datenbankpasswort:

```powershell
[Environment]::SetEnvironmentVariable('AWS_ACCESS_KEY_ID', 'AKIA…', 'Machine')
[Environment]::SetEnvironmentVariable('AWS_SECRET_ACCESS_KEY', '…', 'Machine')
[Environment]::SetEnvironmentVariable('AWS_DEFAULT_REGION', 'eu-central-1', 'Machine')
```

Dazu die [AWS CLI v2](https://awscli.amazonaws.com/AWSCLIV2.msi) auf dem
Server.

#### 4. Der Task bekommt zwei Argumente mehr

| Feld | Wert |
|---|---|
| Name | `AI Trading Analyst — Sicherung` (derselbe Task) |
| Argumente | `-NoProfile -File C:\Users\Administrator\Documents\TradingViewAnalyzer\scripts\sicherung.ps1 -Ziel C:\ata-backups -ExternesZiel s3://ata-sicherung/ -AgeEmpfaenger age1…` |

Liegen `age.exe` oder `aws.exe` nicht im Suchpfad des Dienstkontos — und der
ist **nicht** der der angemeldeten Sitzung —, kommen `-AgePfad` und
`-AwsPfad` mit vollem Pfad dazu. Genau wie `-PgBin` oben, und aus demselben
Grund.

Erster Lauf von Hand:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
powershell.exe -NoProfile -File scripts\sicherung.ps1 `
    -Ziel C:\ata-backups `
    -ExternesZiel s3://ata-sicherung/ `
    -AgeEmpfaenger age1…
echo $LASTEXITCODE
```

Erwartet: `0` und vier zusätzliche Zeilen im Protokoll — Verschlüsselung,
Hochladen mit Größe, „Auslagerung erfolgreich", dann das Aufräumen.

**Rückgabewert 2 nach dem Dump heißt: lokal gesichert, aber nur hier.** Das
Aufräumen unterbleibt dann, und die verschlüsselte Datei bleibt liegen — sie
lässt sich von Hand hochladen, ohne den Dump erneut zu verschlüsseln. Der
Zustand „gesichert, aber nur hier" ist genau der, den ADR 0070 beendet, und
er soll deshalb sichtbar sein.

#### 5. Die Zählprobe der externen Kopie

Die tägliche Probe oben prüft die **lokale** Kopie. Ob die hochgeladene
Datei wieder herunterkommt und sich entschlüsseln lässt, prüft sie nicht —
und darauf kommt es an, wenn der Server verloren ist.

**Nicht auf dem Server**, sondern auf dem Arbeitsrechner: Das Skript braucht
den privaten Schlüssel und einen Zugang mit Leserecht. Beides hat auf dem
Server nichts zu suchen, und der Zugang von Punkt 3 kann diese Prüfung gar
nicht ausführen.

```powershell
pwsh -NoProfile -File scripts\sicherung-extern-probe.ps1 `
    -Quelle s3://ata-sicherung/ `
    -SchluesselDatei C:\Users\thomas\ata-age.key
```

Es holt das neueste Objekt, entschlüsselt es, lässt `pg_restore --list`
darüber laufen und räumt danach auf — **auch nach einem Abbruch**, denn was
dort liegt, ist ein entschlüsselter Produktivbestand.

**Einmal bei der Einrichtung, danach bei jedem Pflegetermin.** Ohne sie
entsteht genau die Art Vertrauen, die dieses Projekt schon einmal enttäuscht
hat: Das Verfahren war beschrieben und nie eingerichtet (AUDIT-003-002).

**Abnahmekriterium:** ein automatisch entstandener Dump, ein Objekt im Eimer
und eine durchgespielte externe Zählprobe.

### Wiederherstellung

Die Zählprobe beweist, dass ein Dump **lesbar** ist. Sie sagt nicht, wie man
ihn zurückspielt — und das ist der Handgriff, der im Ernstfall zählt.
Doc 10 §15 nennt „dokumentierter Wiederherstellungsprozess" als eine der fünf
Mindestanforderungen.

**Der Grundsatz ist derselbe wie im Sicherungsskript: erst das Neue
aufbauen, dann das Alte wegräumen.** Die beschädigte Datenbank wird
umbenannt und nicht gelöscht. Geht die Wiederherstellung schief, ist sie noch
da; ein `DROP DATABASE` als erster Schritt nähme die letzte Rückfallebene.

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
. .\scripts\postgres-werkzeuge.ps1
$psql      = Finde-PostgresWerkzeug -Name 'psql'
$pgRestore = Finde-PostgresWerkzeug -Name 'pg_restore'
$dump      = (Get-ChildItem C:\ata-backups\*.dump | Sort-Object LastWriteTime -Descending)[0].FullName
$dump      # ansehen: ist das der Stand, den man will?
```

**1. Den Tageslauf anhalten.** Sonst schreibt der nächste 15-Minuten-Start in
die halb hergestellte Datenbank.

```powershell
Disable-ScheduledTask -TaskName 'AI Trading Analyst - Dispatch'
```

**2. Verbindungen kappen und die alte Datenbank beiseitelegen.**

```powershell
& $psql --username=postgres --dbname=postgres --command @"
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE datname = 'ai_trading_analyst' AND pid <> pg_backend_pid();
"@
& $psql --username=postgres --dbname=postgres --command @"
-- Der Name steht in ATA_DATABASE_URL; hier und unten entsprechend ersetzen.
ALTER DATABASE ai_trading_analyst RENAME TO ai_trading_analyst_alt;
"@
```

**3. Leere Zieldatenbank anlegen und zurückspielen.**

```powershell
& $psql --username=postgres --dbname=postgres --command "CREATE DATABASE ai_trading_analyst OWNER ata;"
& $pgRestore --username=ata --dbname=ai_trading_analyst --no-owner --exit-on-error $dump
echo $LASTEXITCODE
```

`--exit-on-error` ist wichtig: Ohne diesen Schalter arbeitet `pg_restore`
über Fehler hinweg und endet mit 0 — man hätte dann eine unvollständige
Datenbank und keinen Hinweis darauf.

**4. Den Schemastand prüfen.** Der Dump trägt den Stand, den er zur
Sicherungszeit hatte; der Code kann inzwischen weiter sein.

```powershell
cd backend
.venv\Scripts\python.exe -m alembic current
.venv\Scripts\python.exe -m alembic heads
```

Weichen sie ab, `alembic upgrade head` — das ist der reguläre Weg und in
Stufe B beschrieben.

**5. Gegenprobe, dann aufräumen.** Erst wenn die Zahlen stehen, darf die
umbenannte Datenbank weg:

```powershell
& $psql --username=ata --dbname=ai_trading_analyst --command @"
SELECT 'intraday_bars' AS tabelle, count(*) FROM intraday_bars
UNION ALL SELECT 'analysis_runs',  count(*) FROM analysis_runs
UNION ALL SELECT 'option_quotes',  count(*) FROM option_quotes
UNION ALL SELECT 'stock_reports',  count(*) FROM stock_reports;
"@
```

**6. Den Tageslauf wieder einschalten.**

```powershell
Enable-ScheduledTask -TaskName 'AI Trading Analyst - Dispatch'
```

> **Was ein Dump nicht enthält:** die `.env` mit den `ATA_*`-Geheimnissen
> (sie liegt nicht in der Datenbank und gehört in den Passwortmanager — für
> `ATA_DASHBOARD_EXPORT_PASSPHRASE` ist das zwingend, siehe Stufe L), die
> `pgpass.conf`, und alles unter `var/`. Quellcode, Konfiguration,
> Watchlisten und Skripte kommen aus Git.

**Abnahmekriterium:** Die Wiederherstellung ist einmal in die
Wegwerfdatenbank der Zählprobe durchgespielt worden — nicht in den
Produktivbestand.

## Der Wächter

Der Tageslauf meldet seinen eigenen Ausfall — solange er bis zu seiner
Meldelogik kommt. Am 2026-09-22 kam er es nicht: `--log-file` stand ohne
Pfad in den Argumenten, `argparse` beendete jeden der rund 17 Startversuche
mit Rückgabewert 2, und weil nie eine Zeile in `dispatcher_runs` entstand,
gab es auch nichts, was sich hätte melden können. Der Tag fiel lautlos aus.

`cli watchdog` prüft von außen ([ADR 0071](adr/0071-waechter-ausserhalb-des-laufs.md))
drei voneinander unabhängige Fragen:

1. Gab es heute einen erledigten Lauf?
2. Wie alt ist die jüngste Sicherung?
3. **Liegt eine verschlüsselte Sicherung unversandt in der Ablage?**

Er braucht weder TWS noch Watchlist noch Modellzugang — er muss gerade dann
arbeiten, wenn davon etwas ausgefallen ist.

> **Zur dritten Frage.** Eine frische lokale Sicherung sagt nichts darüber,
> ob sie außer Haus ankam: Scheitert der Upload, liegt der Dump trotzdem
> brauchbar da, und die zweite Frage wäre zufrieden. `sicherung.ps1` lässt
> die `.age`-Datei nach einem gescheiterten Upload **absichtlich** liegen und
> löscht sie nach einem gelungenen sofort — ihr Vorhandensein ist damit die
> Aussage. Ohne diese Frage wäre die Auslagerung der nächste stille Ausfall
> dieses Betriebs, und zwar genau der, den AUDIT-003-002 schon einmal
> hervorgebracht hat.
>
> Sie braucht kein neues Argument: Dasselbe `--backup-dir` wie Frage 2.

### In die Aufgabenplanung

| Feld | Wert |
|---|---|
| Name | `AI Trading Analyst — Waechter` |
| Trigger | Täglich, Beginn **23:15** |
| Programm | `C:\Users\Administrator\Documents\TradingViewAnalyzer\backend\.venv\Scripts\python.exe` |
| Starten in | `C:\Users\Administrator\Documents\TradingViewAnalyzer\backend` |

Argumente:

```
-m ai_trading_analyst.cli watchdog --notification-channel telegram --telegram-chat-id <CHAT_ID> --backup-dir C:\ata-backups --log-file var/logs/waechter.log
```

Wie die Sicherung braucht er **keine** angemeldete Sitzung. Zeitlimit
15 Minuten; er ist in Sekunden fertig.

**23:15 und nicht später:** Er fragt nach dem *heutigen* Handelstag in
Börsenzeit. Nach Mitternacht wäre „heute" bereits der Folgetag, und er
prüfte einen Lauf, der noch gar nicht fällig ist. Vor der Sicherung um 23:45
zu laufen ist Absicht: Er meldet dann den Stand der **gestrigen** Sicherung,
und ein Ausfall fällt einen Tag früher auf als bei umgekehrter Reihenfolge.

### Was die Rückgabewerte sagen

| Wert | Bedeutung |
|---|---|
| 0 | nichts zu melden |
| 1 | Befund gemeldet — in Telegram steht, welcher |
| 2 | **Befund vorhanden, die Meldung ging nicht hinaus** — oder Konfigurationsfehler |

Der Wert 1 ist hier kein Fehler des Wächters, sondern seine Arbeit. Der
Wert 2 ist der schlechteste Fall: Es gibt einen Befund, und niemand erfährt
davon.

### Was er unterscheidet

„Es lief nichts" ist keine Diagnose. Er nennt deshalb, **welche** Stufe
gerissen ist:

| Was er vorfindet | Was das heißt |
|---|---|
| kein einziger Versuch | Die Aufgabenplanung hat nicht gestartet — oder der Start scheiterte vor dem Programm. Dann steht in „Letztes Ausführungsergebnis" eine **2**, und der Argumentstring ist der erste Verdacht. |
| Versuche, aber keiner erledigt | Das Programm lief und kam nicht durch. Der letzte Fehlertext steht in der Meldung. |
| ein Lauf steht seit über drei Stunden auf `running` | **Er hängt und hält die Sperre.** Alle weiteren Starts enden bei `IN_PROGRESS`. Diesen Fall meldet seit ADR 0074 der Lauf selbst, gegen 15:00 — der Wächter schweigt dann (siehe unten). Kommt er hier doch, hat **niemand** geredet: die Meldung ging nicht hinaus, oder nach Fristablauf gab es keinen Start mehr. |
| die Datenbank ist nicht erreichbar | Der Tageslauf kann dann weder arbeiten noch sich melden. |

Ein Lauf, der seit **weniger** als drei Stunden arbeitet, ist kein Befund:
Ein regulärer Lauf dauert rund 103 Minuten.

### Drei Dinge, die er nicht tut

**Wo er sich mit der Meldung des Laufs überschneidet.** Beim hängenden Lauf
reden inzwischen beide — der Dispatcher gegen 15:00 („… haengt", oben in
diesem Dokument), der Wächter um 23:15. Doppelt kommt es trotzdem nicht: Der
Dispatcher vermerkt seine Meldung, und der Wächter sagt zu allem nichts, was
schon gemeldet ist. Hörst du den Wächter zu einem Hänger, ist die erste
Meldung also **nicht** angekommen.

Umgekehrt gilt das nicht: Der Vermerk hängt am **Handelstag**, nicht an der
Ursache. Eine Meldung „ausgefallen" zu einem früheren Fehlversuch desselben
Tages hält den Wächter abends ebenfalls still. Die Gegenprobe ist die Spalte
„Letztes Ausführungsergebnis" im Aufgabenplaner.

- **Er greift nicht ein.** Kein Nachstarten, kein Freigeben der Sperre. Ein
  Wächter, der eingreift, ist ein zweiter Dispatcher mit eigenen Fehlern.
- **Er wiederholt nicht, was der Tageslauf schon gemeldet hat.** Ging für
  heute bereits eine Ausfallmeldung hinaus, schweigt er zum Lauf. Ein
  Wächter, den man wegen Lärm ignoriert, ist keiner. Die Sicherung prüft er
  trotzdem — von der weiß der Tageslauf nichts.
- **Er kennt den Börsenkalender nicht.** Der kommt von der TWS, und die kann
  ausgefallen sein. Er rechnet mit der Wochentagsnäherung — an einem
  Börsenfeiertag meldet er deshalb einen Ausfall, den es nicht gab. Die
  Meldung sagt das dazu. Die umgekehrte Verwechslung wäre schlimmer.

> **Eine Datei unter 1 KiB gilt ihm nicht als Sicherung.** `sicherung.ps1`
> räumt bewusst erst nach einer erfolgreichen Sicherung auf und lässt eine
> abgebrochene Datei liegen. Nach dem Alter allein gefragt, sähe genau diese
> Ruine wie eine frische Sicherung aus. Das ist eine Schranke, kein Beweis —
> ob ein Dump lesbar ist, sagt nur die Zählprobe.

**Abnahmekriterium:** Ein Lauf mit `--notification-channel dry_run` zeigt
„nichts zu melden" an einem Tag mit erledigtem Lauf; ein Lauf mit
`--backup-dir` auf ein leeres Verzeichnis meldet die fehlende Sicherung.

## Pflege

Gemessene Zahlen altern genauso still wie geratene — nur mit besserem
Gewissen. Deshalb ein fester Turnus: **quartalsweise, nächster Termin
2026-12-01.** Drei Gruppen:

1. **Gemessene Schwellen** in `config/default.yaml` (`scoring.thresholds`,
   `analyst_buy_share`, `options_annualized_return`): Messläufe
   `.venv\Scripts\python.exe -m ai_trading_analyst.cli ratings --watchlist --output ...`
   und `... cli options --provider ibkr --watchlist --output ...`, Auswertung
   mit `... cli calibrate-scores`, Nachziehen nach dem Muster „messen, dann
   festlegen" ([ADR 0045](adr/0045-schwellen-der-score-teilwerte.md),
   [ADR 0048](adr/0048-optionsanalyse-im-tageslauf.md)). Die
   **Options-Schwellen** haben einen Zusatzanlass außer der Reihe: eine
   unruhige Marktphase verschiebt die ganze Prämienverteilung (ADR 0048 —
   „kurzlebiger als die übrigen").
2. **LLM-Preislisten** (`research.pricing`, `technical_agent.pricing`) —
   von Hand gepflegt, gegen den aktuellen Anthropic-Katalog prüfen. Sie
   speisen nur die Kostenschätzung im Protokoll; ein veralteter Wert fällt
   nirgends von allein auf.
3. **Modell-Identifier** (`llm.research`, `llm.technical`, jeweils samt
   `fallback_model`) — gegen den dann aktuellen Katalog.
4. **Gemeldete Schwachstellen in Abhängigkeiten.** Der Workflow
   `.github/workflows/audit.yml` läuft wöchentlich und meldet, ohne zu
   blockieren — ob ein Fund gefährlich ist, hängt daran, wie das Paket
   genutzt wird. Die offenen Meldungen gehören einmal je Turnus angesehen
   und beschieden: aktualisieren, oder mit Begründung stehen lassen.

   **Offen stehen gelassen (Stand 2026-12-27): auf der npm-Seite nichts.**
   `npm audit` meldet keinen Fund.

   Bisher Beschiedenes, damit ein wiederkehrender Fund wiedererkannt wird:

   - **2026-12-27, 23 npm-Funde** (5 critical, 9 high, 9 moderate) — u. a.
     `next` 15 (RCE in der Bildoptimierung), `vite`, `undici`, `ws`,
     `sharp`, `cross-spawn`, `tinypool`. `npm audit fix` ohne `--force` hat
     alles bis auf `vitest` 3 innerhalb der bestehenden Bereiche gehoben,
     darunter `wrangler` 4.135 → 4.177 (Untergrenzen von `next` und
     `wrangler` in `package.json` nachgezogen) — und damit die Node-Mindestfassung
     auf **22.19** (Stufe J, Schritt 1). Für `vitest` 3 gibt es keine
     berichtigte Fassung; gehoben auf **4.1.12**, die kleinste, die beide
     Funde (`tinypool`, `@vitest/mocker`) behebt. `npm audit` schlug
     stattdessen `vitest@2.0.5` vor, das selbst betroffen ist.
   - **2026-09-09, `js-yaml`** 4.3.1 transitiv über vitest: über
     `overrides` auf `^4.3.2` gehoben. Ein `npm audit fix` hätte damals
     `@vitest/mocker` von seinem `vite` getrennt (Commit 687ed2f).
     Am 2026-12-27 entfallen: Mit ESLint 10 ist `js-yaml` nicht mehr in
     der Lock-Datei, der Override ist entfernt.
   - **2026-09-05, `postcss`** ≤ 8.5.22 transitiv über Next.js 15: über
     `overrides` in `package.json` auf `^8.5.23` gehoben, ohne Next 16
     (Commit c373105; am 2026-09-01 zunächst stehen gelassen).
     Steht ein neuer `postcss`-Fund an, zuerst diesen Eintrag prüfen.
   - *`sharp` und `nanoid` am 2026-09-01 ohne Bruch gehoben
     (`npm audit fix`).*

Dazu zwei Punkte aus dem Sicherungsabschnitt:

5. **Die Restore-Probe** der lokalen Kopie (`sicherung-probe.ps1`).
6. **Die Zählprobe der externen Kopie** (`sicherung-extern-probe.ps1`) — sie
   braucht den privaten age-Schlüssel und läuft deshalb nur hier, nicht
   täglich auf dem Server. Ohne sie ist die Auslagerung eine Vermutung.
   Dabei gleich den **Ablauf des IAM-Zugangs** ansehen: ein stillschweigend
   abgelaufener Token sähe in der Aufgabenplanung wie ein Netzfehler aus.

Änderungen laufen wie immer über Branch und Pull Request, nie lokal auf dem
Server (Stufe G).

## Wenn ein Tageslauf ausbleibt

Überschreitet ein unerledigter Lauf die Nachholfrist
(`scheduler.max_catch_up_seconds`, ausgeliefert zwei Stunden, also 14:50 New
Yorker Zeit), geht eine Meldung raus — über Telegram, sofern Stufe H eingerichtet
ist ([ADR 0024](adr/0024-benachrichtigungskanal-telegram.md)). Ohne Stufe H
erscheint sie nur im Protokoll, ausdrücklich als *nicht versendet* gekennzeichnet,
und ein stiller Ausfall wird dann nur beim Blick ins Protokoll sichtbar.

Ein Ausfall des Kanals selbst — Telegram nicht erreichbar, Token abgelaufen —
hält den Tageslauf **nicht** an: Die Zustellung ist eine Systemgrenze wie jeder
externe Anbieter und wird isoliert. Die Meldung gilt dann als nicht gesendet und
wird beim nächsten Start in 15 Minuten erneut versucht.

Die Frist liegt bewusst **innerhalb** des Startfensters; wer eines von beiden
verschiebt, muss das andere mitziehen. Ein Test hält die Bedingung fest.

### Zwei Meldungen, zwei Handgriffe

Seit [ADR 0074](adr/0074-der-alarm-liegt-nicht-in-der-sperre.md) unterscheidet
die Meldung, ob der Lauf **nie angefangen** hat oder ob er **noch läuft**:

| Betreff | Was passiert ist | Was zu tun ist |
|---|---|---|
| `… ausgefallen` | Kein Versuch kam durch | Die TWS ansehen — läuft sie, ist sie angemeldet? |
| `… haengt` | Ein Lauf ist seit Stunden in Arbeit | Den Prozess ansehen |

Beim zweiten Fall hilft der Blick auf die TWS nicht, deshalb steht er dort
auch nicht mehr. Der Handgriff ist:

```powershell
Get-Process python -ErrorAction SilentlyContinue |
  Select-Object Id, StartTime, @{n='CPU_s';e={[int]$_.CPU}}, Path
```

Läuft einer seit Stunden, `Stop-Process -Id <Id>`. Die Advisory-Lock-Sperre
gibt PostgreSQL dann von selbst frei — sie hängt an der Verbindung, nicht an
der Transaktion. Die Zeile in `dispatcher_runs` bleibt auf `running` stehen;
das ist richtig so und hält den nächsten Handelstag nicht auf.

Der Wortlaut der Meldung richtet sich **nicht** nach dieser Zeile, sondern
danach, ob der meldende Start die Sperre bekommen hat. Nach dem
`Stop-Process` heißt es deshalb wieder „ausgefallen" und nicht weiter
„haengt" — sonst schickte die Meldung tagelang auf die Suche nach einem
Prozess, den es nicht mehr gibt.

Die Meldung kommt auch dann, wenn zu dem Lauf noch **gar keine Zeile**
existiert. Das ist der Fall, in dem der Prozess schon im Börsenkalender
hängenbleibt — der einzige unbefristete Aufruf vor dem ersten Datenbankeintrag,
und er geht an die TWS.

**Warum es diese zweite Meldung überhaupt gibt:** Vom 2026-09-23 bis zum
2026-09-28 hing der Lauf an vier Handelstagen im Dashboard-Export. Die
Kandidaten kamen jeden Abend per Telegram an; dass der Lauf nie fertig wurde,
sagte sechs Handelstage lang niemand. Die Überfälligkeitsmeldung lag hinter
der Sperre, die der hängende Lauf hielt.

## Nach einem Aktiensplit

IBKR rechnet nach einem Split die **gesamte** Vergangenheit eines Titels auf
das neue Niveau um. Der Bestand steht dann noch auf dem alten. Seit
[ADR 0075](adr/0075-splitnachweis-im-backfill.md) vergleicht der Backfill
deshalb vor jedem Speichern die Schlusskurse gleicher Zeitpunkte. Weicht ein
ganzer Handelstag ab, speichert er für diese Aktie nichts, und sie fällt aus
dem Lauf. Einzelne abweichende Kurse sind normal: IBKR korrigiert sie auch ohne
Split nachträglich, um winzige Beträge. Sie sperren nichts.

Zu sehen ist das an drei Stellen:

- eine Meldung mit dem Betreff `Kursreihe gesperrt: <Symbol>`, bei jedem
  Laufversuch erneut, bis die Reihe repariert ist,
- der Grund als Fehler der Aktie am Lauf im Dashboard,
- beim Kommando `backfill` der Abschnitt „Kursreihe gesperrt" am Ende.

Von selbst löst sich die Sperre nicht. **Alle anderen Aktien laufen normal
weiter**, es eilt also nicht.

### Die Reihe neu holen

**Nicht, während der Tageslauf läuft** (ab 12:50 New Yorker Zeit, in
Deutschland meist 18:50): Beide benutzen dieselbe Client-ID der TWS, und IBKR
lässt nur eine Verbindung damit zu. Der deutsche Vormittag ist richtig.

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli refetch-bars --provider ibkr --symbols "APH"
```

Das dauert je Aktie einige Minuten. Die alte Reihe bleibt stehen, bis die neue
vollständig da ist; erst dann wird sie in einem Schritt ersetzt. Bricht der
Abruf ab, ist nichts verändert, und der Befehl kann einfach wiederholt werden.

| Ausgabe | Bedeutung |
|---|---|
| `ersetzt: …` und `berichtigt: … gespeichert/geliefert 2.0000 bis 2.0000` | Repariert. Das Verhältnis ist der Splitfaktor: rund 2,0 bei 2:1 |
| `ersetzt: …` und `kein gemeinsamer Schlusskurs hat sich geaendert` | Die Reihe war in Ordnung und ist jetzt frisch geholt |
| `FEHLER IncompleteRefetchError …` | In der Antwort fehlen Handelstage, die gespeichert sind. **Nichts ersetzt** — später wiederholen |
| `Nicht in der Watchlist: …` | Tippfehler im Symbol. Nichts angefasst |

Rückgabewert `0`: alle genannten Aktien ersetzt. `1`: mindestens eine nicht.

Bereits abgeschlossene Analysen bleiben, wie sie sind. Ein Kandidat, der auf
einer beschädigten Reihe entstanden ist, wird nicht nachgerechnet.

### Den Bestand prüfen

Der tägliche Vergleich sieht nur die letzten Tage. Ob weiter hinten ein Bruch
steckt, beantwortet `verify-bars`. Es holt je Aktie ein Jahr, vergleicht jeden
gemeinsamen Schlusskurs und **ändert nichts**:

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli verify-bars --provider ibkr --symbols "APH"
```

Ohne `--symbols` läuft es über die ganze Watchliste. Bei rund 190 Aktien sind
das gut zwei Stunden, ebenfalls außerhalb des Tageslaufs.

| Ausgabe | Bedeutung | Was zu tun ist |
|---|---|---|
| `ok` | Kein Handelstag weicht ab | nichts |
| `ok … 28 abweichende Schlusskurse (hoechstens 0.0043%)` | Dasselbe; IBKR hat einzelne Kurse nachträglich geändert | nichts |
| `ABWEICHUNG … Handelstag(e) mit durchgehend anderem Schlusskurs` | Split. Das Verhältnis ist der Splitfaktor (2,0; 0,5; 1,25) | `refetch-bars` |
| `ABWEICHUNG` mit Verhältnis 1,0000 | Unerwartet: ein ganzer Tag weicht ab, ohne Split | ansehen, ADR 0075 Punkt 1 |
| `UNGEPRUEFT` oder `FEHLER` | Nicht oder zu wenig verglichen. Das ist **kein** „ok" | wiederholen |

Rückgabewert `0`: alle Aktien `ok`. `1`: mindestens eine Abweichung oder
ungeprüfte Aktie.

Am Ende steht die größte einzelne Abweichung über alle Aktien. Gemessen sind
bisher höchstens 0,015 %. Steht dort eine Zahl im Prozentbereich, gehört die
genannte Aktie angesehen.

## Ruhezeiten um die eigenen Handelszeitpunkte

> **Derzeit abgeschaltet** (seit 2026-12-27,
> [ADR 0079](adr/0079-tws-ohne-zweite-anwendung.md)). Die Trade Automation
> Toolbox läuft nicht mehr, in `config/default.yaml` steht deshalb
> `radius_minuten: 0`. Die Zeitpunkte sind stehen geblieben. Dieser Abschnitt
> beschreibt den Mechanismus für den Fall, dass wieder eine handelnde
> Anwendung an dieselbe TWS kommt: Radius zurück auf 5, Zeitpunkte gegen
> deren Handelsplan prüfen. Solange er aus ist, fehlen im Protokoll die
> Zeilen `Ruhezeiten: …` und `Ruhezeit bis …`, und `ruhesekunden` bleibt 0.

Auf dem Server handelte eine zweite Anwendung über dieselbe TWS-Instanz. Die
eigene Client-ID (17 hier, 99 dort) verhinderte, dass sich die beiden die
*Verbindung* streiten — die Marktdatenleitungen gehören aber dem **Konto**.
Dagegen hilft nur Schweigen ([ADR 0078](adr/0078-ruhezeiten-um-die-handelszeitpunkte.md)).

**Das hier pflegst du selbst**, in `config/default.yaml` unter
`market_data.ibkr.ruhezeiten` — Uhrzeiten in Börsenzeit, Wochentage als
`Mo Di Mi Do Fr Sa So`:

```yaml
    ruhezeiten:
      radius_minuten: 5
      zeitpunkte:
        - zeit: "13:15"
          wochentage: [Mo, Di, Mi, Do, Fr]
        - zeit: "14:15"
          wochentage: [Mo, Di, Mi, Do, Fr]
        - zeit: "14:45"
          wochentage: [Fr]
```

Ein Tippfehler bricht den Start mit einer Meldung ab, statt still zu einer
täglichen Sperre zu werden: `"13.15"` nennt das Format, ein unbekannter Tag
nennt die erlaubten, eine leere Tagesliste wird abgewiesen.

**Die eine Zahl, die man beim Pflegen kennen muss:** Zwischen 12:50 und 13:10
liegt die einzige durchgehende Arbeitszeit des Backfills. Ein Fenster dort
verlängert den Lauf deutlich stärker als eines danach.

| Fenster | Wirkung auf den Lauf |
|---|---|
| 13:10–13:20 | trifft den Backfill, er endet gegen 13:35 statt 13:25 |
| 14:10–14:20 | liegt hinter dem Lauf — **bis etwa 383 Symbole** |
| Fr 14:40–14:50 | liegt hinter dem Lauf |

Die zweite Zeile ist eine Aussage über heute. Ab rund 383 Symbolen erreicht
der Backfill auch das Fenster um 14:10 und kostet weitere zehn Minuten; ab
rund 546 erreicht er die Nachholfrist 14:50 von sich aus. Bei den heutigen
192 liegt etwa der doppelte Bestand dazwischen.

Der Radius ist auf **30 Minuten** begrenzt — nicht aus technischer Not,
sondern weil ein `50` statt `5` die drei Fenster zu einer Sperre von 11:35 bis
16:25 verschmelzen ließe: Der Lauf begänne mitten darin und screente nie.

`radius_minuten: 0` schaltet die Sperre ab, ohne die Zeitpunkte zu löschen —
der Weg zurück.

Im Protokoll stehen drei Spuren: beim Aufbau eine Zeile `Ruhezeiten: …` mit
der geltenden Sperre, je getroffenem Fenster eine Zeile `Ruhezeit bis …`, und
in der Backfill-Zeile das Feld **`ruhesekunden`** — getrennt von
`verschlafene_sekunden`. Die eine Zahl schützt uns vor IBKRs Rate, die andere
eine fremde Anwendung vor uns; zusammengezählt ließe sich hinterher nicht
sagen, welche der beiden einen Abend verlängert hat.

Ein abgebrochener Lauf wartet die Ruhezeit **nicht** zu Ende: Sonst hielte der
Dispatcher seine Sperre bis zum Fensterende, und der nächste Start in fünfzehn
Minuten endete mit „in Arbeit" — genau die Zeit, die das frühe Datengate
sparen soll.

## Hat er getan, was er soll?

Nach einigen Wochen ohne Hinsehen beantwortet das ein Aufruf — rein lesend,
ohne Protokolldatei, auch rückblickend:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
backend\.venv\Scripts\python.exe scripts\betriebsbericht.py
backend\.venv\Scripts\python.exe scripts\betriebsbericht.py --limit 30
```

Zwei Teile, weil es zwei Fragen sind.

**Lief er?** Je Handelstag Ausgang, Zahl der Versuche, Beginn und Ende in
Börsenzeit, Dauer und die Zahl isolierter Fehler. **Ein fehlender Tag ist das
lauteste Signal, das dieser Bericht kennt** — dann ist nicht einmal ein
Versuch bis zum Dispatcher gekommen, und das sieht man nur am Loch in der
Reihe.

**Kam heraus, was herauskommen soll?** Je Tag, wie viele Kandidaten einen
Optionsvorschlag bekamen. Die beiden Spalten daneben bedeuten
**Verschiedenes**, und sie zu verwechseln führt die Fehlersuche in die
falsche Richtung:

| Spalte | Bedeutung | Einzuordnen als |
|---|---|---|
| `kein Treffer` | `INSUFFICIENT_DATA` — die Kette kam an, es blieb kein Vorschlag übrig: kein Verfallstermin im Zielfenster, kein Strike im Band, keine beidseitige Notierung | Aussage über den Markt |
| `LEER` | Kein Status — die Optionsanalyse hat dieses Symbol nie zu Ende gebracht. Ein Ausfall der Quelle verlässt den Weg als Fehler, den der Lauf je Aktie isoliert | **Ausfall** |

Darunter stehen die häufigsten Gründe im Wortlaut. „In manchen Meldungen
fehlen die Optionsdaten" lässt beide Lagen offen; diese Tabelle trennt sie.

## Wo die Zeit eines Laufs bleibt

Ein Lauf dauerte am 2026-09-01 (`7c88d78c`, 192 Aktien, 36 Kandidaten) rund
**57 Minuten, davon 35 für den Backfill**. Wo die übrigen 22 Minuten
hingingen, war aus dem System heraus nicht zu beantworten — deshalb die
beiden folgenden Wege.

### Die grobe Zerlegung steht schon in der Datenbank

Rückwirkend für **jeden** Tag seit dem 2026-09-01, ohne dass irgendetwas
eingeschaltet sein müsste. Drei Zeitstempel teilen den Lauf in drei Teile:

| Abschnitt | Berechnung |
|---|---|
| Backfill + Datengate | `analysis_runs.started_at − dispatcher_runs.last_attempt_at` |
| Analyse (Phasen 1–3) | `analysis_runs.completed_at − analysis_runs.started_at` |
| Meldung + Export | `dispatcher_runs.finished_at − analysis_runs.completed_at` |

Meldung und Export liegen **hinter** `completed_at` — der Laufdatensatz gilt
vorher schon als abgeschlossen. Nur deshalb lassen sie sich hier überhaupt
abtrennen.

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
backend\.venv\Scripts\python.exe scripts\laufzeiten.py
```

Das Skript nimmt die Zugangsdaten aus derselben Quelle wie die Anwendung
(`ATA_DATABASE_URL`, ersatzweise die `.env`). Auf der Kommandozeile steht
damit kein Passwort, und es braucht **kein `psql` im Suchpfad** — das liegt
auf dem Server nicht dort.

Ausgegeben werden die letzten 30 Läufe (`--limit` ändert das) und darunter
der Median je Abschnitt. **Die Streuung über mehrere Wochen ist
aussagekräftiger als ein Einzelwert** — die TWS antwortet nicht jeden Tag
gleich schnell. Gescheiterte Versuche bleiben draußen; ein Lauf ohne
`completed_at` hat keine Analysedauer, und eine Null hineinzuschreiben
behauptete eine Messung, die es nicht gibt.

### Was der Lauf seit ADR 0069 anders macht

Backfill und Analyse laufen **verzahnt**: Der Backfill holt im Hintergrund
Symbol für Symbol, die Analyse rechnet jede Aktie, sobald deren Bars liegen.
Der Backfill wird dadurch **nicht** schneller — er darf es nicht, IBKR
begrenzt die Rate. Beschleunigt wird, was währenddessen stillstand: Von
seinen rund 35 Minuten sind rund 34 reines Warten.

Die Optionsanalyse läuft bewusst **hinter** dem Backfill (Phase 1b). Sie ist
der einzige Teil der Aktienschleife, der die TWS anfasst, und sie benutzt
dieselbe Verbindung; ein Wechsel zwischen beiden Threads würde sie verwerfen
und neu aufbauen.

`scheduler.verzahnter_backfill: false` stellt die alte Reihenfolge wieder her
— erst alles holen, dann alles rechnen. Der Weg zurück, ohne Deployment.

### Die feine Zerlegung braucht die Protokolldatei

`logging.file` ist ausgeliefert leer; dann bleibt es bei `stdout`, und das ist
unter der Aufgabenplanung flüchtig. Mit einem Pfad entsteht **zusätzlich**
eine rotierende Datei. Auf der Konsole bleibt es beim lesbaren Format — die
Datei trägt immer JSON, denn sie wird ausgewertet und nicht gelesen.

**In die Argumente, nicht in die Konfigurationsdatei** — aus demselben
Grund wie bei den Anbieterschaltern: Ein Eintrag in `config/default.yaml`
wäre auf dem Server ein dauerhafter lokaler Diff, den jedes `git pull`
vorfindet ([ADR 0031](adr/0031-merge-schutz-aktiv.md)).

```powershell
.venv\Scripts\python.exe -m ai_trading_analyst.cli dispatch --provider ibkr `
    --log-file var/logs/tageslauf.log
```

Für den Dauerbetrieb gehört `--log-file var/logs/tageslauf.log` in die
Argumentliste des Aufgabenplanungs-Eintrags. `logging.file` in der
Konfiguration gibt es weiterhin — als Voreinstellung für eine eigene
Konfigurationsdatei; das Argument übersteuert sie.

Der Pfad ist **relativ zur Projektwurzel**, nicht zum Arbeitsverzeichnis.
Eine Aufgabenplanung ohne „Starten in" legt die Datei damit trotzdem dort
ab, wo man sie sucht. Fehlende Verzeichnisse entstehen; ist der Pfad nicht
beschreibbar, endet der Lauf sofort mit Rückgabewert 2 und einer Meldung,
statt es alle 15 Minuten erneut zu versuchen.

`level` und `format` kommen für den Tageslauf bewusst **nicht** aus der
Konfiguration: Auf der Konsole bleibt es bei `INFO` und der lesbaren Form.
Ein versehentliches `DEBUG` ließe die Rotationsdatei innerhalb weniger Läufe
durchrollen — samt der Historie, für die sie gebaut ist.

Jede gemessene Zeile trägt `event`, `duration_ms` und `ausgang`. Gemessen
werden: die drei Phasen des Laufs (`phase_1_screening`, `phase_2_agenten`,
`phase_3_persistenz`), `meldung` und `dashboard_export` getrennt, je Aktie die
`kerzenserie` (Bestand lesen, aggregieren, Indikatoren), je Kandidat
`backtest`, `fundamentaldaten`, `analystenvoten`, `earnings_termin` und
`optionsanalyse`, sowie `backfill` und `backfill_symbol`.

**Die aufschlussreichste Zahl steht an `backfill`:** `verschlafene_sekunden`
neben `duration_ms`. Sie trennt das Warten an der eigenen Drossel vom Warten
an der Leitung — und damit „lässt sich beschleunigen" von „lässt sich nicht
beschleunigen". Bei elf Sekunden Abstand und rund 190 Symbolen ist fast der
gesamte Backfill Warten, und daran ändert kein Umbau etwas
(`market_data.ibkr.minimum_request_interval_seconds`).

Die Summe je Ereignis über einen Lauf:

```powershell
cd C:\Users\Administrator\Documents\TradingViewAnalyzer
Get-Content var\logs\tageslauf.log |
  ForEach-Object { $_ | ConvertFrom-Json } |
  Where-Object { $_.duration_ms } |
  Group-Object event |
  ForEach-Object {
      [pscustomobject]@{
          Ereignis = $_.Name
          Anzahl   = $_.Count
          Sekunden = [math]::Round((($_.Group | Measure-Object duration_ms -Sum).Sum) / 1000, 1)
      }
  } | Sort-Object Sekunden -Descending | Format-Table
```

Die Datei enthält **keine Geheimnisse**: Geschwärzt wird am Formatter, nicht
am Ausgang ([ADR 0044](adr/0044-geheimnisse-an-der-log-senke-schwaerzen.md)),
und zwar für fremde Zeilen genauso wie für eigene. Zwei Tests halten das fest.

## Was der Dispatcher bewusst nicht tut

Er erzeugt **keinen** Analyse-Lauf auf dem Stand des Vortages. Ein solcher Lauf
sähe aus wie die heutige Analyse und wäre es nicht. Das gilt auch beim
Teilausfall: Erledigt ist ein Lauf erst ab `scheduler.minimum_completion_ratio`
gerechneter Aktien (ausgeliefert 0,9); darunter zählt er wie ein TWS-Ausfall und
wird wiederholt.

## Aktualisierung

```powershell
git pull
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.lock.txt
.venv\Scripts\python.exe -m pip install --no-deps -e .
.venv\Scripts\python.exe -m alembic upgrade head

cd ..\frontend
npm ci
cd ..\backend
```

**`npm ci` gehört seit dem Upload aus dem Exportschritt immer dazu**, nicht
nur bei Änderungen am Frontend: Dort liegt `wrangler`, und ohne einen frisch
aufgelösten `node_modules`-Baum sendet der Tageslauf nichts. Er schreibt den
Baum weiter und meldet „Dashboard nicht gesendet" — mit genau diesem
Handgriff im Protokoll.

Der Oberflächen-Build bleibt davon getrennt und läuft **nur**, wenn sich
unter `frontend\` etwas geändert hat. Zwei verschiedene Builds gehören
dazu, in zwei Verzeichnissen: `npm run build` für den LAN-Dienst aus Stufe J
(`frontend\out`), und der Zero-Knowledge-Build für den Weg nach draußen
(`frontend\out-verschluesselt`), den `publish --full` selbst ausführt
(ADR 0065). Wer die Oberfläche ändert, ruft danach `publish --full` — sonst
geht beim nächsten Lauf eine alte Oberfläche mit neuen Daten hinaus.

Findet `git pull` einen lokalen Diff in `config/default.yaml`, wurde auf dem
Server konfiguriert statt in der Aufgabenplanung — siehe Stufe G.

Ein neuer Export wird ohne Neustart ausgeliefert — der Dienst liest die
Dateien bei jeder Anfrage. Neu starten muss man ihn in zwei Fällen: wenn sich
das **Backend** geändert hat, denn der laufende Dienst antwortet sonst weiter mit
dem alten Stand, und wenn `frontend\out` beim Start des Dienstes noch **gar
nicht** existierte. Dann ist das Dashboard nicht eingehängt, und die API
antwortet allein.
