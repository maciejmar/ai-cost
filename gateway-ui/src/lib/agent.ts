import type { Subscription } from "@/lib/api";

/** Zużycie konta = najbardziej wykorzystane okno (to ono ogranicza pracę); jak `worker.used_percent` w bramce.
 *  Okno nierozpoczęte albo po resecie liczy się jako 0%, okno bez odczytu jest pomijane. */
export function usedPercent(s: Subscription): number | null {
  const known: number[] = [];
  for (const w of s.windows) {
    if (w.state === "active" && w.remaining_percent != null) known.push(100 - w.remaining_percent);
    else if (w.state === "idle" || w.state === "reset_predicted") known.push(0);
  }
  return known.length ? Math.max(...known) : null;
}

/** Konto, które bramka wybierze przy „automatycznie”: najmniej zużyte z wolną pulą (≥ 3% w każdym oknie). */
export function leastUsed(accounts: Subscription[]): Subscription | null {
  const room = accounts.filter((a) =>
    a.windows.every((w) => w.state !== "active" || w.remaining_percent == null || w.remaining_percent >= 3));
  const rank = (a: Subscription) => usedPercent(a) ?? 1000;
  return room.sort((a, b) => rank(a) - rank(b) || a.key.localeCompare(b.key))[0] ?? null;
}
