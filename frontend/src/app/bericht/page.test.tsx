import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  Berichtsseite,
  KOPF_ABSCHNITTE,
  REITER_ABSCHNITTE,
  weitereAbschnitte,
} from '@/components/bericht/Berichtsseite';
import type { ReportDocument } from '@/lib/api';

import bericht from '../../lib/__fixtures__/bericht.json';

const DOKUMENT = bericht as unknown as ReportDocument;

const suche = new URLSearchParams();
const replace = vi.fn();
vi.mock('next/navigation', () => ({
  useSearchParams: () => suche,
  useRouter: () => ({ replace }),
  usePathname: () => '/bericht',
}));

afterEach(() => {
  cleanup();
  suche.delete('tab');
  vi.clearAllMocks();
});

describe('Der Kandidatenbericht', () => {
  it('zeigt im Kopf Kurs, Berichtstermin, Put, Empfehlung, Scores und Signale', () => {
    render(<Berichtsseite dokument={DOKUMENT} />);
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('NVDA');
    expect(screen.getAllByText('176,40 $').length).toBeGreaterThan(0);
    expect(screen.getByText('Berichtstermin frei')).toBeTruthy();
    expect(screen.getByText(/Strike 165,00 \$/)).toBeTruthy();
    expect(screen.getByText('Kandidat')).toBeTruthy();
    expect(screen.getByLabelText('Signale ABE')).toBeTruthy();
  });

  it('ordnet jeden bekannten Abschnitt genau einem Reiter zu', () => {
    const zugeordnet = Object.values(REITER_ABSCHNITTE).flat();
    expect(new Set(zugeordnet).size).toBe(zugeordnet.length);
    // Die achtzehn Abschnitte des Schemas: alles ausser den zwei im Kopf.
    const schema = Object.keys(DOKUMENT.abschnitte).filter((n) => n !== 'NEUER_ABSCHNITT');
    for (const name of schema) {
      expect(zugeordnet.includes(name) || KOPF_ABSCHNITTE.includes(name), name).toBe(true);
    }
  });

  it('zeigt einen unbekannten Abschnitt unter Weitere Abschnitte, nicht gar nicht', () => {
    expect(weitereAbschnitte(DOKUMENT)).toEqual(['NEUER_ABSCHNITT']);
    render(<Berichtsseite dokument={DOKUMENT} />);
    fireEvent.click(screen.getByRole('tab', { name: /Weitere Abschnitte/ }));
    expect(screen.getByText(/aus einer spaeteren Fassung/)).toBeTruthy();
  });

  it('zeigt ein unbekanntes Feld unter Weitere Felder', () => {
    render(<Berichtsseite dokument={DOKUMENT} />);
    // Technik ist der erste Reiter; das fremde Feld liegt in der Lage.
    fireEvent.click(screen.getByText(/Weitere Felder/));
    // Zweimal: unter Weitere Felder und im Rohdokument -- beides ist richtig.
    expect(screen.getAllByText('Neues feld aus der zukunft').length).toBeGreaterThan(0);
    expect(screen.getAllByText('42').length).toBeGreaterThan(0);
  });

  it('zeigt Wende-Punkte und Merkmale, aber nur, wenn der Bericht sie kennt', () => {
    const { rerender } = render(<Berichtsseite dokument={DOKUMENT} />);
    expect(screen.queryByText('Wende-Punkte (deterministisch)')).toBeNull();

    const neu = structuredClone(bericht) as unknown as {
      abschnitte: { TECHNISCHE_LAGE: { inhalt: Record<string, unknown> } };
    };
    neu.abschnitte.TECHNISCHE_LAGE.inhalt.wende_punkte = {
      version: 'wende-punkte-1.0',
      points: 4,
      notification_threshold: 3,
      features: {
        lowest_rsi: 28.4,
        decline_atr: 9.1,
        rsi_lead: 11.2,
        room_atr: 6.3,
        efficiency: 0.08,
      },
    };
    rerender(<Berichtsseite dokument={neu as unknown as ReportDocument} />);

    const karte = screen.getByText('Wende-Punkte (deterministisch)').closest('section');
    const werte = Array.from(karte?.querySelectorAll('.kennzahl-wert') ?? []).map(
      (e) => e.textContent,
    );
    expect(werte).toEqual(['4', '28.4', '9.1 ATR', '11.2', '6.3 ATR', '0.08']);
    expect(screen.getByText('gemeldet ab 3')).toBeTruthy();
  });

  it('haelt den Reiter in der Adresse fest', () => {
    render(<Berichtsseite dokument={DOKUMENT} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Optionen' }));
    expect(replace).toHaveBeenCalledWith('?tab=optionen', { scroll: false });
  });

  it('oeffnet den Reiter aus der Adresse', () => {
    suche.set('tab', 'quellen');
    render(<Berichtsseite dokument={DOKUMENT} />);
    expect(screen.getByRole('tab', { name: 'Quellen' }).getAttribute('aria-selected')).toBe('true');
    expect(screen.getByRole('link', { name: 'Reuters' }).getAttribute('href')).toBe(
      'https://www.reuters.com/x',
    );
  });

  it('zeichnet die Jahresreihen und nennt jede Kennzahl beim Namen', () => {
    // ADR 0067: Der Verlauf steht neben der Tabelle. In jsdom hat der
    // Container die Breite null und zeichnet keine Linie -- pruefbar ist
    // damit die Gliederung, nicht das Bild. Die Zahlen selbst prueft
    // `jahresreihen.test.ts`.
    suche.set('tab', 'fundamental');
    render(<Berichtsseite dokument={DOKUMENT} />);

    expect(screen.getByText('Geschäftsgang')).toBeTruthy();
    expect(screen.getByText('Margen und Renditen')).toBeTruthy();
    expect(screen.getByText('Bilanzverhältnisse')).toBeTruthy();
    expect(screen.queryByText(/Keine Jahresreihe/)).toBeNull();
  });

  it('sagt bei einem Bericht ohne Jahresreihe, warum keine da ist', () => {
    // Ein leerer Platz saehe aus wie ein Fehler. Berichte vor ADR 0067
    // tragen keine Reihe, und das ist eine Auskunft.
    suche.set('tab', 'fundamental');
    const ohneHistorie = {
      ...DOKUMENT,
      abschnitte: {
        ...DOKUMENT.abschnitte,
        FUNDAMENTALE_BEWERTUNG: {
          ...DOKUMENT.abschnitte['FUNDAMENTALE_BEWERTUNG'],
          inhalt: { status: 'COMPLETED', metrics: {} },
        },
      },
    } as unknown as ReportDocument;
    render(<Berichtsseite dokument={ohneHistorie} />);

    expect(screen.getByText(/Keine Jahresreihe/)).toBeTruthy();
  });

  it('rechnet die Einheiten des Backends richtig um', () => {
    // FRACTION ist ein Anteil, RATIO ein Verhaeltnis: 0,42 sind 42 %, ein
    // KGV von 34,2 bleibt 34,20 -- und nie 3420 %.
    suche.set('tab', 'fundamental');
    render(<Berichtsseite dokument={DOKUMENT} />);
    expect(screen.getByText('KGV')).toBeTruthy();
    expect(screen.getByText('34,20')).toBeTruthy();
    expect(screen.getByText('42 %')).toBeTruthy();
    expect(screen.getByText('130,5 Mrd. USD')).toBeTruthy();
    expect(screen.queryByText(/3420/)).toBeNull();
  });
});
