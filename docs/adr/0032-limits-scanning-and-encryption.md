# 0032: Upload limits, personal data hints, scanning and encrypted files

Status: accepted (version 0.7.1).

## Context

A workspace could store any amount, a file went to the parser without a malware check, and the file store held originals in the clear.

## Decisions

Limits are on documents and on uploaded bytes, counting every version and anything deleted but not yet purged. The count is taken after the new rows are written, under a lock per workspace, so two uploads can't both take the last place. They are workspace settings an admin can change, like the question limits.

Personal data hints are regular expressions for e-mail addresses, phone numbers, card numbers with a checksum and IBANs. Only people who manage a document see the counts, and nothing is blocked. A blocking rule built on patterns would refuse ordinary files and still miss real ones.

ClamAV is spoken to over its own protocol, so there is no new dependency. A rejected file never reaches the parser and can't be downloaded or searched. If it had passed an earlier reading, the document stops having a current version; the file and its passages are kept, so a legal hold isn't broken. If the scanner can't be reached the file waits, and waiting doesn't use up its attempts.

Files are encrypted with AES-256-GCM in the storage layer. The object's name is authenticated with the content, so one sealed file can't be swapped for another, and the database records which versions were sealed, so a plain file in their place is refused. A check value in the store stops a server with the wrong key, or with only old ones, from writing more; files already queued wait. `cryptography` was already installed for token checks.

CI audits the locked Python and web dependencies, build tools included, and fails on a finding that isn't on a dated ignore list. It runs when something is pushed, so a new advisory shows at the next push. The container images install with the lock file as a constraint, so they hold the versions that were audited.

## What is given up

The database and the search index hold the same text and rely on disk encryption. Turning encryption on doesn't rewrite files already stored, and they stay readable as they are. Losing the key loses the files. Deleting the check value (`_atlas/key-check`) is how encryption is turned off again, and files sealed earlier then need the key listed as an old one.

The scanner client has been tested against a stand-in that speaks the protocol, not against a running ClamAV. Scanning happens when a file is processed, so a file already stored isn't rescanned when signatures are updated.
