# ADR 0075: Splitnachweis im Backfill — Abgleich in der Überlappung, keine Sprungschwelle

- Status: Vorgeschlagen (angenommen mit der Abnahme auf dem Server)
- Datum: 2026-12-28
- Beantwortet: AUDIT-003-001 und E-A3-1
  ([Audit 3](../audits/2026-09-20-repository-audit-3.md))
- Ergänzt: [ADR 0028](0028-historientiefe-gemessen.md), das den Fall
  ausdrücklich an ein eigenes ADR verwiesen hat

## Kontext

IBKR liefert `TRADES` **zum Abrufzeitpunkt** split-bereinigt. Der Backfill holt
nur, was fehlt, und lässt vorhandene Bars unverändert
(`ON CONFLICT DO NOTHING`). Führt ein Titel einen Split durch, bleibt die
Historie auf dem alten Preisniveau stehen, und alles Neue kommt auf dem neuen
an. Ohne Prüfung sieht das aus wie ein Kurssturz.

**Der Fall ist eingetreten.** Amphenol (APH) hat zum 2026-09-02 einen
2:1-Split ausgeschüttet, bereinigt gehandelt wird seit dem 2026-09-03. In der
gespeicherten Reihe fällt der Kurs am 2026-09-02 **innerhalb** der Kerze von
12:45 ET von 158,37 auf 80,06. Das ist die Handschrift des Mechanismus: Der
Lauf vom 2. September hat den Tag bis 13:00 ET auf altem Niveau abgelegt, der
Lauf vom 3. September den Rest desselben Tages auf neuem.

Der RSI fiel auf 11, der EMA 20 lag tagelang weit daneben, und zwei spätere
APH-Kandidaten (2026-10-01, 2026-10-28) stehen auf dieser Reihe.

Das Audit hatte eine Sprungprüfung mit Schwelle empfohlen. Der
Projektinhaber hat am **2026-09-21** anders entschieden: exakter Abgleich in
der Überlappung.

## Entscheidung

### 1. Verglichen wird, was schon da ist — nicht, wie weit der Kurs springt

Jede Antwort auf einen gewöhnlichen Abruf überlappt sich mit dem Bestand. Der
Backfill vergleicht die **Schlusskurse bei identischem Zeitstempel**, bevor er
etwas ablegt. Weicht auch nur einer ab, liefert IBKR die Vergangenheit heute
anders als beim ersten Abruf.

Die Überlappung steigt dafür von einem auf **fünf Tage**
(`UEBERLAPPUNG_TAGE`). Der Nachweis braucht Bars von **vor** dem Split in der
Antwort. Bereinigt IBKR einen Tag verspätet, liegt der Stichtag bereits auf
neuem Niveau im Bestand. Mit einem Tag Überlappung enthielte die nächste
Antwort dann nichts Älteres mehr, und der Bruch bliebe für immer unbemerkt.
Die fünf Tage kosten keine zusätzliche Anfrage.

Der Vergleich ist **exakt**, ohne Toleranz. Beide Zahlen kommen aus derselben
Quelle und gehen als `double precision` unverändert durch die Datenbank.

Es gibt **keine** Prüfung auf Kurssprünge. Sie wäre auf beiden Seiten falsch:
Ein Kurssturz nach Quartalszahlen löste sie aus, ein 5:4-Split nicht.

### 2. Bei Abweichung wird nichts gespeichert, und die Aktie fällt aus dem Lauf

- Der Backfill legt für diese Aktie **keinen einzigen** Bar ab. Die Reihe
  bleibt in sich stimmig und endet am letzten guten Tag.
- Der Grund steht als Verarbeitungsfehler am Lauf (und damit im Dashboard),
  nicht das irreführende „Daten des laufenden Handelstages fehlen".
- Eine eigene Meldung über den Benachrichtigungskanal nennt die Symbole und
  den Handgriff. Keine Kurse
  ([ADR 0040](0040-inhalt-der-ergebnismeldung.md)). Sie wiederholt sich bei
  jedem Laufversuch, bis die Reihe repariert ist — an einem Abend, an dem der
  Lauf aus anderem Grund mehrfach neu startet, also mehrfach.

Der Zustand löst sich nicht von selbst: Der jüngste gespeicherte Bar bleibt
der alte, also enthält auch die Antwort von morgen dieselbe Abweichung. Das ist
gewollt. Die Sperre braucht deshalb keine eigene Spalte.

### 3. Ohne gemeinsamen Bar gibt es keinen Nachweis

Liegt ein Bestand vor und enthält die Antwort **keinen** seiner Zeitstempel,
wird ebenfalls nichts gespeichert, mit eigenem Grund. Bisher wurde in diesem
Fall abgelegt und die Lücke nur im Bericht des Kommandos `backfill` erwähnt —
im Tageslauf also gar nicht. Der Fall ist selten (IBKR hat eine lange Antwort
gekürzt). Der Handgriff ist derselbe wie nach einem Split: `refetch-bars`.

### 4. Die Heilung ist ein Handgriff: `refetch-bars`

`refetch-bars --symbols APH` holt die Reihe vollständig neu und ersetzt sie.

- **Erst holen, dann ersetzen.** Alle Fenster werden im Speicher gesammelt;
  Löschen und Einfügen geschehen in **einer** Transaktion. Bricht der Abruf
  ab, steht die alte Reihe unverändert da.
- **Jeder Handelstag des Bestands muss in der neuen Reihe wieder vorkommen**,
  sonst wird nichts ersetzt. Anfang und Ende allein zu prüfen genügte nicht:
  Ein gekürztes Fenster in der Mitte ließe beide unberührt. Geholt werden
  mindestens `backtesting.history_years`, soweit IBKR sie hergibt.
- **Nur ausdrücklich genannte Symbole aus der Watchliste.** Das Papier muss
  dasselbe sein, das der Tageslauf holt; ein Tippfehler darf keine fremde
  Reihe anlegen.

### 5. Beschädigte Altreihen findet `verify-bars`

Sobald neue Bars auf dem neuen Niveau liegen, stimmt die Überlappung wieder —
die Reihe von APH besteht die Prüfung aus Punkt 1. Der Bruch liegt weiter
hinten.

`verify-bars` stellt deshalb dieselbe Frage über einen längeren Zeitraum: Es
holt je Aktie den Standardzeitraum neu (`history_duration`, ausgeliefert ein
Kalenderjahr) und vergleicht **jeden** gemeinsamen Bar. Es schreibt nichts.
Reicht die Antwort deutlich weniger weit zurück als gefragt, obwohl der
Bestand älter ist, heißt das Ergebnis „ungeprüft" und nicht „ok".

**Warum dieser Zeitraum genügt.** Zwei Niveaus in einer Reihe setzen voraus,
dass ein Split **nach** dem ersten Abruf der Reihe lag. Die Bars unmittelbar
davor stehen dann auf dem alten Niveau. Den Bestand gibt es seit August 2026;
bis August 2027 liegt damit jeder mögliche Bruch im Fenster. Die Altlasten
müssen also vorher geprüft sein — neue entstehen seit Punkt 1 nicht mehr.

### 6. Abgeschlossene Analysen bleiben, wie sie sind

Die beiden APH-Kandidaten werden nicht nachgerechnet und nicht gelöscht
(CLAUDE.md, Unveränderlichkeit). Wer sie auswertet, muss wissen, dass sie auf
der beschädigten Reihe stehen.

### 7. Ein Bar gilt erst fünf Minuten nach seinem Ende als fertig

Punkt 1 macht aus einem ungenauen Bar eine Sperre. Bisher konnte einer in den
Bestand geraten: Der Adapter prüfte **nach** der Antwort, ob ein Bar zu Ende
ist. Endete er, während die Antwort unterwegs war, wurde sein Zwischenstand als
fertig gespeichert — und am nächsten Tag wiche er ab.

Gemessen wird deshalb gegen die Uhrzeit **vor** der Anfrage, und zusätzlich
gilt `scheduler.safety_buffer_seconds` (300 s) auch für den einzelnen Bar. Was
IBKR in den ersten Minuten noch nachträgt, steht damit nicht schon im Bestand.
Verloren geht nichts: Den Bar holt der nächste Lauf. Für die Kerze bis 12:45 ET
ändert sich nichts, denn auf denselben Puffer wartet bereits der Dispatcher.

## Verworfen

- **Sprungschwelle** (Empfehlung des Audits): eine geratene Zahl, die echte
  Kursstürze trifft und kleine Splits verfehlt.
- **Selbstheilung im Tageslauf.** Fünf Jahre Historie auf den Befund einer
  Automatik hin zu ersetzen ist ein Eingriff, den ein Mensch auslösen soll.
  Splits sind selten genug.
- **Umrechnen mit dem Splitfaktor** statt neu zu holen: erfände Werte, die
  kein Anbieter geliefert hat.
- **`ON CONFLICT DO UPDATE`:** Das heilte die Überlappung und verschöbe den
  Bruch um einen Tag nach hinten, unsichtbar.

## Konsequenzen

**Offen bis zur Abnahme: Wie oft ändert IBKR einen einzelnen Schlusskurs
nachträglich?** Auch nach Punkt 7 kann das vorkommen, und auch dann sperrt
Punkt 1 — ohne Split. Wie oft, ist **nicht gemessen**. `verify-bars` misst eine
Obergrenze: Der Bestand enthält die Bars aller Tagesläufe seit August, darunter
die Zwischenstände, die Punkt 7 künftig verhindert. Deshalb läuft es auf dem
Server über die ganze Watchliste, **bevor** der erste Tageslauf mit dieser
Prüfung startet. Das Ergebnis nennt Anzahl, Zeitraum und Verhältnis der
Abweichungen; ein Split trifft alle gemeinsamen Bars vor dem Stichtag, eine
Nachkorrektur einzelne.

- Einzelne Abweichungen, die älter als zwei Wochen sind, sperren nichts. Der
  Backfill vergleicht nur die letzten Tage.
- Einzelne Abweichungen aus den letzten zwei Wochen sperren die Aktie beim
  nächsten Lauf. Sie werden vorher mit `refetch-bars` geholt.
- Kommen nach der Umstellung weiter einzelne Abweichungen hinzu, ist Punkt 1
  neu zu entscheiden.

**Weitere Grenzen**

- Bereinigt IBKR **verspätet**, liegen die Tage dazwischen auf neuem Niveau im
  Bestand, und an ihnen wird auf zwei Niveaus gerechnet. Aufgedeckt wird es
  beim ersten Lauf nach der Bereinigung, solange die Verspätung kürzer ist als
  die Überlappung. Bei APH war die Bereinigung rechtzeitig da.
- `deepen-history` hat keine eigene Prüfung. Füllt es nach einem Split
  rückwärts auf, stehen die jüngsten Bars noch auf dem alten Niveau, und der
  nächste Backfill findet es.
- Eine gesperrte Aktie zählt gegen `scheduler.minimum_completion_ratio` (0,9),
  gerechnet auf die Aktien, die nach der Wiederholsperre übrig sind. Bei 150
  übrigen Titeln sind das mehr als 15 gleichzeitige Sperren. Ist die Schwelle
  überschritten, gilt **jeder** Lauf bis zur Reparatur als gescheitert und wird
  im Zeitfenster wiederholt, samt Modellaufrufen.
- Steht eine gesperrte Aktie zugleich in der Wiederholsperre, erscheint sie
  nicht am Lauf. Dann trägt allein die eigene Meldung den Hinweis.
- `refetch-bars` und `verify-bars` brauchen die TWS und benutzen dieselbe
  Client-ID wie der Tageslauf. Sie gehören nicht in sein Zeitfenster.
