import { ShieldCheck } from "lucide-react";
import { useAuth } from "../auth/AuthProvider";
import { Banner, Button } from "../components/ui";

export function SignIn() {
  const { signIn } = useAuth();
  const failed = new URLSearchParams(window.location.search).get("signin") === "failed";
  return (
    <main className="signin">
      <div className="signin-card">
        <div className="brand brand-lg">
          <span className="brand-mark" aria-hidden="true" />
          Atlas Knowledge
        </div>
        <h1>Sign in to your workspace</h1>
        <p className="muted">
          Find answers in your company's documents, limited to what you're allowed to read.
        </p>
        {failed ? <Banner tone="danger">Sign-in didn't complete. Try again.</Banner> : null}
        <Button variant="primary" onClick={() => void signIn()} className="btn-block">
          Continue with single sign-on
        </Button>
        <p className="muted small signin-note">
          <ShieldCheck size={14} aria-hidden="true" /> Access is checked on the server for every request.
        </p>
      </div>
    </main>
  );
}
