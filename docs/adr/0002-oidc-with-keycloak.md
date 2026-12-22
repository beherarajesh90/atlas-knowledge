# ADR 0002: OIDC login through a bundled Keycloak

Status: accepted (2026-12-22)

The spec lists SSO as post-MVP but the MVP still needs authentication. Hand-rolled passwords would be throwaway work and a weaker enterprise story.

Decision: authenticate with OIDC. Keycloak runs in Compose with a seeded demo realm. The API validates short-lived JWTs against the issuer's JWKS, maps the subject to a user row, and checks tenant membership in Postgres on every request. The active tenant is an explicit per-request choice and is never inferred from the token alone. SAML and SCIM stay post-MVP.

Consequences: MFA and user lifecycle live in the IdP. The realm export is checked in with no real credentials. Any OIDC provider can replace Keycloak by configuration.
