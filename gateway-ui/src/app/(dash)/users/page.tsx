"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { PageHeader } from "@/components/stat";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/input";
import { api, type User } from "@/lib/api";

export default function UsersPage() {
  const { user: currentUser } = useSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<"admin" | "user">("user");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!currentUser || currentUser.role !== "admin") {
    return <p className="text-sm text-destructive">Ta strona wymaga roli administratora.</p>;
  }

  async function createUser(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const created = await api<User>("/api/auth/users", {
        method: "POST",
        json: { email, password, role },
      });
      setPassword("");
      setMessage(`Utworzono konto ${created.email} (${created.role}).`);
    } catch (err) {
      setMessage((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Użytkownicy"
        description="Twórz konta z rolą użytkownika lub administratora. Hasło wpisz tutaj; nie wysyłaj go przez czat."
      />
      <Card className="max-w-xl">
        <CardHeader>
          <CardTitle>Utwórz konto</CardTitle>
          <CardDescription>Hasło musi mieć co najmniej 12 znaków i zostanie zapisane wyłącznie jako hash.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={createUser} className="flex flex-col gap-4">
            <Field label="E-mail">
              <Input
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field label="Nowe hasło" hint="Użyj świeżego, unikalnego hasła">
              <Input
                type="password"
                autoComplete="new-password"
                minLength={12}
                maxLength={128}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            <Field label="Rola">
              <Select value={role} onChange={(e) => setRole(e.target.value as "admin" | "user")}>
                <option value="admin">Administrator</option>
                <option value="user">Użytkownik</option>
              </Select>
            </Field>
            <Button type="submit" disabled={busy}>
              {busy ? "Tworzenie…" : "Utwórz konto"}
            </Button>
            {message && <p role="status" className="text-sm text-muted-foreground">{message}</p>}
          </form>
        </CardContent>
      </Card>
    </>
  );
}
