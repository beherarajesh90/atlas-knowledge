# Connectors

A connector keeps a workspace's documents in step with a source. Version 0.9.0 has one kind, a folder on the server.

## Set up the demo folder

1. Start the stack and seed the demo (`python apps/api/scripts_seed_demo.py`).
2. Sign in as alice, open Sources and copy the workspace id.
3. Add this to `.env` with that id, then run `docker compose up -d maintenance api`:

```
ATLAS_CONNECTORS='[{"name":"handbook","path":"/sources/handbook","workspace":"<workspace id>"}]'
```

The files appear within a few minutes, or at once if you press "Check now".

## A folder of your own

Point `ATLAS_SOURCES_DIR` at a directory on the server. Each source is a folder inside it with two files of its own:

`.atlas-source` is an empty marker. Without it nothing happens, so a drive that failed to mount is not mistaken for a folder someone emptied.

`permissions.json` says who may read what:

```json
{"readers": ["all-staff@example.com"], "paths": {"finance/": ["kim@example.com"], "finance/open.md": ["emma@example.com"]}}
```

The most specific entry wins and replaces what is above it: the file's own, then its nearest folder, then `readers`. With no entry nobody can read the file. Write paths as they are in the folder, with the same capitals, and end a folder's with `/`. If an entry matches nothing, the source shows an error, and until you fix or remove it nothing new comes in and nobody gains access. Addresses are matched with the verified e-mail address of a workspace member, so a person has to have signed in once.

## What to expect

Added and changed files are read like uploads. Taking someone off a file works on the next run. Adding someone to a file that also changed waits until the new text is processed. A file that disappears stops being readable at once and is deleted on the same run; if more than a fifth of a source disappears together, deletion waits for an admin to confirm it. If processing a file fails, the Sources page says why, and "Check now" tries it again. A legal hold stops deletion. Symbolic links and hidden files are left out. Sharing, owner and versions of a synced document can't be changed in Atlas, but an admin can delete one, and it then stays out.

One source's folder can't be inside another's. If the folder or its permissions file can't be read, nothing is changed, and documents keep the access they last had until it is fixed. A source removed from the configuration loses all its readers until it comes back.
