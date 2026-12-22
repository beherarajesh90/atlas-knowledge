import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { Banner, Button, errorText } from "../components/ui";

export function Onboarding() {
  const qc = useQueryClient();
  const { signOut, user } = useAuth();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api<{ id: string }>("/workspaces", { method: "POST", body: { name }, noTenant: true }),
    onSuccess: async (ws) => {
      localStorage.setItem("atlas.workspace", ws.id);
      await qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) create.mutate();
  };
  return (
    <main className="signin">
      <form className="signin-card" onSubmit={submit}>
        <div className="brand brand-lg">
          <span className="brand-mark" aria-hidden="true" />
          Atlas Knowledge
        </div>
        <h1>You're not in a workspace yet</h1>
        <p className="muted">
          Ask an admin to invite <strong>{user?.profile.email ?? "your email"}</strong>, or create a workspace of
          your own. You'll be its admin.
        </p>
        <div className="field">
          <label htmlFor="ws-name">Workspace name</label>
          <input id="ws-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} autoComplete="organization" />
        </div>
        {create.isError ? <Banner tone="danger">{errorText(create.error)}</Banner> : null}
        <Button variant="primary" type="submit" busy={create.isPending} disabled={!name.trim()} className="btn-block">
          Create workspace
        </Button>
        <Button variant="ghost" onClick={() => void signOut()} className="btn-block">
          Sign out
        </Button>
      </form>
    </main>
  );
}
