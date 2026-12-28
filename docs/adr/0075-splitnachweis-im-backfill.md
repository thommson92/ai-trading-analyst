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

Wegen `UEBERLAPPUNG_TAGE = 1` enthält jede Antwort auf einen gewöhnlichen
Abruf Bars, die bereits gespeichert sind. Der Backfill vergleicht deren
**Schlusskurse bei identischem Zeitstempel**, bevor er etwas ablegt. Weicht
auch nur einer ab, liefert IBKR die Vergangenheit heute anders als beim
ersten Abruf.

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
  ([ADR 0040](0040-inhalt-der-ergebnismeldung.md)). Sie wiederholt sich je
  Lauf, bis die Reihe repariert ist.

Der Zustand löst sich nicht von selbst: Der jüngste gespeicherte Bar bleibt
der alte, also enthält auch die Antwort von morgen dieselbe Abweichung. Das ist
gewollt. Die Sperre braucht deshalb keine eigene Spalte.

### 3. Ohne gemeinsamen Bar gibt es keinen Nachweis

Liegt ein Bestand vor und enthält die Antwort **keinen** seiner Zeitstempel,
wird ebenfalls nichts gespeichert, mit eigenem Grund. Bisher wurde in diesem
Fall abgelegt und die Lücke nur im Bericht des Kommandos `backfill` erwähnt —
im Tageslauf also gar nicht. Der Fall ist selten (IBKR hat eine lange Antwort
gekürzt); `backfill --from` holt den Zeitraum mit Überlappung nach.

### 4. Die Heilung ist ein Handgriff: `refetch-bars`

`refetch-bars --symbols APH` holt die Reihe vollständig neu und ersetzt sie.

- **Erst holen, dann ersetzen.** Alle Fenster werden im Speicher gesammelt;
  Löschen und Einfügen geschehen in **einer** Transaktion. Bricht der Abruf
  ab, steht die alte Reihe unverändert da.
- **Die neue Reihe muss den Zeitraum der alten abdecken** und reicht
  mindestens `backtesting.history_years` zurück, soweit IBKR das hergibt. Kommt
  weniger, wird nichts ersetzt.
- **Nur ausdrücklich genannte Symbole aus der Watchliste.** Das Papier muss
  dasselbe sein, das der Tageslauf holt; ein Tippfehler darf keine fremde
  Reihe anlegen.

### 5. Beschädigte Altreihen findet `verify-bars`

Sobald neue Bars auf dem neuen Niveau liegen, stimmt die Überlappung wieder —
die Reihe von APH besteht die Prüfung aus Punkt 1. Der Bruch liegt weiter
hinten.

`verify-bars` stellt deshalb dieselbe Frage über einen längeren Zeitraum: Es
holt je Aktie den Standardzeitraum neu (`history_duration`, rund 1,45 Jahre)
und vergleicht **jeden** gemeinsamen Bar. Es schreibt nichts.

**Warum dieser Zeitraum genügt.** Zwei Niveaus in einer Reihe setzen voraus,
dass ein Split **nach** dem ersten Abruf der Reihe lag. Die Bars unmittelbar
davor stehen dann auf dem alten Niveau. Der Bestand gibt es seit August 2026;
bis Anfang 2028 liegt jeder mögliche Bruch im Fenster. Danach auch: Seit
Punkt 1 entstehen keine neuen mehr.

### 6. Abgeschlossene Analysen bleiben, wie sie sind

Die beiden APH-Kandidaten werden nicht nachgerechnet und nicht gelöscht
(CLAUDE.md, Unveränderlichkeit). Wer sie auswertet, muss wissen, dass sie auf
der beschädigten Reihe stehen.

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
nachträglich?** Der Tageslauf holt den Bar von 12:45 bis 13:00 ET für die
ersten Aktien wenige Sekunden nach seinem Ende. Trägt IBKR danach einen Umsatz
nach, weicht genau dieser eine Bar ab — kein Split, aber nach Punkt 1 trotzdem
eine Sperre. Ob das vorkommt, ist **nicht gemessen**. `verify-bars` misst es:
Der Bestand enthält die Bars aller Tagesläufe seit September. Deshalb läuft es
auf dem Server über die ganze Watchliste, **bevor** der erste Tageslauf mit
dieser Prüfung startet. Häufen sich einzelne Abweichungen, ist Punkt 1 neu zu
entscheiden. Der Grund am Ergebnis nennt dafür Anzahl, Zeitraum und Verhältnis
der Abweichungen — ein Split trifft alle gemeinsamen Bars, eine Nachkorrektur
einzelne.

**Weitere Grenzen**

- Bereinigt IBKR erst einen Tag **nach** dem ersten Handelstag auf neuem
  Niveau, rutscht dieser eine Tag durch. Am Tag darauf greift die Prüfung.
  Bei APH war die Bereinigung rechtzeitig da.
- `deepen-history` hat keine eigene Prüfung. Füllt es nach einem Split
  rückwärts auf, stehen die jüngsten Bars noch auf dem alten Niveau, und der
  nächste Backfill findet es.
- Eine gesperrte Aktie zählt gegen `scheduler.minimum_completion_ratio`
  (0,9). Bei rund 190 Titeln sind das 19 gleichzeitige Sperren.
- `refetch-bars` und `verify-bars` brauchen die TWS und benutzen dieselbe
  Client-ID wie der Tageslauf. Sie gehören nicht in sein Zeitfenster.
