import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { useEffect } from "react";
import { useAuth } from "./auth/AuthProvider";
import { userManager } from "./auth/auth";
import { Loading } from "./components/ui";
import { Shell } from "./components/Shell";
import { ApiKeysPage } from "./pages/ApiKeys";
import { AskPage } from "./pages/Ask";
import { AuditPage } from "./pages/Audit";
import { CertifiedPage } from "./pages/Certified";
import { DeletionsPage } from "./pages/Deletions";
import { DocumentsPage } from "./pages/Documents";
import { GroupsPage } from "./pages/Groups";
import { Onboarding } from "./pages/Onboarding";
import { IngestionPage } from "./pages/Ingestion";
import { PeoplePage } from "./pages/People";
import { QualityPage } from "./pages/Quality";
import { SettingsPage } from "./pages/Settings";
import { SourcesPage } from "./pages/Sources";
import { UsagePage } from "./pages/Usage";
import { SearchPage } from "./pages/Search";
import { SignIn } from "./pages/SignIn";
import { WorkspaceProvider, useWorkspace } from "./workspace/WorkspaceContext";

function Callback() {
  const nav = useNavigate();
  const { setUser } = useAuth();
  useEffect(() => {
    let alive = true;
    userManager
      .signinRedirectCallback()
      .then((u) => {
        if (!alive) return;
        setUser(u);
        nav("/", { replace: true });
      })
      .catch(() => alive && nav("/?signin=failed", { replace: true }));
    return () => {
      alive = false;
    };
  }, [nav, setUser]);
  return <Loading label="Signing you in" />;
}

function WorkspaceRoutes() {
  const { current } = useWorkspace();
  // Keyed by workspace so a selected document or filter never carries over to another one.
  return (
    <Routes key={current.tenant_id}>
      <Route path="/ask/:conversationId?" element={<AskPage />} />
      <Route path="/documents" element={<DocumentsPage />} />
      <Route path="/search" element={<SearchPage />} />
      <Route path="/certified" element={<CertifiedPage />} />
      <Route path="/keys" element={<ApiKeysPage />} />
      <Route path="/ingestion" element={<IngestionPage />} />
      <Route path="/people" element={<PeoplePage />} />
      <Route path="/groups" element={<GroupsPage />} />
      <Route path="/audit" element={<AuditPage />} />
      <Route path="/deletions" element={<DeletionsPage />} />
      <Route path="/quality" element={<QualityPage />} />
      <Route path="/usage" element={<UsagePage />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route path="/sources" element={<SourcesPage />} />
      <Route path="*" element={<Navigate to="/documents" replace />} />
    </Routes>
  );
}

export function App() {
  const { user, loading } = useAuth();
  return (
    <Routes>
      <Route path="/auth/callback" element={<Callback />} />
      <Route
        path="*"
        element={
          loading ? (
            <Loading label="Checking your session" />
          ) : !user ? (
            <SignIn />
          ) : (
            <WorkspaceProvider none={<Onboarding />}>
              <Shell>
                <WorkspaceRoutes />
              </Shell>
            </WorkspaceProvider>
          )
        }
      />
    </Routes>
  );
}
