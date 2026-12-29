# 0029: API keys that reach only a read-only MCP endpoint

Status: accepted (version 0.6.0). The behaviour is described in `docs/design/0.6.0-integration-and-cost.md`.

## Context

People want their own tools to look things up in the documents they can already read. A browser sign-in token lasts minutes and can do everything the person can.

## Decisions

A workspace can allow API keys; it is off until an admin turns it on. A key belongs to one person in one workspace, lasts at most 90 days, is shown once and is kept only as a SHA-256 hash. It has 256 random bits, so a fast hash is enough.

A key works on `POST /mcp` and on no other route. The tools there search, read passages and list titles, and each call runs under the holder's identity with the same permission checks as the app. Every refusal of a key looks the same. Calls are counted per person, 600 an hour, and audited with ids and no text.

The endpoint speaks Streamable HTTP, revision 2025-06-18, without sessions or streaming, and is written here without a library: four methods don't justify a dependency in the authentication path.

The database can't show a key row before the workspace is known, so one function looks up the hash and returns ids. Everything else is checked afterwards under row-level security.

## What is given up

- A static bearer key is easier to leak than a short token, and OAuth, which the protocol also describes, isn't built.
- Text a tool reads has left Atlas. Revoking the key or the person's access doesn't bring it back.
- Document content can carry instructions aimed at the tool's model. The replies say the text is content; Atlas can't make the tool obey that.
