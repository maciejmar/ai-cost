"use client";

import { AlertTriangle, Trash2 } from "lucide-react";
import { useNow } from "@/components/session";
import { TokenRing } from "@/components/token-ring";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { Subscription } from "@/lib/api";
import { compact, duration } from "@/lib/format";

const SOURCE_LABEL: Record<string, string> = {
  "claude-code-statusline": "Claude Code",
  "codex-logs": "sesje Codex",
  live: "na żywo od dostawcy",
  none: "brak odczytu",
};

const PRODUCT_NOTE: Record<Subscription["product"], string> = {
  claude: "Limit wspólny dla claude.ai, aplikacji Claude i Claude Code.",
  chatgpt: "Limity Codex w planie ChatGPT. Limitów wiadomości w czacie chatgpt.com OpenAI nigdzie nie udostępnia.",
};

const TOOL: Record<Subscription["product"], string> = { claude: "Claude Code", chatgpt: "Codex" };

export function SubscriptionCard({ s, onDelete }: { s: Subscription; onDelete?: () => void }) {
  const now = useNow(30_000);
  const observedAgo = s.observed_at ? Math.max((now - new Date(s.observed_at).getTime()) / 1000, 0) : null;
  const hasReading = s.windows.some((w) => w.used_percent != null);
  // Wszystkie okna odnowione od odczytu → zużycie na pewno 0%, wiek odczytu nie ma znaczenia
  const stale = s.stale && !s.windows.every((w) => w.renewed);

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {s.label}
          {s.plan && <Badge tone="primary">{s.plan}</Badge>}
          {hasReading && stale && (
            <Badge tone="warning">
              <AlertTriangle className="h-3 w-3" /> stary odczyt
            </Badge>
          )}
          {onDelete && (
            <Button variant="ghost" size="icon" className="ml-auto" aria-label={`Usuń ${s.label}`} onClick={onDelete}>
              <Trash2 className="h-4 w-4" />
            </Button>
          )}
        </CardTitle>
        <CardDescription>
          Źródło: {SOURCE_LABEL[s.source] ?? s.source}
          {s.host && ` · ${s.host}`}
          {observedAgo != null && ` · odczyt sprzed ${duration(observedAgo)}`}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="grid grid-cols-2 gap-2 sm:gap-4">
          {s.windows.map((w) => {
            const known = w.used_percent != null;
            return (
              <div key={w.id} className="flex flex-col items-center gap-1">
                <TokenRing
                  title={`Okno: ${w.label}`}
                  used={w.used_percent}
                  limit={known ? 100 : null}
                  resetAt={w.resets_at}
                  unit="%"
                  caption={known ? `zostało ${Math.round(w.remaining_percent!)}%` : undefined}
                  emptyHint="brak odczytu limitu"
                  hideReset={w.renewed}
                />
                {w.renewed && <span className="text-center text-[11px] text-good">okno odnowione — pełna pula</span>}
                {w.tokens != null && !w.renewed && (
                  <span className="text-center text-[11px] text-muted-foreground">
                    {TOOL[s.product]}: <span className="tabular font-medium text-foreground">{compact(w.tokens)}</span> tok. w oknie
                    {w.cached_tokens ? ` (+${compact(w.cached_tokens)} z cache)` : ""}
                  </span>
                )}
                {w.estimated_remaining_tokens != null && (
                  <span className="text-center text-[11px] text-muted-foreground" title="Szacunek: tokeny zużyte w tym oknie przeliczone przez procent zużycia limitu. Zakłada podobny model i proporcję wejście/wyjście.">
                    ≈ <span className="tabular font-medium text-foreground">{compact(w.estimated_remaining_tokens)}</span> tok. do wykorzystania (szacunek)
                  </span>
                )}
              </div>
            );
          })}
        </div>
        {hasReading && stale && (
          <p className="text-xs text-warning">
            Procent pochodzi z ostatniego użycia {TOOL[s.product]}. Zużycie w przeglądarce od tego czasu nie jest widoczne,
            dopóki {TOOL[s.product]} znów nie odświeży licznika (albo włącz tryb „live” w kolektorze).
          </p>
        )}
        {s.error && <p className="text-xs text-destructive">{s.error}</p>}
        <p className="text-xs text-muted-foreground">{PRODUCT_NOTE[s.product]}</p>
      </CardContent>
    </Card>
  );
}
