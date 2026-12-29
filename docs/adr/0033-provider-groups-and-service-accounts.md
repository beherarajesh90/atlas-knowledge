# 0033: Groups from the sign-in provider, service accounts and sign-up

Status: accepted (version 0.8.0).

## Context

Groups were filled by hand, so someone who moved teams kept the old access until an admin noticed. A program that used the MCP endpoint had to borrow a person's key. Only the demo accounts could sign in.

## Decisions

An admin can link an Atlas group to a group name at the identity provider. When a token carrying a `groups` claim arrives, and it is newer than the last one used for that person, their membership of every linked group is set to match it, in every workspace they belong to. Linking and unlinking both empty the group, so neither step can give or restore access the provider didn't: keeping members on unlink would have let the key of someone who had left work again. Keys already stopped for want of a sign-in are revoked when a linked group is unlinked or deleted. The bundled realm sends full paths, so a nested group can't pass for a top-level one. The operator can limit which workspaces may link groups. A linked group can't be edited by hand.

A token without the claim changes nothing, because a provider may leave it out for reasons that have nothing to do with membership. Keycloak leaves it out for someone in no groups, which would have let a person removed from their last group keep their access. The realm therefore also sends `groups_listed: true`, and with that marker a missing claim means an empty one. A provider that behaves the same way needs the same marker.

API keys carry no token. A key belonging to someone in a linked group stops working if no token of theirs has been used for 24 hours.

A service account is a user with no way to sign in: its subject is refused if a token ever claims it. It is a member with the employee role that can't be changed, it can't be put in a group, and only an admin makes its keys.

Sign-up is a switch on the bundled Keycloak, off by default, and Keycloak now keeps its data in a volume. A person can be an admin of at most ten workspaces (`ATLAS_MAX_WORKSPACES_PER_PERSON`).

## What is given up

A change at the provider takes effect at the person's next token, a few minutes with the bundled realm. Someone who never signs in again keeps their recorded memberships; they can't use them without a token, and their keys stop after a day. A provider that stops listing groups because there are too many (Microsoft Entra does past a limit) leaves memberships as they were. SCIM isn't built.

The development realm sends no e-mail, so a self-registered address is never verified and an invitation doesn't attach to it. An operator marks the address verified in Keycloak, or configures e-mail there.
