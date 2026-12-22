import { Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { useEffect } from "react";
import { useAuth } from "./auth/AuthProvider";
import { userManager } from "./auth/auth";
import { Loading } from "./components/ui";
import { Shell } from "./components/Shell";
import { AuditPage } from "./pages/Audit";
import { DocumentsPage } from "./pages/Documents";
import { GroupsPage } from "./pages/Groups";
import { Onboarding } from "./pages/Onboarding";
import { PeoplePage } from "./pages/People";
import { SignIn } from "./pages/SignIn";
import { WorkspaceProvider } from "./workspace/WorkspaceContext";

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
                <Routes>
                  <Route path="/documents" element={<DocumentsPage />} />
                  <Route path="/people" element={<PeoplePage />} />
                  <Route path="/groups" element={<GroupsPage />} />
                  <Route path="/audit" element={<AuditPage />} />
                  <Route path="*" element={<Navigate to="/documents" replace />} />
                </Routes>
              </Shell>
            </WorkspaceProvider>
          )
        }
      />
    </Routes>
  );
}
