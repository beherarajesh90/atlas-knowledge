# 0035: Slack as a connector

Status: accepted (version 0.9.1).

## Context

The connector engine had one source, a folder. Search over chat was asked for, with the same promise that people find only what they may read.

## Decisions

Slack is read two ways into one shape: an export folder, which needs no account and is what the tests and the demo use, and the Web API with the token of an app the operator made for their own workspace. Teams needs a work Microsoft 365 tenant and isn't built.

A document is one channel on one day. A single message is too little to retrieve or cite, and a whole channel would change with every message. A thread stays on the day it started so a question and its answer are read together. Each message is a paragraph of its own.

The readers are the channel's members, for public channels too. Slack lets any member of a workspace open a public channel; Atlas is narrower.

A day that loses any text it had is replaced and the old document purged, before the new file is tried, so that a full workspace can't keep the old words. A new version would have kept the old file with the deleted words in it, and Slack requires deletion on request.

The token goes only to the maintenance service. The app's scopes only read, and it sees only channels it is invited to.

## What is given up

The whole history is read on each run, so a large workspace would hit rate limits; reading only what changed needs Slack's events API. Purging a day takes its certified answers and collection entries with it. A renamed channel or person replaces every document that names them. Attachments, reactions and direct messages are left out. Retrieval over the chat evaluation set hasn't been measured with the real embedder. The live reader has been tested against a stand-in for Slack; the release notes say whether it was run against a real workspace.
