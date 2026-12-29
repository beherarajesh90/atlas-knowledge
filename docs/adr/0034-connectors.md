# 0034: Connectors, starting with a folder

Status: accepted (version 0.9.0).

## Context

Every document was uploaded by hand. The specification asks for connectors that bring content in with its permissions. SharePoint and Drive need accounts this project doesn't have to build and test against.

## Decisions

A source gives items with an id, a title, content, a change marker and the addresses that may read them. One engine does the rest, so another kind of source only has to list items. The first kind reads a directory with a marker file and a permissions file.

Which directory feeds which workspace is the operator's configuration. No request or screen accepts a path.

Permissions are mirrored and never widened. A person is matched by an e-mail address the identity provider has verified, kept apart from the profile address. An unknown address, or one that two members share, gets nothing, and there is no way to say "everyone". The admin a synced document is filed under gets no access by owning it.

Losing access doesn't wait for anything. Each run takes access away first, before it reads any file, so an import that is slow or fails can't hold it up. An item that disappears loses its readers on the same run. Deleting it can wait: when more than a fifth of a source is gone, an admin confirms, and the confirmation names exactly the items that were shown.

Gaining access does wait. New readers are added only when the file Atlas serves is the one the source has now, because the change that opens a file to more people is often the change that took something out of it. For the same reason, certified answers, reports and test cases saved from an earlier version of a file are removed when someone new gets it.

A source that can't be listed or understood changes nothing. An unknown or repeated key in the permissions file is an error, because a misspelt "paths" would open restricted files to the default readers. An entry that matches nothing in the folder, from a typo or a renamed folder, might have been a restriction, so until it is fixed nothing is brought in and nobody gains access. Removals still happen.

A file and the permissions it was listed with are read together: if either changes while the file is being read, it is left for the next run.

The sync runs in the maintenance service, which already owns deletion and the index outbox, as a task of its own so that a hung share doesn't stop either. The design said the worker.

A synced document's permissions come from the identity provider's verified address, so an API key of someone who reads any stops when they haven't signed in for 24 hours, as keys do for provider groups.

## What is given up

While a source is failing, its documents keep the access they last had. The fifth is counted per run, so files removed a few at a time are deleted without asking. Sources run one after another, so a slow one delays the changes of the next. A file whose processing failed stays on its old text for the readers it had until someone presses "Check now" or changes it. Changes are found by size and modification time, so an edit that keeps both is missed. A file that returns to content it had before becomes a new document, because a document can't hold the same content twice. The path of a deleted item is kept so that it isn't imported again. Only the folder source exists.
