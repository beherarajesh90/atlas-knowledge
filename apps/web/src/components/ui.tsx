import { AlertTriangle, Inbox, Lock, RefreshCw } from "lucide-react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { ApiError } from "../api/client";
import type { Role } from "../api/types";

export const ROLE_LABEL: Record<Role, string> = {
  admin: "Admin",
  knowledge_manager: "Knowledge manager",
  employee: "Employee",
  auditor: "Auditor",
};

export const ROLE_HELP: Record<Role, string> = {
  admin: "Manages people, groups and access. Cannot read documents unless shared with them.",
  knowledge_manager: "Registers documents and decides who can read them.",
  employee: "Reads documents shared with them.",
  auditor: "Reads the audit log and document metadata. Never reads document content.",
};

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  busy?: boolean;
};

export function Button({ variant = "secondary", busy, children, disabled, className = "", ...rest }: ButtonProps) {
  return (
    <button
      type="button"
      {...rest}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`btn btn-${variant} ${className}`}
    >
      {busy ? <span className="spinner" aria-hidden="true" /> : null}
      {children}
    </button>
  );
}

export function Badge({ tone = "neutral", children, title }: { tone?: "neutral" | "accent" | "warning" | "danger" | "success"; children: ReactNode; title?: string }) {
  return <span className={`badge badge-${tone}`} title={title}>{children}</span>;
}

export function PageHeader({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {description ? <p className="muted">{description}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="center-note" role="status">
      <span className="spinner spinner-lg" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function SkeletonRows({ rows = 5, cols = 4 }: { rows?: number; cols?: number }) {
  return (
    <div role="status" aria-label="Loading" className="skeleton-table">
      {Array.from({ length: rows }, (_, r) => (
        <div className="skeleton-row" key={r}>
          {Array.from({ length: cols }, (_, c) => (
            <span className="skeleton" key={c} style={{ width: `${55 + ((r * 7 + c * 13) % 40)}%` }} />
          ))}
        </div>
      ))}
    </div>
  );
}

export function EmptyState({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <Inbox size={20} aria-hidden="true" />
      <h2>{title}</h2>
      {children ? <p className="muted">{children}</p> : null}
      {action}
    </div>
  );
}

export function PermissionDenied({ what }: { what: string }) {
  return (
    <div className="empty" role="alert">
      <Lock size={20} aria-hidden="true" />
      <h2>You don't have access to {what}</h2>
      <p className="muted">Your role in this workspace doesn't include it. Ask a workspace admin if you think that's a mistake.</p>
    </div>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const e = error instanceof ApiError ? error : null;
  if (e?.status === 403) return <PermissionDenied what="this page" />;
  return (
    <div className="empty" role="alert">
      <AlertTriangle size={20} aria-hidden="true" />
      <h2>Something went wrong</h2>
      <p className="muted">{e?.message ?? "An unexpected error occurred."}</p>
      {e?.requestId ? <p className="muted small">Reference: <code>{e.requestId}</code></p> : null}
      {retry ? (
        <Button onClick={retry}>
          <RefreshCw size={14} aria-hidden="true" /> Try again
        </Button>
      ) : null}
    </div>
  );
}

export function Banner({ tone = "info", children }: { tone?: "info" | "warning" | "danger" | "success"; children: ReactNode }) {
  return (
    <div className={`banner banner-${tone}`} role={tone === "danger" ? "alert" : "status"}>
      {children}
    </div>
  );
}

export function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.requestId ? `${err.message} (ref ${err.requestId})` : err.message;
  return "An unexpected error occurred.";
}
