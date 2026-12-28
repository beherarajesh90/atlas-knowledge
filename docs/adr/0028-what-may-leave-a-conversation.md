# 0028: Two things may leave a conversation, each by someone's choice

Status: accepted (version 0.5.3). The behaviour is described in `docs/design/0.5.3-feedback-loop.md`.

## Context

Conversations are private to their owner. Curators still need to learn which questions fail, or the same gaps and wrong answers stay.

## Decisions

A workspace can collect unanswered questions. It is off until an admin turns it on. The Ask page shows a notice, says in its request that it showed it, and the server keeps a question only then. Only a first question with no scope that ended in "I couldn't find that" is kept, with its embedding and the day. There is no user, conversation or time column to leak, and rows go after 90 days.

A thumbs down can share the question and answer. The box is unticked each time. The report is a copy with its own id and a date, and it holds a reference to the message only so that deleting the conversation removes it. Removing the rating or saving it without the box removes the copy.

A curator sees a shared answer only if they can read every document behind it, and a test case only if they can read every document it names. Deleting a document deletes the copies and cases that rest on it, in the delete route, because a soft delete fires no foreign key.

A case's documents are the ones it must cite and, for a case made from a report the curator could read, every document the report rests on, cited or not. A case with an expected phrase needs at least one. A passage a newer version no longer holds is not shown again. Removing a member, or making them an auditor, deletes the copies they shared, since they can no longer take them back.

Cases exported from a workspace run with the person's own access token. Only case ids, pass or fail, timing and token counts are uploaded to the Quality screen, which every curator can read without a document check.

## What is given up

- A question's wording can identify its author even without a name. The notice says so; nothing can fix it.
- A shared answer is often invisible to the curator who has to fix it, if it rests on documents they can't read.
- A case made from a gap disappears with the gap after 90 days unless the question was reworded.
- Turning collection off leaves what was already kept until it expires.
- An exported file can't be recalled.
