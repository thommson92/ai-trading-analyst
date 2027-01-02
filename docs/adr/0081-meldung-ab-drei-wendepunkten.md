# ADR 0081: Gemeldet wird ab drei Wende-Punkten, gespeichert wird jeder Kandidat

- Status: Angenommen
- Datum: 2027-01-01

## Kontext

Die Kandidatenregel liefert an einem Handelstag im Mittel 12,6 neue Kandidaten
(erster Trigger je Episode). Der Projektinhaber will höchstens etwa drei Aktien am Tag ansehen und daraus ein bis
zwei Put-Verkäufe je Woche machen.

Die Messung nach [ADR 0080](0080-messplan-wendepunkte.md) hat die Wende-Punkte an
viereinhalb Jahren geprüft, die nicht zum Entwickeln der Punkte benutzt wurden:
Kandidaten mit drei bis fünf Punkten hielten in 76,1 % der Fälle über dem Strike,
die übrigen in 72,6 %. Die Schwelle hat bestanden, eine Rangfolge nach Punkten
nicht — fünf Punkte sind nicht besser als drei. Ab drei Punkten bleiben im Mittel
3,3 Kandidaten je Tag (Median 2).

Der Projektinhaber hat am 2027-01-01 entschieden: **Kandidaten erst ab drei
Punkten melden, alle mit weniger Punkten trotzdem speichern** und im Dashboard
ansehbar halten.

## Entscheidung

1. **Die Kandidatenregel bleibt unverändert.** Ob eine Aktie Kandidat ist,
   entscheiden weiter allein die Kaufsignale und Zusatzkriterien
   ([ADR 0056](0056-kaufsignale-und-zusatzkriterien.md)). Die Punkte entscheiden
   nur, ob ein Kandidat in der Meldung steht. Signalregel-Version, Backtest und
   Golden Master ändern sich nicht.
2. **Jeder Kandidat durchläuft weiter die volle Analyse** und bekommt seinen
   Bericht, auch mit null Punkten.
3. **Gemeldet wird ab `notifications.min_turning_points`, Default 3.** Die `0`
   meldet alle Kandidaten wie bisher.
4. **Eine unbekannte Punktzahl wird gemeldet und als unbekannt bezeichnet.**
   Unbekannt ist nicht dasselbe wie null Punkte, und ein Kandidat soll nicht still
   verschwinden, weil Daten fehlen. Im Betrieb ist der Fall derzeit nicht zu
   erwarten: Die Punkte brauchen 60 Kerzen, Kandidaten gibt es erst nach 250
   Kerzen Vorlauf. Die Festlegung greift, falls sich eine der beiden Zahlen ändert.
5. **Die Meldung nennt die Zahl der nicht gemeldeten Kandidaten** in einer Zeile
   vor den Blöcken, ohne ihre Symbole. Je Block kommt die Punktzahl dazu. Die
   Sortierung nach Swing-Score bleibt: Eine Sortierung nach Punkten spiegelte eine
   Rangfolge vor, die nicht belegt ist.
6. **Ohne einen gemeldeten Kandidaten gilt der Lauf als kandidatenlos** im Sinne
   von `notifications.send_when_no_candidates`.
7. **Die Wiederholsperre gilt nur nach einer Meldung uneingeschränkt** — siehe
   unten.
8. **Gespeichert werden Punktzahl, die fünf Merkmale, die Version der Punkte und
   die Schwelle des Laufs**, an der Ergebniszeile und im Bericht. Die gespeicherte
   Punktzahl gilt, auch wenn sich die Schwellen der Merkmale später ändern. Ob ein
   Kandidat gemeldet wurde, folgt aus gespeicherter Punktzahl und gespeicherter
   Schwelle — eine Regel für Meldung, Sperre und Dashboard. Zeilen ohne Punkte
   (vor diesem ADR) gelten als gemeldet, denn das waren sie. „Gemeldet“ heißt
   dabei: Die Schwelle war erreicht. Ob die Nachricht ankam, wird nicht
   gespeichert. Scheitert der Versand, sperrt die Aktie trotzdem, wie schon nach
   ADR 0054; sie steht dann nur im Dashboard.
9. **Das Dashboard zeigt alle Kandidaten**, die unter der Schwelle in einem
   eigenen Abschnitt, und im Bericht die fünf Merkmale.

### Wiederholsperre

[ADR 0054](0054-wiederholsperre-im-tageslauf.md) nimmt ein Symbol nach jeder
vollen Analyse sieben Tage komplett aus dem Lauf. Bliebe das so, sperrte ein
gespeicherter, aber nicht gemeldeter Kandidat sich selbst: Mit einem Punkt am
Montag und drei Punkten am Mittwoch käme er nie in die Meldung. Gerade der Weg vom
Rückgang zur Drehung, den die Punkte messen, läuft über mehrere Tage.

Deshalb wird unterschieden, womit die jüngste volle Analyse im Fenster endete:

- **Gemeldet:** Das Symbol bleibt wie bisher vollständig gesperrt.
- **Nicht gemeldet:** Der Tageslauf prüft Signale und Punkte erneut. Nur wenn die
  Aktie jetzt Kandidat ist **und** die Schwelle erreicht, folgt die volle Analyse
  mit Meldung. Sonst gilt sie weiter als gesperrt: keine Ergebniszeile, keine
  Abfrage bei SEC, Finnhub, IBKR-Optionen oder Sprachmodell, keine Verlängerung der
  Sperre.

Nachgestellt an den Einzeltrades der Messung (1.107 Handelstage, Aufschlag 1,15)
sieht der Betrieb so aus:

| | gemeldet je Tag | volle Analysen je Tag | über dem Strike |
|---|---:|---:|---:|
| volle Sperre auch unter der Schwelle | 3,2 | 11,9 | 76,2 % |
| mit erneuter Prüfung | 3,5 | 12,2 | 76,3 % |

Die erneute Prüfung brachte 299 zusätzliche Meldungen, von denen 77,9 % hielten.
Diese Rechnung entstand **nach** der Messung und war nicht vorab festgelegt. Sie
begründet den Ablauf, sie ist kein weiterer Beleg für die Punkte.

Das Kostenargument aus ADR 0054 bleibt damit gewahrt. Die erneute Prüfung betrifft
rund 33 Aktien am Tag, rechnet nur auf gespeicherten Kerzen, und die Kerzenserie
geht wie die anderen in den Vorrat für den Export ([ADR 0072](0072-export-uebernimmt-die-kerzenserien-des-laufs.md))
— dort würde sie sonst ohnehin gerechnet.

Scheitert die erneute Prüfung an einem Fehler, steht die Aktie als Fehler im Lauf
und nicht als gesperrt. `number_of_stocks` zählt weiterhin, was der Lauf bewertet
hat, und wird nach dem Screening um die weiter gesperrten Symbole berichtigt.

## Konsequenzen

- Die Meldung wird kürzer, aber nicht gedeckelt. Im nachgestellten Betrieb hatten
  29 % der Tage mehr als drei gemeldete Kandidaten, im Höchstfall 59, und 25 % der
  Tage keinen.
- **Drei Punkte sind kein Sicherheitsversprechen.** Auch dann endete etwa jeder
  vierte simulierte Verkauf unter dem Strike, und der Vorsprung war 2024 und 2025
  fast null (ADR 0080).
- Ein Kandidat kann gemeldet werden, obwohl seine Episode
  ([ADR 0057](0057-torbedingungen-und-episoden.md)) schon Tage zuvor begann. Der
  Backtest zählt als Einstieg weiter den ersten Trigger der Episode, seine
  Kennzahlen gehören dann nicht zu dem gemeldeten Tag.
- **Ein unbereinigter Aktiensplit erreicht die Schwelle besonders leicht.** Er
  sieht aus wie ein starker Rückgang: In einer Probe mit einem eingebauten
  2:1-Split kamen 12 von 13 Kandidaten danach auf mindestens drei Punkte, ohne ihn
  13 von 37. Die Messung hat die bekannte beschädigte Reihe ausgeschlossen, der
  Tageslauf kann das ohne Spliterkennung (AUDIT-003-001) nicht. Sie sollte deshalb
  zuerst oder zusammen mit dieser Änderung in Betrieb gehen.
- Gibt es zwei Läufe am selben Tag und ergibt der zweite nach einer Kurskorrektur
  weniger Punkte, zählt für die Sperre der zweite. Die Aktie kann dann in derselben
  Woche ein zweites Mal gemeldet werden. Das ist selten und wird hingenommen.
- Nach der Umstellung sperren die Zeilen der letzten sieben Tage noch voll. Sie
  wurden gemeldet.
- Die Punkte verändern weder Score noch Empfehlungsstufe.
- Der erste Export nach der Umstellung schreibt alle Laufansichten neu, weil sich
  die Kurzfassung der Berichte ändert
  ([ADR 0068](0068-export-rechnet-abgeschlossene-laeufe-nicht-neu.md)).

## Verworfen

- **Kandidaten unter der Schwelle gar nicht sperren.** Dieselben Titel würden
  tagelang täglich voll analysiert — genau die Kosten, die ADR 0054 abgestellt hat.
- **Für Kandidaten unter der Schwelle auf Teile der Analyse verzichten.** Der
  Projektinhaber will sie im Dashboard selbst prüfen können, dafür braucht er den
  ganzen Bericht.
- **Die Schwelle in die Kandidatenregel aufnehmen.** Dann fehlten die übrigen im
  Dashboard, und eine spätere Messung könnte die Schwelle nicht mehr gegen den
  Betrieb prüfen.
