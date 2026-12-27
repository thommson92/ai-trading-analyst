# ADR 0079: Die TWS ohne zweite Anwendung — Lesemodus und keine Ruhezeiten

- Status: Vorgeschlagen
- Datum: 2026-12-27
- Ergänzt: [ADR 0014](0014-ibkr-produktivintegration-freigegeben.md); macht dessen
  Vorgabe „Read-Only API nicht aktivieren“ (wie die aus ADR 0013) gegenstandslos
- Setzt aus: [ADR 0078](0078-ruhezeiten-um-die-handelszeitpunkte.md)

## Kontext

Seit [ADR 0013](0013-interactive-brokers-kandidat-vorschlag.md) teilte sich
dieses Programm die TWS auf dem Server mit einer zweiten Anwendung, der Trade
Automation Toolbox (TAT), die darüber echte Orders übertrug. Zwei Festlegungen
hingen allein an ihr:

1. **„Read-Only API" blieb aus** (ADR 0013, ADR 0014, Doc 14 Stufe D). Der
   Schalter gilt TWS-weit und hätte auch TAT am Handeln gehindert. Dass dieses
   Programm nur liest, stand deshalb ausschließlich in seinem Code.
2. **Ruhezeiten um TATs Handelszeitpunkte** (ADR 0078): Die
   Marktdatenleitungen gehören dem Konto, nicht der Verbindung, also schwieg
   dieses Programm um TATs Aufträge herum.

Der Inhaber hat am 2026-12-27 mitgeteilt: **TAT läuft nicht mehr.** Die TWS
dient nur noch diesem Programm.

## Entscheidung

1. **Die Verbindung meldet sich im Lesemodus an** (`readonly=True` beim
   Verbindungsaufbau in `bar_source.py`). Ohne ihn fragt `ib_async` beim
   Aufbau offene und erledigte Orders ab. Bei eingeschaltetem „Read-Only API"
   lehnt die TWS das ab; `ib_async` wartet dann je Abfrage bis zum
   Verbindungs-Timeout (15 s), schreibt zwei ERROR-Zeilen „… orders request
   timed out" und verbindet erst danach. Gebraucht werden die Orders nirgends.
   Der Lesemodus ist auch bei ausgeschaltetem Schalter richtig — er verzichtet
   nur auf diese Abfragen —, die Reihenfolge von Deployment und
   TWS-Einstellung ist deshalb egal.

2. **„Read-Only API" wird in der TWS eingeschaltet.** Die Beschränkung im
   Code bleibt die verbindliche; der Schalter ist die zweite Sperre, die auch
   dann hält, wenn ein künftiger Code-Fehler einen ordererzeugenden Aufruf
   einführt.

3. **Die Ruhezeiten werden abgeschaltet, nicht entfernt.** In
   `config/default.yaml` steht `radius_minuten: 0`; die vom Inhaber am
   2026-10-09 validierten Zeitpunkte bleiben stehen. Mechanismus, Tests und
   Konfigurationsprüfung bleiben erhalten. Hängt wieder eine handelnde
   Anwendung an derselben TWS, ist der Weg zurück: Radius auf 5, Zeitpunkte
   gegen deren Handelsplan prüfen.

4. **Die eigene Client-ID 17 bleibt.** Sie kostet nichts und verhindert, dass
   eine später hinzukommende Anwendung mit der Standard-ID 0 kollidiert.

## Begründung

Beide Festlegungen aus der Koexistenz waren Zugeständnisse an TAT, keine
Eigenschaften dieses Programms. Ohne TAT kostet „Read-Only API" nichts und
schließt eine ganze Fehlerklasse aus. Die Ruhezeiten verlängerten den Backfill
an jedem Werktag um rund zehn Minuten (ADR 0078, Folgen) und schützten nur
noch eine Anwendung, die es nicht mehr gibt.

Abgeschaltet statt gelöscht, weil der Inhaber das so entschieden hat: Der
Mechanismus ist geprüft und klein, und eine zweite Anwendung an derselben TWS
ist nicht ausgeschlossen.

## Folgen

- ADR 0078 bleibt als Dokument stehen und gilt als **ausgesetzt**; die
  ADR-Übersicht vermerkt das.
- Der Backfill läuft ohne Pause durch; das Protokoll enthält keine Zeile
  `Ruhezeiten: …` mehr.
- Doc 14 Stufe D: „Read-Only API" **einschalten** statt „nicht aktivieren".
- Fragt künftiger Code Orders, Positionen aus Orderdaten oder Ausführungen ab,
  scheitert das am Lesemodus. Das ist gewollt; eine solche Änderung bräuchte
  ohnehin ein eigenes ADR (Doc 12: kein Trading aus diesem Programm).
