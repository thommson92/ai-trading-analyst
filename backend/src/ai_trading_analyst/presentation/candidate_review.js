// Zustandslogik der Kandidatendurchsicht -- ohne DOM, damit sie pruefbar ist
// (frontend/src/lib/kandidatendurchsicht.test.ts). Wird beim Erzeugen der
// Seite in candidate_review.html eingesetzt.
//
// Zustand: { urteile: { [id]: Urteil }, gesehen: { [symbol]: Sekunden } }
// `gesehen` ist die juengste Kerze, die je fuer eine Aktie gezeigt wurde.
// Daran allein haengt, ob ein Urteil blind war: Wer eine spaetere Kerze schon
// kannte, urteilt nicht mehr blind -- auch nicht nach einem Zuruecksetzen.
const Durchsicht = (() => {
  const leer = () => ({ urteile: {}, gesehen: {} });

  const hat = (zustand, kandidat, feld) => Boolean((zustand.urteile[kandidat.id] || {})[feld]);

  const offeneDerAktie = (kandidaten, zustand, symbol) =>
    kandidaten.filter((k) => k.symbol === symbol && !hat(zustand, k, "trade"));

  // Der Chart bis heute verriete jeden anderen offenen Kandidaten der Aktie.
  const istAufgedeckt = (kandidaten, zustand, kandidat) =>
    offeneDerAktie(kandidaten, zustand, kandidat.symbol).length === 0;

  // Der Vorlauf eines spaeteren Kandidaten zeigt den Verlauf nach einem
  // frueheren. Solange der offen ist, bleibt der spaetere gesperrt.
  const sperrender = (kandidaten, zustand, kandidat) =>
    offeneDerAktie(kandidaten, zustand, kandidat.symbol)
      .filter((k) => k.kerze < kandidat.kerze)
      .sort((a, b) => a.kerze - b.kerze)[0] || null;

  function merkeGesehen(zustand, symbol, bis) {
    zustand.gesehen[symbol] = Math.max(zustand.gesehen[symbol] || 0, bis);
  }

  function setzeTrade(zustand, kandidat, kontext, wert, notiz, jetzt) {
    if (hat(zustand, kandidat, "trade")) return false;
    zustand.urteile[kandidat.id] = {
      symbol: kandidat.symbol,
      kontext,
      trade: wert,
      trade_notiz: notiz,
      trade_am: jetzt,
      blind: (zustand.gesehen[kandidat.symbol] || 0) <= kandidat.kerze,
      geaendert: jetzt,
    };
    return true;
  }

  function setzeErgebnis(zustand, kandidat, felder, jetzt) {
    const urteil = zustand.urteile[kandidat.id];
    if (!urteil) return false;
    Object.assign(urteil, felder, { ergebnis_am: jetzt, geaendert: jetzt });
    return true;
  }

  // Erst alle blinden Urteile in zeitlicher Folge, dann die Ergebnisse.
  function naechsterOffener(kandidaten, zustand, aktiv) {
    for (const feld of ["trade", "ergebnis"])
      for (let s = 1; s <= kandidaten.length; s++) {
        const i = (aktiv + s) % kandidaten.length;
        const k = kandidaten[i];
        if (!hat(zustand, k, feld) && !sperrender(kandidaten, zustand, k)) return i;
      }
    return aktiv;
  }

  const juenger = (a, b, feld) => ((b[feld] || "") > (a[feld] || "") ? b : a);

  // Je Urteil gewinnt der juengere Stand, Trade und Ergebnis getrennt.
  function verschmelze(eigen, fremd) {
    const neu = { urteile: { ...eigen.urteile }, gesehen: { ...eigen.gesehen } };
    for (const [id, b] of Object.entries(fremd.urteile || {})) {
      const a = neu.urteile[id];
      if (!a) { neu.urteile[id] = b; continue; }
      const trade = juenger(a, b, "trade_am"), ergebnis = juenger(a, b, "ergebnis_am");
      neu.urteile[id] = {
        ...trade,
        ergebnis: ergebnis.ergebnis,
        ergebnis_notiz: ergebnis.ergebnis_notiz,
        ergebnis_am: ergebnis.ergebnis_am,
        geaendert: juenger(a, b, "geaendert").geaendert,
      };
    }
    for (const [symbol, bis] of Object.entries(fremd.gesehen || {})) merkeGesehen(neu, symbol, bis);
    return neu;
  }

  const ungesichert = (zustand, letzterExport) =>
    Object.values(zustand.urteile).filter((u) => u.geaendert > (letzterExport || "")).length;

  return { leer, hat, offeneDerAktie, istAufgedeckt, sperrender, merkeGesehen, setzeTrade,
    setzeErgebnis, naechsterOffener, verschmelze, ungesichert };
})();
