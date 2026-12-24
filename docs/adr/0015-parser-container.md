# 0015: Reading files in a separate container

Status: accepted (version 0.2.0)

## Context

Parsing is where an uploaded file meets a large amount of third-party code. A crafted file can use a lot of memory or time, and a flaw in a parser could run the attacker's code. The worker holds database credentials, object storage keys and the model key, so a compromised parser inside the worker would reach all of them.

## Decision

The worker sends the bytes to a `parser` service and gets sections back. The service is a small HTTP server that parses each file in its own short-lived subprocess, with limits set before any parsing library is imported: 1 GB of address space, 20 CPU seconds, no core files and no file writes. The server kills the process after 25 seconds of wall time. Nothing carries over from one file to the next, so one workspace's file never sits in a long-lived process beside another's. A thread would not do, because a CPU-bound parser cannot be stopped from inside its own process.

The container runs on an internal Compose network shared only with the worker. It has no route to the internet, no database, search or storage, no secrets in its environment, a read-only file system with a small temporary directory, no capabilities, no privilege escalation, and limits on processes, memory and CPU. A CI step checks each of these against the running stack, and checks that the API cannot reach the parser.

Errors keep their meaning across the boundary. A file the parser rejects comes back as the same code and message and is never retried. A parser that cannot be reached is an infrastructure failure and is retried like one. A file that times out or crashes the parser is retried twice and then fails with `parser_failed`.

`ATLAS_PARSER_MODE` is `service` in Compose and `inprocess` in unit tests and plain development. Both modes run the same parsing code.

## What this does not cover

The parser image is the application code plus the parsing and recognition libraries, so it also carries code it never runs (the web framework, the database driver). The API process still does two small things with untrusted bytes: structural type checks (is this a zip with the right part) and reading the first 64 KB of a fetched page for its title. A kernel-level sandbox such as gVisor or seccomp profiles is not set up, so a flaw that escapes the subprocess lands in a container with no network and nothing to steal, and not in a hardened one. The in-process mode is not a sandbox and is not used in the Compose stack.
