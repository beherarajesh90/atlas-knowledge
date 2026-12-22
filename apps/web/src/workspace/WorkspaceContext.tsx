import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, setActiveTenant } from "../api/client";
import type { Me, Membership, Role } from "../api/types";
import { ErrorState, Loading } from "../components/ui";

interface WorkspaceState {
  me: Me;
  current: Membership;
  role: Role;
  switchTo: (tenantId: string) => void;
  refreshMe: () => Promise<void>;
}

const Ctx = createContext<WorkspaceState | null>(null);
const KEY = "atlas.workspace";

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/me", { noTenant: true }) });
}

/** Provides the signed-in user's current workspace. Renders `none` when they have no workspace. */
export function WorkspaceProvider({ children, none }: { children: ReactNode; none: ReactNode }) {
  const qc = useQueryClient();
  const meQuery = useMe();
  const [chosen, setChosen] = useState<string | null>(() => localStorage.getItem(KEY));

  const memberships = meQuery.data?.memberships ?? [];
  const current = memberships.find((m) => m.tenant_id === chosen) ?? memberships[0] ?? null;

  useEffect(() => {
    setActiveTenant(current?.tenant_id ?? null);
  }, [current?.tenant_id]);

  const switchTo = useCallback(
    (tenantId: string) => {
      localStorage.setItem(KEY, tenantId);
      setActiveTenant(tenantId);
      setChosen(tenantId);
      // Everything cached belongs to the previous workspace.
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
    },
    [qc],
  );
  const refreshMe = useCallback(async () => {
    await qc.invalidateQueries({ queryKey: ["me"] });
  }, [qc]);

  const value = useMemo(
    () =>
      meQuery.data && current
        ? { me: meQuery.data, current, role: current.role, switchTo, refreshMe }
        : null,
    [meQuery.data, current, switchTo, refreshMe],
  );

  if (meQuery.isPending) return <Loading label="Loading your workspaces" />;
  if (meQuery.isError) return <ErrorState error={meQuery.error} retry={() => void meQuery.refetch()} />;
  if (!value) return <>{none}</>;
  // The tenant header must be set before any child query runs.
  setActiveTenant(current!.tenant_id);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useWorkspace(): WorkspaceState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useWorkspace outside WorkspaceProvider");
  return v;
}
