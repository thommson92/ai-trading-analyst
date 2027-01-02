import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { Laufdetail } from '@/components/laeufe/Laufdetail';
import type { AnalysisRunDetail, ReportSummary } from '@/lib/api';

afterEach(() => {
  cleanup();
});

const LAUF: AnalysisRunDetail = {
  id: 'lauf-a',
  status: 'COMPLETED',
  started_at: '2026-09-17T17:50:00+00:00',
  completed_at: '2026-09-17T18:08:00+00:00',
  number_of_stocks: 186,
  candidates_found: 0,
  error_message: null,
  earnings_excluded: 3,
  earnings_unknown: 1,
  module_errors: 0,
  suppressed: [
    {
      symbol: 'MSFT',
      blocking_run_id: 'lauf-0',
      blocking_evaluated_at: '2026-09-15T17:50:00+00:00',
    },
  ],
  suppression_window_days: 7,
};

function kandidat(symbol: string, punkte: number): ReportSummary {
  return {
    report_id: `b-${symbol}`,
    analysis_run_id: LAUF.id,
    symbol,
    created_at: '2026-09-17T18:05:00+00:00',
    recommendation: 'WATCH',
    swing_score: null,
    investment_score: null,
    company_name: null,
    close: null,
    decision_candle_at: null,
    signal_letters: null,
    turning_points: punkte,
    notification_threshold: 3,
    below_threshold: punkte < 3,
    false_signal_risk: null,
    earnings_status: null,
    earnings_next_date: null,
    earnings_candles_until: null,
    options_status: null,
    options_reason: null,
    put_suggestion: null,
  };
}

/** Die Symbole der Karte mit diesem Titel, in Anzeigereihenfolge. */
function symboleUnter(titel: string | RegExp): string[] {
  const karte = screen.getByText(titel).closest('section');
  if (karte === null) throw new Error(`keine Karte zu ${String(titel)}`);
  return Array.from(karte.querySelectorAll('.kandidatenkarte-symbol')).map(
    (e) => e.textContent,
  );
}

describe('Das Laufdetail', () => {
  it('zeigt alle Kandidaten und trennt die nicht gemeldeten ab (ADR 0081)', () => {
    render(
      <Laufdetail
        lauf={LAUF}
        kandidaten={[kandidat('AAA', 1), kandidat('BBB', 3), kandidat('CCC', 2)]}
      />,
    );

    expect(symboleUnter('Kandidaten nach Swing-Score')).toEqual(['BBB']);
    expect(symboleUnter(/Nicht gemeldet, zu wenige Wende-Punkte \(2\)/)).toEqual(['AAA', 'CCC']);
  });

  it('sagt, wenn kein Kandidat die Meldeschwelle erreichte', () => {
    render(<Laufdetail lauf={LAUF} kandidaten={[kandidat('AAA', 1)]} />);

    expect(screen.getByText('Kein Kandidat dieses Laufs erreichte die Meldeschwelle.')).toBeTruthy();
    expect(screen.queryByText('Dieser Lauf hat keinen Kandidaten hervorgebracht.')).toBeNull();
  });

  it('zeigt die Sperrliste als abgeleitet und mit dem sperrenden Lauf', () => {
    render(<Laufdetail lauf={LAUF} kandidaten={[]} />);

    expect(
      screen.getByText(/1 Symbole durch die Wiederholsperre .*Fenster 7 Tage, abgeleitet/),
    ).toBeTruthy();
    expect(screen.getByRole('link', { name: 'zum Lauf' }).getAttribute('href')).toMatch(
      /^\/laeufe\/?\?id=lauf-0$/,
    );
    expect(screen.getByText('Dieser Lauf hat keinen Kandidaten hervorgebracht.')).toBeTruthy();
  });

  it('sagt, wenn die Sperre nicht gerechnet wurde, und zeigt keine Liste', () => {
    render(
      <Laufdetail
        lauf={{ ...LAUF, suppressed: [], suppression_window_days: null }}
        kandidaten={[]}
      />,
    );
    expect(screen.getByText('nicht gerechnet')).toBeTruthy();
    expect(screen.queryByText(/Fenster \d+ Tage/)).toBeNull();
  });

  it('nennt die unbekannten Berichtstermine als Warnung, nicht als Entwarnung', () => {
    render(<Laufdetail lauf={LAUF} kandidaten={[]} />);
    expect(screen.getByText(/kein belegter Nichttermin/)).toBeTruthy();
  });
});
