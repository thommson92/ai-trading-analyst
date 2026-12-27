// @vitest-environment node
//
// Die Zustandslogik der Kandidatendurchsicht. Sie gehoert zum Backend
// (`cli candidate-review` setzt sie in eine eigenstaendige Seite ein), wird
// aber hier geprueft, weil hier die JavaScript-Testumgebung steht.
//
// Es haengt mehr daran als Bedienkomfort: Mit den Urteilen wird die
// Signalregel beurteilt. Ein faelschlich als blind gefuehrtes Urteil oder ein
// verlorenes saehe man der Auswertung nicht an.

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { runInNewContext } from 'node:vm';

import { describe, expect, it } from 'vitest';

interface Kandidat {
  id: string;
  symbol: string;
  kerze: number;
}
interface Urteil {
  trade: string;
  trade_am: string;
  blind: boolean;
  geaendert: string;
  ergebnis?: string;
}
interface Zustand {
  urteile: Record<string, Urteil>;
  gesehen: Record<string, number>;
}
interface Logik {
  leer: () => Zustand;
  istAufgedeckt: (alle: Kandidat[], z: Zustand, k: Kandidat) => boolean;
  sperrender: (alle: Kandidat[], z: Zustand, k: Kandidat) => Kandidat | null;
  merkeGesehen: (z: Zustand, symbol: string, bis: number) => void;
  setzeTrade: (
    z: Zustand,
    k: Kandidat,
    kontext: object,
    wert: string,
    notiz: string,
    jetzt: string,
  ) => boolean;
  setzeErgebnis: (z: Zustand, k: Kandidat, felder: object, jetzt: string) => boolean;
  naechsterOffener: (alle: Kandidat[], z: Zustand, aktiv: number) => number;
  verschmelze: (eigen: Zustand, fremd: Partial<Zustand>) => Zustand;
  ungesichert: (z: Zustand, letzterExport: string) => number;
}

const quelle = readFileSync(
  join(
    import.meta.dirname,
    '../../../backend/src/ai_trading_analyst/presentation/candidate_review.js',
  ),
  'utf8',
);
const L = runInNewContext(`${quelle}\nDurchsicht`) as Logik;

const A: Kandidat = { id: 'X|100', symbol: 'X', kerze: 100 };
const B: Kandidat = { id: 'X|200', symbol: 'X', kerze: 200 };
const C: Kandidat = { id: 'Y|150', symbol: 'Y', kerze: 150 };
const ALLE = [A, C, B];

const trade = (z: Zustand, k: Kandidat, wert = 'ja', am = '2026-01-01'): boolean =>
  L.setzeTrade(z, k, {}, wert, '', am);

describe('Aufdecken', () => {
  it('wartet auf jeden Kandidaten derselben Aktie, nicht auf fremde', () => {
    const z = L.leer();
    trade(z, A);
    expect(L.istAufgedeckt(ALLE, z, A)).toBe(false);
    trade(z, B);
    expect(L.istAufgedeckt(ALLE, z, A)).toBe(true);
    expect(L.istAufgedeckt(ALLE, z, C)).toBe(false);
  });

  it('sperrt den späteren Kandidaten, solange ein früherer offen ist', () => {
    const z = L.leer();
    expect(L.sperrender(ALLE, z, B)).toEqual(A);
    expect(L.sperrender(ALLE, z, A)).toBeNull();
    trade(z, A);
    expect(L.sperrender(ALLE, z, B)).toBeNull();
  });
});

describe('Blindheit', () => {
  it('gilt an der eigenen Entscheidungskerze', () => {
    const z = L.leer();
    L.merkeGesehen(z, 'X', A.kerze);
    trade(z, A);
    expect(z.urteile[A.id]?.blind).toBe(true);
  });

  it('kehrt nach Aufdecken und Zurücksetzen für keinen Kandidaten zurück', () => {
    const z = L.leer();
    trade(z, A);
    trade(z, B);
    L.merkeGesehen(z, 'X', 999);
    z.urteile = {};
    trade(z, A);
    trade(z, B);
    expect(z.urteile[A.id]?.blind).toBe(false);
    expect(z.urteile[B.id]?.blind).toBe(false);
  });

  it('überschreibt kein gefälltes Urteil', () => {
    const z = L.leer();
    trade(z, A, 'ja');
    expect(trade(z, A, 'nein')).toBe(false);
    expect(z.urteile[A.id]?.trade).toBe('ja');
  });
});

describe('Reihenfolge', () => {
  it('führt erst durch alle Trade-Urteile, dann durch die Ergebnisse', () => {
    const z = L.leer();
    trade(z, A);
    expect(L.naechsterOffener(ALLE, z, 0)).toBe(1);
    trade(z, C);
    expect(L.naechsterOffener(ALLE, z, 1)).toBe(2);
    trade(z, B);
    expect(L.naechsterOffener(ALLE, z, 2)).toBe(0);
  });

  it('springt nie auf einen gesperrten Kandidaten', () => {
    expect(L.naechsterOffener([B, A], L.leer(), 1)).toBe(1);
  });
});

describe('Zusammenführen', () => {
  it('lässt einen alten Import kein neueres Urteil überschreiben', () => {
    const alt = L.leer();
    trade(alt, A, 'ja', '2026-01-01');
    const neu = L.leer();
    trade(neu, A, 'nein', '2026-02-01');
    L.setzeErgebnis(neu, A, { ergebnis: 'teils' }, '2026-02-02');

    for (const z of [L.verschmelze(neu, alt), L.verschmelze(alt, neu)]) {
      expect(z.urteile[A.id]?.trade).toBe('nein');
      expect(z.urteile[A.id]?.ergebnis).toBe('teils');
    }
  });

  it('behält eigene und fremde Urteile und das weiteste Gesehene', () => {
    const eigen = L.leer();
    trade(eigen, A);
    L.merkeGesehen(eigen, 'X', 500);
    const fremd = L.leer();
    trade(fremd, C);
    L.merkeGesehen(fremd, 'X', 300);

    const z = L.verschmelze(eigen, fremd);
    expect(Object.keys(z.urteile).sort()).toEqual([A.id, C.id]);
    expect(z.gesehen.X).toBe(500);
  });

  it('zählt nur, was seit dem letzten Export geändert wurde', () => {
    const z = L.leer();
    trade(z, A, 'ja', '2026-01-01');
    trade(z, C, 'ja', '2026-03-01');
    expect(L.ungesichert(z, '')).toBe(2);
    expect(L.ungesichert(z, '2026-02-01')).toBe(1);
  });
});
