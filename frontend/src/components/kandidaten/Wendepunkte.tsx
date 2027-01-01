import type { ReactNode } from 'react';

import { Badge } from '@/components/ui/Badge';

/**
 * Die Wende-Punkte eines Kandidaten (ADR 0081). Die Farbe sagt nur, ob er
 * gemeldet wurde -- mehr Punkte sind nicht besser (ADR 0080).
 */
export function Wendepunkte({
  punkte,
  schwelle,
  darunter,
}: {
  punkte: number | null | undefined;
  schwelle: number | null | undefined;
  darunter: boolean | undefined;
}): ReactNode {
  if (schwelle === null || schwelle === undefined) return null; // von vor ADR 0081
  if (punkte === null || punkte === undefined) return <Badge variante="warnung">Punkte unbekannt</Badge>;
  return (
    <Badge
      variante={darunter === true ? 'neutral' : 'akzent'}
      title={`Wende-Punkte von 0 bis 5, gemeldet ab ${String(schwelle)}`}
    >
      {punkte} {punkte === 1 ? 'Punkt' : 'Punkte'}
    </Badge>
  );
}
