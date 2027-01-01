# ADR 0080: Messplan Wende-Punkte — erst festlegen, dann auf neuen Daten messen

- Status: Angenommen (Freigabe durch den Projektinhaber am 2027-01-01)
- Datum: 2026-12-28, ergänzt am 2027-01-01 um den VIX als Nebenfrage, vor dem
  ersten Blick auf die neuen Daten
- Baut auf: [ADR 0056](0056-kaufsignale-und-zusatzkriterien.md),
  [ADR 0057](0057-torbedingungen-und-episoden.md) (Regel und Episoden),
  [ADR 0058](0058-optionsvorschlaege-im-rueckblick.md) (Put im Rückblick),
  [ADR 0042](0042-kein-historischer-earnings-filter.md) (keine historischen
  Berichtstermine)

## Kontext

Der Projektinhaber hat 446 Kandidaten vom 17.08. bis zum 08.12.2026 von Hand
beurteilt. Danach hat er das Ziel festgelegt: Die Auswahl soll **sichere
Put-Verkäufe** finden, nicht die kräftigsten Anstiege. Gehandelt werden ein bis
zwei Trades je Woche, angesehen werden höchstens drei Aktien je Tag.

Aus den Urteilen und den Kursen seit April 2026 sind fünf Merkmale entstanden,
die **Wende-Punkte**. Der Vorsprung in diesem Zeitraum hängt daran, wie man
rechnet (461 gegen 1.192 Kandidaten, mit dem Verfall des ADR 0058 464 gegen
1.208):

| Laufzeit des Puts | 3–5 Punkte über dem Strike | 0–2 Punkte |
|---|---:|---:|
| fest 25 Handelstage, erste Näherung | 83 % | 76 % |
| Monatsverfall wie in ADR 0058 | 77 % | 75 % |

Die zweite Zeile ist die strengere: Alle Trades eines Monats enden am selben
Freitag, in acht Monaten gibt es davon nur sieben. Bei festen Laufzeiten
zwischen 10 und 40 Handelstagen lag der Vorsprung immer zwischen 3 und 8
Prozentpunkten.

Das ist ein Verdacht und kein Beleg. Die Schwellen sind an denselben acht
Monaten abgelesen, an denen sie gut aussehen, und in diesen acht Monaten gab
es keinen längeren Abschwung. Der Bestand auf dem Server reicht fünf Jahre
zurück und enthält 2022.

Wer erst rechnet und dann festlegt, was als Erfolg gilt, findet immer einen.
Deshalb steht hier vor der Messung, was gemessen wird und wann es zählt.

## Entscheidung

### 1. Die fünf Wende-Punkte

Gerechnet an der Entscheidungskerze `i`, auf 195-Minuten-Kerzen, nur mit Kerzen
bis einschließlich `i`. ATR ist die vorhandene ATR nach Wilder über 14 Kerzen.

| Punkt | Bedingung |
|---|---|
| RSI war tief | kleinster RSI der letzten 12 Kerzen unter 35 |
| Starker Rückgang | höchstes Hoch der letzten 60 Kerzen minus tiefstes Tief der letzten 20 Kerzen, mindestens 7,5 ATR |
| RSI dreht kräftig | RSI mindestens 10 über seinem Durchschnitt |
| Platz nach oben | höchstes Hoch der letzten 60 Kerzen minus Schlusskurs, mindestens 5 ATR |
| Zügige Bewegung | Betrag der Kursänderung über 30 Kerzen geteilt durch die Summe der einzelnen Beträge, mindestens 0,15 |

Jede erfüllte Bedingung zählt einen Punkt, ohne Gewichte. Fehlt einer der
Werte, gibt es **keine** Punktzahl, nicht eine niedrigere.

### 2. Drei Hauptfragen

| | Frage | Gruppe A | Gruppe B | Einheit |
|---|---|---|---|---|
| H1 | Halten Aktien nach starkem Rückgang den Strike öfter? | Punkt „Starker Rückgang“ erfüllt | nicht erfüllt | jeder Entscheidungspunkt, alle Aktien |
| H2 | Schlagen drei bis fünf Punkte die Kandidaten mit null bis zwei? | 3–5 Punkte | 0–2 Punkte | erster Trigger je Episode |
| H3 | Bringen die Kaufsignale zusätzlich etwas? | 3–5 Punkte, Kandidatenregel erfüllt | 3–5 Punkte, Regel nicht erfüllt | jeder Entscheidungspunkt |

Verkauft wird jeweils der Put aus ADR 0058, bis zum Verfall gehalten.

Gezählt wird ab der 251. Kerze einer Reihe, auch bei H1. So lange braucht die
Kandidatenregel zum Einschwingen, und alle Gruppen sollen auf denselben Tagen
stehen. Reicht der Bestand bis August 2021 zurück, beginnen die Einstiege etwa im
Februar 2022. Der Bericht nennt den tatsächlichen Zeitraum.

**Maßgeblich ist der Anteil der Trades, die am Verfall über dem Strike enden.**
Daneben stehen der mittlere Ertrag auf das gebundene Kapital und der Anteil
der Trades mit Gewinn. Sie werden nicht miteinander verrechnet.

### 3. Der Zeitraum, der zählt

Es zählen nur Trades mit **Verfall vor dem 01.04.2026**. An allem danach sind
die Schwellen abgelesen. Der spätere Zeitraum wird getrennt ausgewiesen und
entscheidet nichts.

### 4. Bestanden ist eine Hauptfrage, wenn alles drei gilt

1. Gruppe A liegt über den gesamten Zeitraum mindestens **3 Prozentpunkte**
   über Gruppe B.
2. A liegt in mindestens **drei der vier Jahre 2022 bis 2025** über B. Ein Jahr,
   in dem eine der Gruppen weniger als 30 Trades hat, gilt als nicht gewonnen.
3. Der mittlere Ertrag auf das gebundene Kapital ist im **schlechtesten Jahr
   von A** nicht niedriger als im schlechtesten Jahr von B.

Das Jahr ist das Jahr des Einstiegs. Auch Bedingung 3 betrachtet nur Jahre von
2022 bis 2025, in denen beide Gruppen mindestens 30 Trades haben.

**Es entscheidet der Lauf mit dem Volatilitätsaufschlag 1,15**, Zins 4 % und
Abschlag 2 %. Der Aufschlag ist gesetzt und nicht gemessen, und er verschiebt
den Strike. Deshalb läuft die Messung zusätzlich mit 1,00 und 1,30 (ADR 0058,
Festlegung 2). Wird eine bestandene Hauptfrage dort verfehlt, gilt sie als
**nicht belastbar** und löst keine Änderung aus.

Zusätzlich werden drei Größen ausgewiesen, die nicht entscheiden: der
Unterschied **innerhalb desselben Tages** (er nimmt den Einfluss guter und
schlechter Markttage heraus), der Anteil über demselben Strike nach **fest 25
Handelstagen** und eine Schwankungsbreite aus zusammenhängenden Blöcken von 25 Tagen,
an denen es Trades gab. Einzelne Trades sind keine
unabhängigen Beobachtungen, weil sich ihre Laufzeiten überlappen.

### 5. Nebenfragen — sie liefern Vermutungen, keine Entscheidungen

Mit genug Vergleichen findet sich immer einer, der zufällig gut aussieht.
Diese Vergleiche stehen deshalb getrennt, ohne Urteil:

- **Trend der Aktie und des S&P 500:** Schlusskurs über oder unter dem
  Durchschnitt der letzten 40, 100 und 400 Kerzen (rund 20, 50 und 200
  Handelstage).
- **Schwankung der Aktie und des S&P 500:** realisierte Volatilität über 20
  Handelstage, eingeordnet in die eigenen letzten 252 Handelstage. Ab dem
  90. Perzentil gilt sie als außergewöhnlich hoch, bis zum 10. als
  außergewöhnlich ruhig.
- **Trendkombination der Aktie:** Rücksetzer im Aufwärtstrend (unter dem
  Durchschnitt der 40, über dem der 400 Kerzen) gegen Wende im Abwärtstrend
  (umgekehrt).
- **Marktbreite:** Anteil aller Aktien der Watchlist über ihrem
  40-Kerzen-Durchschnitt am selben Tag. Hoch ab 60 %, ausverkauft unter 30 %.
- **VIX:** die erwartete Schwankung des S&P 500, Schlussstand des letzten
  Handelstags **vor** dem Einstieg. Eingeordnet wie die Schwankung oben: Rang in
  den letzten 252 Handelstagen, ab dem 90. Perzentil außergewöhnlich hoch, bis
  zum 10. außergewöhnlich ruhig. Dazu der Stand selbst: ab 20 gegen darunter.
  Der Rang allein übersähe ein Jahr wie 2022, in dem der VIX durchgehend hoch
  stand und deshalb selten auffiel.
- **Blickformel:** eine Formel, die die Ja-/Nein-Urteile des Projektinhabers
  nachbildet. Ihre Gewichte stehen im Anhang und sind eingefroren.
- **Auswahl:** die drei besten je Tag und die zwei besten je Woche, nach
  Punkten, nach Blickformel und zufällig. Bei Gleichstand zählen alle
  Gleichrangigen anteilig. Die Wochenauswahl kennt am Montag schon die
  Kandidaten vom Freitag; sie ist eine Obergrenze und kein handelbares
  Verfahren.

Der S&P 500 kommt als `SPY` über IBKR in den Bestand, ohne in die Watchlist
aufgenommen zu werden. Fehlt er, bleiben seine Felder leer. Er
wird über **sieben** Jahre geholt: Der 200-Tage-Durchschnitt und der
Schwankungsrang brauchen bis zu 272 Handelstage Vorlauf, sonst fehlten beide
ausgerechnet 2022.

Für die Aktien selbst reicht der Bestand dafür nicht. Ihr langfristiger Trend
beginnt etwa im Juni, ihr Schwankungsrang etwa im September 2022.

Der **VIX** kommt ebenfalls über IBKR, als Tagesschlüsse über sieben Jahre. Er
steht in einer eigenen Datei neben dem Export und nicht im Bestand, denn er ist
ein Index und keine Aktie mit 195-Minuten-Kerzen. Fehlt er, bleiben seine Felder
leer. Die Hauptfragen brauchen ihn nicht.

### 6. Datenweg

Auf dem Server laufen die vorhandenen Kommandos `deepen-history` für `SPY` und
`export-bars`, dazu einmalig das Skript `scripts/vix_export.py`. Es ruft
einmal Kurse bei IBKR ab, schreibt eine Datei und berührt weder Datenbank noch
Installation. Gerechnet wird mit dem neuen Kommando `measure-puts` auf den
exportierten Dateien. Es öffnet keine Datenbank und keine Verbindung zur TWS
und verändert keinen Bestand.

`measure-puts` meldet jeden Kurssprung von mehr als 30 % zwischen zwei Kerzen,
entfernt ihn aber nicht. Ein echter Kurssturz ist genau der Verlust, um den es
geht. Aktien mit nachgewiesen beschädigter Reihe werden namentlich
ausgeschlossen und stehen so im Ergebnis. Bekannt ist APH (Aktiensplit vom
02.09.2026).

### 7. Was ein Ergebnis auslöst

Nichts von allein. Kandidatenregel, Tageslauf und Meldung bleiben unverändert.
Eine bestandene Hauptfrage führt zu einem eigenen ADR über die Umsetzung, eine
nicht bestandene wird hier als Nachtrag festgehalten. Schwellen werden nach
der Messung nicht nachgezogen; geänderte Schwellen brauchen neue Daten.

## Begründung

- **Punkte statt Gewichte:** Fünf Ja-/Nein-Fragen kann man am Chart nachprüfen.
  Gewichte wären eine weitere Stelle, an der sich das Verfahren an den acht
  Monaten festhalten kann.
- **Anteil über dem Strike statt Ertrag als Maßstab:** Er hängt nicht von der
  gerechneten Prämie ab, sondern nur von Strike und Kursverlauf. Der Ertrag
  steht als dritte Bedingung daneben, damit eine hohe Quote keine seltenen
  großen Verluste verdeckt.
- **Der Monatsverfall entscheidet, obwohl die feste Laufzeit besser aussieht:**
  Er ist der Kontrakt, den es sicher gab. Den Maßstab nach dem ersten Blick auf
  das Ergebnis zu wechseln, wäre genau der Fehler, den dieser Plan verhindern
  soll.
- **VIX über IBKR und nicht als freier Download:** Die Nutzungsbedingungen von
  [Cboe](https://www.cboe.com/terms) und [FRED](https://fred.stlouisfed.org/legal/)
  erlauben private Nutzung, schränken aber das Speichern ein. IBKR ist als
  Quelle freigegeben (ADR 0014). Ob das Konto die Daten des Index enthält, zeigt
  erst der Abruf.
- **Der VIX ersetzt den Volatilitätsaufschlag nicht.** ADR 0058, Festlegung 2,
  hat ihn dafür abgelehnt, auch weil er eine neue Datenquelle wäre, und dabei
  bleibt es. Über IBKR ist er hier keine. Hier beschreibt er nur die Lage
  am Markt und verändert weder Strike noch Prämie.
- **Rechnen außerhalb des Servers:** Der Server läuft auf `main` und trägt den
  Tageslauf. Für eine Messung wird dort kein ungeprüfter Zweig ausgecheckt.

## Konsequenzen

- Die Messung hat **keinen** Filter auf Quartalszahlen (ADR 0042). Beide
  Gruppen enthalten Trades, die der Tageslauf verworfen hätte.
- Die Prämie bleibt eine Modellzahl. Auch der Strike hängt an der geschätzten
  Volatilität. Nach einem Schwankungsausbruch ist diese Schätzung am
  unsichersten; die Nebenfrage zur Volatilität ist deshalb nur an der Quote
  lesbar, nicht am Ertrag.
- Die Watchlist ist die von heute. Aktien, die in den fünf Jahren
  herausgefallen sind, fehlen. Das hebt alle Gruppen an; der **Vergleich**
  leidet weniger, die absoluten Quoten sind zu gut.
- Eine Rezession lässt sich mit diesem Bestand nicht prüfen: Die letzte von der
  NBER datierte liegt im Frühjahr 2020, vor seinem Beginn.

## Ergebnis der Messung vom 2027-01-01

Gerechnet mit Stand `26d5a3f` auf dem Export vom selben Tag: 189 Aktien, 206.365
simulierte Verkäufe mit Verfall vor dem 01.04.2026, Einstiege ab dem 30.09.2021
an 1.107 Handelstagen, 53 Verfallstermine. Ausgeschlossen ist APH, nicht
auswertbar waren KHC und TRV (lückenhafte Reihen). Der VIX kam am selben Abend
dazu, mit 1.758 Tagesschlüssen aus IBKR ab Januar 2020; die Messung lief damit ein
zweites Mal und ergab für H1 bis H3 dieselben Zahlen.

| | Gruppe A | Gruppe B | Vorsprung | Schwankungsbreite | Ergebnis |
|---|---:|---:|---:|---:|---|
| H1 starker Rückgang | 77,7 % / +0,77 % | 73,5 % / +0,09 % | +4,2 | +1,7 bis +6,7 | **bestanden** |
| H2 drei bis fünf Punkte | 76,1 % / +0,53 % | 72,6 % / +0,04 % | +3,5 | −0,0 bis +7,0 | **bestanden** |
| H3 Kaufsignale zusätzlich | 76,8 % / +0,58 % | 77,7 % / +0,69 % | −0,9 | −3,1 bis +1,4 | **nicht bestanden** |

Angegeben sind der Anteil über dem Strike und der mittlere Ertrag auf das
gebundene Kapital. Mit den Aufschlägen 1,00 und 1,30 fallen alle drei Ergebnisse
gleich aus; H1 und H2 gelten damit als belastbar im Sinne von Abschnitt 4.

Einordnung:

- **H2 hat knapp bestanden.** In den Jahren 2024 (+0,3) und 2025 (+0,8) war der
  Vorsprung fast null, getragen haben ihn 2022 und 2023. Die Schwankungsbreite
  beginnt bei null.
- **Mehr Punkte sind nicht besser.** Mit drei Punkten hielten 77,9 %, mit vier
  76,1 %, mit fünf 73,4 %. Belegt ist die Schwelle, keine Rangfolge.
- **Die Kandidatenregel allein schlägt nicht irgendeine Aktie:** 73,5 % der
  Kandidaten gegen 74,9 % aller Aktien an allen Tagen.
- **Die Verluste bleiben.** Auch mit drei bis fünf Punkten endete etwa jeder
  vierte Trade unter dem Strike, im Mittel stand ein Gewinn von 2,0 % einem
  Verlust von 5,9 % gegenüber. An sechs von 53 Verfallsterminen hielt weniger als
  die Hälfte.

Die Nebenfragen bestätigen die Vermutungen aus den acht Monaten überwiegend
**nicht**: Marktbreite ab 60 % (73,9 gegen 73,2 %), Trendkombination (75,2 gegen
74,6 %) und eine außergewöhnlich hohe Schwankung der Aktie (78,8 gegen 74,7 %,
2022 aber 66 gegen 78 %) zeigen keinen über die Jahre stabilen Unterschied.

Der **VIX** hilft ebenso wenig. Kandidaten bei einem VIX ab 20 hielten in 73,8 %
der Fälle, darunter in 73,3 %; im obersten Zehntel seines Jahres waren es 74,8
gegen 73,3 %. Die Richtung wechselt von Jahr zu Jahr. Hohe Stände brachten etwas
mehr Ertrag (+0,48 gegen −0,01 % ab einem Stand von 20). Das passt dazu, dass das
Putmodell die Prämie aus der Schwankung der Aktie ableitet, und ist deshalb kein
Beleg für einen besseren Zeitpunkt.
In sehr ruhigen Phasen (unterstes Zehntel) hielten sogar mehr, 77,4 gegen 72,7 %,
auch das nicht in jedem Jahr. Die Schwankungsbreite schließt in allen drei Fällen
die Null ein.

## Anhang: Blickformel

Logistische Regression auf 341 Urteile (Ja oder Nein, ohne „unsicher“ und ohne
APH). Je Merkmal: Wert minus Mittel, geteilt durch Streuung, begrenzt auf ±3,
mal Gewicht. Dazu die Konstante −0,8041.

| Merkmal | Mittel | Streuung | Gewicht |
|---|---:|---:|---:|
| RSI minus RSI-Durchschnitt | 7,2724 | 6,7426 | 0,7827 |
| kleinster RSI der letzten 12 Kerzen | 37,5555 | 6,8489 | −0,4245 |
| Dauer der letzten Phase mit EMA 5 unter EMA 20, in Kerzen | 19,1437 | 19,8096 | 0,1765 |
| Schlusskurs minus EMA 20, in ATR | 0,5337 | 0,6555 | 1,0841 |
| Platz nach oben, in ATR | 4,7830 | 2,9611 | 0,3402 |
| Zügige Bewegung | 0,1223 | 0,0889 | 0,5148 |

Die Dauer endet an der Entscheidungskerze, falls EMA 5 dort nicht über EMA 20
liegt, sonst unmittelbar vor der jüngsten Kreuzung innerhalb der letzten sechs
Kerzen. Liegt die Kreuzung weiter zurück, ist sie null.
