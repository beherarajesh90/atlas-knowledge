import { UserManager, WebStorageStateStore, type User } from "oidc-client-ts";

const authority = import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8081/realms/atlas";
const clientId = import.meta.env.VITE_OIDC_CLIENT_ID ?? "atlas-web";

// Tokens stay in sessionStorage: they end with the tab and are not shared across tabs.
export const userManager = new UserManager({
  authority,
  client_id: clientId,
  redirect_uri: `${window.location.origin}/auth/callback`,
  post_logout_redirect_uri: window.location.origin,
  response_type: "code", // authorization code with PKCE (S256)
  scope: "openid profile email",
  automaticSilentRenew: true,
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
});

export async function getAccessToken(): Promise<string | null> {
  const user = await userManager.getUser();
  return user && !user.expired ? user.access_token : null;
}

export async function signOutLocal(): Promise<void> {
  await userManager.removeUser();
  window.dispatchEvent(new Event("atlas:signed-out"));
}

export type { User };
