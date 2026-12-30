# Security policy

Atlas Knowledge is a portfolio and learning project. It has not been audited and is not meant to hold real company data as shipped. `docs/security/threat-model.md` lists what is protected, how it was tested and what is not built.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability reporting on this repository (the "Security" tab, then "Report a vulnerability"). Include what you did, what you expected and what happened, and the commit you tested.

I will reply as soon as I can; there is no service level, because this is a personal project. Fixes go in with a test that reproduces the problem.

## Supported versions

Only the latest release and `main`.

## Known limits

The development stack runs Keycloak in dev mode with a fixed demo password and a search engine without TLS (and OpenSearch, if chosen, without its security plugin), and binds everything to 127.0.0.1. Do not expose it to a network as it is. For a server, use the setup in `docs/deployment.md`.
