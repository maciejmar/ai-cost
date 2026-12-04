"use client";

import { ArrowRight } from "lucide-react";
import { useEffect, useState } from "react";
import { PageHeader } from "@/components/stat";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/input";
import { api, type Lane, type Routing } from "@/lib/api";
import { LANE_LABEL } from "@/lib/format";
import { cn } from "@/lib/utils";

type Preview = {
  strategy: string;
  complexity: number | null;
  reasons: string[];
  candidates: { model: string; provider: string; lane: Lane; tier: string; available: boolean }[];
};

const LANE_HINT: Record<Lane, string> = {
  subscription: "do wyczerpania okna subskrypcji",
  api: "modele premium, do limitu tokenów premium",
  cheap: "te same klucze, do limitu tokenów tanich modeli",
  free: "darmowe tiery i lokalna Ollama",
};

export default function RoutingPage() {
  const [routing, setRouting] = useState<Routing | null>(null);
  const [prompt, setPrompt] = useState("Przeanalizuj architekturę tego serwisu krok po kroku i zaproponuj plan migracji.");
  const [strategy, setStrategy] = useState("auto");
  const [preview, setPreview] = useState<Preview | null>(null);

  useEffect(() => {
    api<Routing>("/api/routing").then(setRouting);
  }, []);

  async function run(e: React.FormEvent) {
    e.preventDefault();
    setPreview(await api<Preview>("/api/routing/preview", { method: "POST", json: { prompt, strategy } }));
  }

  const firstAvailable = preview?.candidates.findIndex((c) => c.available) ?? -1;

  return (
    <>
      <PageHeader
        title="Routing"
        description="Najpierw źródło (subskrypcja → klucz API → tanie → darmowe), w każdym źródle model dopasowany do zadania. Kolejni kandydaci to fallback przy 429, 5xx lub wyczerpanym limicie."
      />

      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Kolejność źródeł</CardTitle>
            <CardDescription>
              Pas modelu zależy od rozliczenia klucza (zakładka „Providerzy i limity”) i klasy modelu w gateway/routing.yml.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {routing?.lanes.map((lane, i) => {
              const models = Object.entries(routing.models).filter(([, m]) => m.lane === lane);
              return (
                <div key={lane} className="flex flex-col gap-1.5">
                  <div className="flex items-baseline gap-2">
                    <Badge tone="primary" className="w-24 justify-center">
                      {i + 1}. {LANE_LABEL[lane]}
                    </Badge>
                    <span className="text-xs text-muted-foreground">{LANE_HINT[lane]}</span>
                  </div>
                  <div className="flex flex-wrap gap-1.5 pl-1 text-sm">
                    {models.length === 0 ? (
                      <span className="text-xs text-muted-foreground">
                        {lane === "subscription" ? "Brak — oznacz klucz jako subskrypcję" : "Brak modeli"}
                      </span>
                    ) : (
                      models.map(([name, m]) => (
                        <span key={name} className="rounded-sm border border-border px-1.5 py-0.5">
                          {name} <span className="text-xs text-muted-foreground">{m.tier}</span>
                        </span>
                      ))
                    )}
                  </div>
                </div>
              );
            })}
            {routing && (
              <p className="text-xs text-muted-foreground">
                Dopasowanie do zadania w każdym pasie:{" "}
                {Object.entries(routing.strategies)
                  .map(([name, tiers]) => `${name}: ${tiers.join(" → ")}`)
                  .join(" · ")}
                . auto: złożoność ≥ {routing.auto.smart_threshold} → smart, ≥ {routing.auto.balanced_threshold} → balanced, inaczej cheap.
              </p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Podgląd decyzji</CardTitle>
            <CardDescription>Sprawdź, gdzie trafi prompt — bez wywoływania modelu. Przekreślone: brak klucza.</CardDescription>
          </CardHeader>
          <CardContent>
            <form onSubmit={run} className="flex flex-col gap-3">
              <textarea
                className="min-h-24 w-full rounded-md border border-border bg-surface p-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
              />
              <div className="flex items-end gap-2">
                <Field label="X-Gateway-Strategy">
                  <Select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
                    {["auto", "cheap", "smart", "fast"].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </Select>
                </Field>
                <Button type="submit">Sprawdź</Button>
              </div>
            </form>
            {preview && (
              <div className="mt-4 flex flex-col gap-3 text-sm">
                <div>
                  Strategia: <span className="font-semibold">{preview.strategy}</span>
                  {preview.complexity != null && <span className="text-muted-foreground"> · złożoność {preview.complexity}</span>}
                </div>
                {preview.reasons.length > 0 && (
                  <ul className="list-inside list-disc text-xs text-muted-foreground">
                    {preview.reasons.map((r) => (
                      <li key={r}>{r}</li>
                    ))}
                  </ul>
                )}
                {routing?.lanes.map((lane) => {
                  const items = preview.candidates.map((c, i) => ({ ...c, i })).filter((c) => c.lane === lane);
                  if (items.length === 0) return null;
                  return (
                    <div key={lane} className="flex flex-wrap items-center gap-1.5">
                      <span className="w-20 text-xs text-muted-foreground">{LANE_LABEL[lane]}</span>
                      {items.map((c, j) => (
                        <span key={c.model} className="flex items-center gap-1.5">
                          {j > 0 && <ArrowRight className="h-3 w-3 text-muted-foreground" />}
                          <Badge
                            tone={c.i === firstAvailable ? "good" : "neutral"}
                            className={cn(!c.available && "line-through opacity-60")}
                          >
                            {c.model}
                          </Badge>
                        </span>
                      ))}
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </>
  );
}
