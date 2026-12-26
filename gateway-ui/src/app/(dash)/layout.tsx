"use client";

import {
  BarChart3, BellRing, Bot, Boxes, Building2, CreditCard, Gauge, KeyRound, LogOut, Route, Sparkles, Tags, Users,
} from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { SessionProvider, useSession } from "@/components/session";
import { api, type User } from "@/lib/api";
import { cn } from "@/lib/utils";

const NAV = [
  { href: "/", label: "Przegląd", icon: Gauge },
  { href: "/subscriptions", label: "Abonamenty", icon: CreditCard },
  { href: "/alerts", label: "Alerty", icon: BellRing },
  { href: "/agent", label: "Agent", icon: Bot },
  { href: "/app-design", label: "App design", icon: Sparkles },
  { href: "/costs", label: "Koszty", icon: BarChart3 },
  { href: "/org-usage", label: "Zużycie API", icon: Building2 },
  { href: "/apps", label: "Aplikacje i klucze", icon: Boxes },
  { href: "/providers", label: "Providerzy i limity", icon: KeyRound },
  { href: "/routing", label: "Routing", icon: Route },
  { href: "/pricing", label: "Cennik", icon: Tags },
  { href: "/users", label: "Użytkownicy", icon: Users },
];

export default function DashLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    api<User>("/api/auth/me")
      .then(setUser)
      .catch(() => router.replace("/login"));
  }, [router]);

  if (!user) {
    return <div className="dashboard-canvas flex min-h-screen items-center justify-center text-sm text-muted-foreground">Ładowanie…</div>;
  }

  return (
    <SessionProvider user={user}>
      <Shell>{children}</Shell>
    </SessionProvider>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, currency, setCurrency } = useSession();

  async function logout() {
    await api("/api/auth/logout", { method: "POST" });
    router.replace("/login");
  }

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="gradient-card flex shrink-0 flex-col gap-1 border-b p-3 md:w-56 md:border-b-0 md:border-r">
        <Image
          src="/webabylogo-mark.png"
          alt="Webaby"
          width={67}
          height={96}
          className="brand-logo mx-2 mb-2 mt-1 h-auto w-12"
          unoptimized
          priority
        />
        <div className="brand-name px-2 pb-3 pt-1 text-sm font-semibold">AIGateway-X</div>
        <nav className="flex gap-1 overflow-x-auto md:flex-col">
          {NAV.filter(({ href }) => href !== "/users" || user.role === "admin").map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              className={cn(
                "flex items-center gap-2 whitespace-nowrap rounded-md px-2 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground",
                (pathname === href || (href !== "/" && pathname.startsWith(`${href}/`))) && "bg-muted font-medium text-foreground",
              )}
            >
              <Icon className="h-4 w-4" />
              {label}
            </Link>
          ))}
        </nav>
        <div className="flex flex-wrap items-center gap-3 px-2 pt-2 md:mt-auto md:flex-col md:flex-nowrap md:items-stretch md:gap-2 md:border-t md:border-border md:pt-3">
          <div className="flex w-28 rounded-md border border-border p-0.5 text-xs md:w-auto">
            {(["USD", "PLN"] as const).map((c) => (
              <button
                key={c}
                onClick={() => setCurrency(c)}
                className={cn("flex-1 rounded-sm py-1", currency === c ? "bg-muted font-medium" : "text-muted-foreground")}
              >
                {c}
              </button>
            ))}
          </div>
          <div className="truncate text-xs text-muted-foreground" title={user.email}>
            {user.email} · {user.role}
          </div>
          <button onClick={logout} className="flex items-center gap-2 text-xs text-muted-foreground hover:text-foreground">
            <LogOut className="h-3.5 w-3.5" /> Wyloguj
          </button>
        </div>
      </aside>
      <main className="dashboard-canvas min-w-0 flex-1 p-4 md:p-8">{children}</main>
    </div>
  );
}
