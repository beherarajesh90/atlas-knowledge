import { FolderSync, BadgeCheck, KeyRound, BarChart3, Cog, FileText, ListChecks, LogOut, MessageSquare, Search, Settings, ShieldCheck, Trash2, UserRound, Users } from "lucide-react";
import type { ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useWorkspace } from "../workspace/WorkspaceContext";
import { ROLE_LABEL } from "./ui";

export function Shell({ children }: { children: ReactNode }) {
  const { me, current, role, switchTo } = useWorkspace();
  const { signOut } = useAuth();
  const nav = [
    { to: "/ask", label: "Ask", icon: MessageSquare, show: role !== "auditor" },
    { to: "/documents", label: "Documents", icon: FileText, show: true },
    { to: "/search", label: "Search", icon: Search, show: role !== "auditor" },
    { to: "/certified", label: "Certified", icon: BadgeCheck, show: role === "admin" || role === "knowledge_manager" },
    { to: "/keys", label: "API keys", icon: KeyRound, show: role !== "auditor" },
    { to: "/ingestion", label: "Processing", icon: Cog, show: role === "admin" || role === "knowledge_manager" },
    { to: "/people", label: "People", icon: UserRound, show: role === "admin" },
    { to: "/groups", label: "Groups", icon: Users, show: role === "admin" || role === "knowledge_manager" },
    { to: "/audit", label: "Audit log", icon: ListChecks, show: role === "admin" || role === "auditor" },
    { to: "/deletions", label: "Deletion", icon: Trash2, show: role === "admin" || role === "auditor" },
    { to: "/quality", label: "Quality", icon: ShieldCheck, show: role === "admin" || role === "knowledge_manager" },
    { to: "/usage", label: "Usage", icon: BarChart3, show: role === "admin" || role === "auditor" },
    { to: "/sources", label: "Sources", icon: FolderSync, show: role === "admin" },
    { to: "/settings", label: "Settings", icon: Settings, show: role === "admin" },
  ].filter((n) => n.show);

  return (
    <div className="shell">
      <a className="skip-link" href="#main">Skip to content</a>
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          Atlas
        </div>
        <div className="field ws-switch">
          <label htmlFor="ws-select">Workspace</label>
          {me.memberships.length > 1 ? (
            <select id="ws-select" value={current.tenant_id} onChange={(e) => switchTo(e.target.value)}>
              {me.memberships.map((m) => (
                <option key={m.tenant_id} value={m.tenant_id}>{m.name}</option>
              ))}
            </select>
          ) : (
            <div className="ws-single">{current.name}</div>
          )}
        </div>
        <nav aria-label="Main">
          <ul className="nav">
            {nav.map(({ to, label, icon: Icon }) => (
              <li key={to}>
                <NavLink to={to} className={({ isActive }) => `nav-link${isActive ? " active" : ""}`}>
                  <Icon size={16} aria-hidden="true" />
                  {label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <div className="sidebar-foot">
          <div className="who">
            <span className="who-email" title={me.email}>{me.email}</span>
            <span className="muted small">{ROLE_LABEL[role]}</span>
          </div>
          <button className="icon-btn" onClick={() => void signOut()} aria-label="Sign out" title="Sign out">
            <LogOut size={16} aria-hidden="true" />
          </button>
        </div>
      </aside>
      <main id="main" className="main" tabIndex={-1}>{children}</main>
    </div>
  );
}
