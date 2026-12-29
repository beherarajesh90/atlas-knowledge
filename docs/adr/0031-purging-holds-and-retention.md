# 0031: Deletion is finished by a background purge, checked afterwards

Status: accepted (version 0.7.0).

## Context

Deleting a document hid it and removed its index entries. Its stored files, its title and filename, and saved text taken from it stayed. A company asked to delete something needs more than that, and also needs to be able to stop deletion when a legal dispute starts.

## Decisions

Deleting stays reversible in the database for a waiting time (7 days, a workspace setting), and the owner or an admin can ask for the purge at once. The maintenance service does the work, so one slow or failing store can't leave a request half done. Every step removes whatever is still there, so a purge that stopped is finished by running it again. Afterwards it looks the document up by id in the search index, object storage and the database, and writes a record admins and auditors can read. A failed check is retried after ten minutes.

Saved answers that used the document are replaced with a removal note, in everyone's conversations. The service runs under the same row-level security as the API and can't open a conversation, so two database functions do this, and each refuses on its own when the document isn't deleted or a hold is in place.

What people typed themselves (questions, comments, conversation names) isn't removed by a purge. Workspace retention removes conversations nobody has used for a set number of days, and it is off until an admin sets it.

A legal hold on a document blocks deleting it, giving it a new version, reprocessing and purging it. A hold on the workspace does that for every document and also stops retention and people deleting their own conversations; new documents can still be added, since they replace nothing. A file already queued when a hold arrives waits if processing it would replace passages. A document with a file still being processed can't be put on hold.\n\nEverything that destroys takes a shared lock for the workspace first, and saving the settings takes it exclusively, so a hold is either seen by a purge or waits for it to finish.\n\nPurging a document that had replaced an older one also withdraws answers certified from the older one before the deletion. The link that marked them out of date goes with the purge, and without this they would be served again as verified.

Each purge is noted in a ledger on its own volume, which backups leave out. After restoring a backup, `python -m atlas.purge_replay` marks every document in it to be purged again, including ones the database already counts as purged, because restoring only the file store brings their files back.

From this version the audit log records no filenames, and only the host of a web address. Older entries keep what they had, because the log is append-only.

## What is given up

"Purged" means no part of Atlas can find the text. The bytes leave the disk when each store gets round to it: Postgres when it vacuums, SeaweedFS when a volume is mostly garbage, the search engine when it merges segments. Disk encryption has to cover that gap. Backups keep the document until they expire. An index built for the engine not in use keeps it until it is rebuilt. Losing the ledger volume means a restore can't be replayed. Holds aren't in the ledger, so ones placed after a backup have to be put back by hand before the maintenance service starts.
