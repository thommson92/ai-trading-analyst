# Konzept: Marktphase, Schwankung und Trends in der Kandidatenauswahl

- Stand: 2026-12-28, zur Diskussion. Nichts davon ist umgesetzt.
- Ziel: sichere Put-Verkäufe, ein bis zwei je Woche, höchstens drei Aktien am
  Tag ansehen.
- Gemessen wird nach [ADR 0080](../adr/0080-messplan-wendepunkte.md).

## Der Vorschlag in Kürze

1. **Die Marktphase entscheidet, wie viel verkauft wird, nicht welche Aktie.**
   Sie ist an einem Tag für alle Kandidaten gleich und kann sie deshalb nicht
   sortieren.
2. **Schwankung und Trend der einzelnen Aktie** unterscheiden sich von Kandidat
   zu Kandidat. Nur sie können in die Signalstärke eingehen.
3. **Die Rezession bleibt draußen.** Sie wird zu spät festgestellt, und mit
   unseren Kursen lässt sie sich nicht prüfen.
4. Erst messen, dann anzeigen, dann erst eine Regel daraus machen.

## Was die letzten acht Monate zeigen

Simulierte Put-Verkäufe auf alle Aktien der Watchlist an jedem Handelstag,
Einstieg Ende März bis Oktober 2026, geteilt am 17.08. Angegeben ist der Anteil, der
am Verfall über dem Strike lag, dahinter der mittlere Ertrag auf das gebundene
Kapital.

| Lage am Einstiegstag | bis 16.08. | ab 17.08. |
|---|---:|---:|
| Mindestens 60 % der Aktien über ihrem 20-Tage-Schnitt | 75 % / +1,1 % | 59 % / −2,1 % |
| 30 bis 60 % darüber | 83 % / +1,3 % | 72 % / −0,4 % |
| Unter 30 % darüber | kam nicht vor | 82 % / +0,9 % |
| Schwankung der Aktie in ihren oberen 10 % | 82 % / +1,8 % | 76 % / +1,6 % |
| Schwankung im Mittelfeld | 82 % / +1,5 % | 71 % / −0,4 % |
| Schwankung in ihren unteren 10 % | 81 % / +0,9 % | 66 % / −1,8 % |
| Aktie über 20-, 50- **und** 100-Tage-Schnitt | 78 % / +1,4 % | 68 % / −1,0 % |
| Aktie unter allen dreien | 79 % / +1,8 % | 72 % / −0,4 % |

Das sind Vermutungen aus einer einzigen Marktphase. Die Trades enden an nur
sieben verschiedenen Freitagen, und ein längerer Abschwung kam nicht vor. Die
Schwankung ist hier gegen höchstens 120 Handelstage eingeordnet; im Messlauf
sind es 252.

## Die Bausteine

### 1. Trend des S&P 500

Schlusskurs über oder unter dem Durchschnitt von 20, 50 und 200 Handelstagen.
Quelle wäre `SPY` über IBKR, also kein neuer Anbieter.

In den acht Monaten liefen Put-Verkäufe **besser**, wenn der Markt unter seinem
20-Tage-Schnitt lag (gemessen am Durchschnitt unserer Aktien, nicht am S&P
500). Ein Filter „nur im Aufwärtstrend“ hätte also geschadet. In einem echten
Bärenmarkt kann das kippen. Genau dafür brauchen wir 2022.

### 2. Marktbreite

Der Anteil unserer Aktien über ihrem 20-Tage-Schnitt. Das ist bisher das
deutlichste Marktsignal: Lief schon fast alles, waren neue Put-Verkäufe
schlechter, in beiden Hälften des Zeitraums. Die Breite kommt aus unseren
eigenen Kursen und braucht keine neue Quelle.

### 3. Schwankung: Kontraindikator?

Für Put-Verkäufe bisher **eher umgekehrt**. Hohe Schwankung bringt mehr Prämie
und legt den Strike weiter weg. Auffällig schlecht war die ungewöhnlich
**ruhige** Aktie: wenig Prämie, Strike nah am Kurs.

Zwei Vorbehalte:

- Die Prämie ist gerechnet und nicht notiert. Nach einem Ausbruch überschätzt
  die Rechnung sie vermutlich, weil der Markt eine Beruhigung schon einpreist.
- Quartalszahlen sind nicht herausgefiltert.

Prüfbar wird das mit echten Optionspreisen. Die speichert der Tageslauf seit
September 2026.

„Außergewöhnlich“ heißt: verglichen mit der eigenen Historie der Aktie über ein
Jahr, nicht mit anderen Aktien. Ein Versorger mit 25 % kann extrem sein, eine
Halbleiteraktie mit 45 % normal.

### 4. Kurz-, mittel- und langfristiger Trend der Aktie

Ich würde die drei Trends **nicht addieren**. Die Wende-Punkte belohnen einen
starken Rückgang, eine Trendsumme belohnt das Gegenteil. Beides zusammen hebt
sich auf. Die Zahlen oben stützen eine Trendsumme auch nicht: „alle drei
aufwärts“ war in beiden Hälften nicht besser als „alle drei abwärts“.

Sinnvoller ist die Kombination:

- **Rücksetzer im Aufwärtstrend:** kurzfristig unten, langfristig oben.
- **Wende im Abwärtstrend:** kurzfristig oben, langfristig unten.

Ab dem 17.08. hielten bei den Kandidaten 71 % der Rücksetzer (108) und 62 % der
Wenden (111) den Strike. Davor gab es zu wenige für einen Vergleich.

### 5. Rezession

- Die offizielle Datierung der NBER kommt im Schnitt
  [7,3 Monate nach dem Höhepunkt](https://www.stlouisfed.org/on-the-economy/2021/may/challenges-dating-end-recessions).
  Für eine Entscheidung am selben Tag ist das zu spät. Wer sie rückwirkend
  einsetzt, rechnet mit Wissen aus der Zukunft.
- Schneller ist die
  [Sahm-Regel](https://fred.stlouisfed.org/series/sahmrealtime): Sie schlägt
  an, wenn die Arbeitslosenquote im Drei-Monats-Mittel mindestens 0,5 Punkte
  über ihrem tiefsten Stand der zwölf Monate davor liegt. Im November 2026 stand
  sie bei −0,03, also weit davon entfernt.
- Prüfen können wir beides nicht. Die letzte Rezession war im Frühjahr 2020,
  unsere Kurse beginnen 2021.

Empfehlung: höchstens als Hinweis im Dashboard, ohne Wirkung auf die Auswahl.
Auch das wäre eine neue Datenquelle und bräuchte ein eigenes ADR.

## Wie es in die Auswahl käme

| Stufe | Inhalt | Voraussetzung |
|---|---|---|
| 0 | Messung über fünf Jahre | Export vom Server |
| 1 | Punkte, Marktbreite und Schwankungsrang **anzeigen**, Kandidaten nach Punkten sortieren | H2 bestanden |
| 2 | Marktampel begrenzt die Zahl der neuen Trades je Woche | derselbe Effekt in mindestens drei von vier Jahren, danach auch auf neuen Tagen ab Januar 2027 |
| 3 | Schwankung oder Trendkombination als weiterer Punkt | wie Stufe 2 |

Eine mögliche Ampel, zum Diskutieren und nicht gemessen:

| Ampel | Lage | Neue Trades je Woche |
|---|---|---|
| Grün | Breite unter 60 %, S&P 500 über seinem 200-Tage-Schnitt | bis zu zwei |
| Gelb | Breite ab 60 % **oder** S&P 500 unter seinem 200-Tage-Schnitt | höchstens einer |
| Rot | beides | keiner |

## Zu entscheiden

1. Soll die Marktphase die **Zahl** der Trades begrenzen, oder soll sie nur
   angezeigt werden?
2. Bleibt es bei „hohe Schwankung ist kein Ausschluss“, bis echte
   Optionspreise etwas anderes zeigen?
3. Reicht dir für den S&P 500 `SPY` aus IBKR, oder möchtest du zusätzlich den
   VIX? Der VIX zeigt die erwartete statt der vergangenen Schwankung, wäre aber
   eine neue Datenquelle.
