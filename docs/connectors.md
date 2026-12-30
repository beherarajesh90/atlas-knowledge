# Connectors

A connector keeps a workspace's documents in step with a source: a folder on the server, a Slack export, or a Slack workspace.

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

## Slack

Chat becomes one document per channel per day, with times in UTC and each thread under the message that started it. The readers are the channel's members, matched by e-mail like anyone else. Bots and deactivated accounts get nothing, direct messages are never read, and attached files are left out.

### Try it with the sample export

The repository has an invented export in `infra/demo/sources/slack-export` whose members are the demo accounts. Add this source the same way as the folder above:

```
{"name":"chat-sample","kind":"slack_export","path":"/sources/slack-export","workspace":"<workspace id>"}
```

A real export works the same: unzip it into the sources directory. A standard export holds public channels only. To update it, unzip the new export beside the old folder, then remove the old one and rename the new one into its place. Unzipping over the old folder leaves behind the files of days Slack no longer has, and a folder that is still being unzipped can be read as channels with no messages.

### Read your own workspace

1. At https://api.slack.com/apps choose "Create New App", "From a manifest", and paste this:

```json
{
  "display_information": { "name": "Atlas Knowledge" },
  "features": { "bot_user": { "display_name": "atlas", "always_online": false } },
  "oauth_config": { "scopes": { "bot": ["channels:read", "channels:history", "groups:read", "groups:history", "users:read", "users:read.email"] } },
  "settings": { "org_deploy_enabled": false, "socket_mode_enabled": false, "token_rotation_enabled": false }
}
```

2. Install it, copy the bot token (it starts with `xoxb-`) into `.env` as `ATLAS_SLACK_TOKEN`, and leave public distribution off.
3. Type `/invite @atlas` in each channel to include. It reads no others.
4. Add `{"name":"slack","kind":"slack","workspace":"<workspace id>"}` to `ATLAS_CONNECTORS` and run `docker compose up -d maintenance api`.

A person reads a channel in Atlas when the e-mail of their Slack account matches the verified e-mail of their Atlas account.

### What to expect

The whole history of each included channel is read on every run, which suits a small workspace. New messages add a version to that day's document. When a message is edited or deleted, the day's document is replaced and the old one purged, so certified answers and collection entries made from it go with it. Messages Slack no longer shows, such as those past a free plan's history limit, count as removed. Leaving a channel, or removing the app from it, ends access on the next run.

### Before connecting a real workspace

Slack's [developer policy](https://docs.slack.dev/developer-policy/) forbids training a model on Slack data and sharing it with third parties, asks for strong encryption at rest and a published privacy policy, and requires deletion on request. It doesn't say whether sending passages to a hosted language model is sharing. Atlas trains nothing. Use the local model, or get that question answered first, and turn on storage encryption (`ATLAS_STORAGE_ENCRYPTION_KEY`), which covers files but not the database.
