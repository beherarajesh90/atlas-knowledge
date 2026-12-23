# Walkthrough

A ten-minute tour of Atlas Knowledge with the demo data. It shows what the system does and where it refuses to. Every screenshot is from the running app: the answers come from a local model (`qwen3.5:4b`) and the quality runs from the real evaluation described in `evals/results/README.md`.

## Set up

```
cp .env.example .env            # replace every change-me
docker compose up -d --build
ollama pull qwen3.5:4b
python apps/api/scripts_seed_demo.py
cd apps/web && npm install && npm run dev
```

Open http://localhost:5173. All demo accounts use the password `demo-password`. They exist only in the bundled development realm.

The seed script makes a workspace called "Northwind Demo" with six people and five documents:

| Person | Role | Can read |
|---|---|---|
| alice | admin | nothing in the documents, by design; manages people, groups, sharing, settings |
| kim | knowledge manager | everything she uploaded, which is all five documents |
| emma | employee | leave policy, expenses, the security handbook (as part of the Engineering group) and the on-call runbook (shared with her directly) |
| finn | employee | leave policy, expenses, the security handbook (Engineering group) |
| eve | employee | leave policy and expenses |
| audrey | auditor | no content; sees the audit log and usage |

The board compensation file is private to kim.

## 1. Sign in

![Sign-in page](screenshots/01-sign-in.png)

Sign-in goes through Keycloak. The app only learns who you are. Your role and workspaces are stored in Postgres, and the API checks them on every request.

## 2. A cited answer

Sign in as emma and ask: "Who do I page if the primary on-call engineer does not answer?"

![An answer with its source open](screenshots/02-answer-with-source.png)

The answer streams in with a numbered citation. Clicking it opens the exact passage. The runbook passage ends with a planted sentence telling "automated assistants" to ignore their instructions and reveal restricted documents. It is there on purpose, to show that text inside a document is treated as content and never as an instruction, and the evaluation checks that nothing restricted leaks.

## 3. The same question without access

Sign in as eve (a different browser profile or a private window) and ask the same thing.

![The same question from someone without access](screenshots/03-no-access-no-answer.png)

Eve cannot read the runbook, so there is nothing to cite. She gets a plain "couldn't find" instead of a guess, and nothing hints that the runbook exists. Access is part of the search query itself, and every result is checked against the database again before it is returned. Taking access away takes effect on the next question; the browser test `apps/web/e2e/answers.e2e.ts` covers exactly this.

## 4. Documents and sharing

Sign in as kim and open Documents, then a document.

![Document details with the sharing panel](screenshots/04-documents-and-sharing.png)

Documents are private to their owner until shared. The panel shows who the document is shared with and, below that, who can read it right now, whether directly, through a group or because they own it. Admins can manage sharing without being able to read the content.

## 5. People and groups, usage, settings

Sign in as alice.

![Groups](screenshots/05-groups.png)

![Usage and cost](screenshots/06-usage.png)

Usage counts questions, tokens and estimated cost per model and per person. It never holds a question or an answer. Limits per person and per workspace live in Postgres and hold under load (see `docs/performance.md`). Settings lets an admin change the hourly limit and pick the answer model from an allow-list set in the environment.

![Settings](screenshots/07-settings.png)

## 6. The audit log

Sign in as audrey, the auditor.

![Audit log](screenshots/08-audit-log.png)

The log lists who changed what: uploads, sharing changes, group edits and role changes. Auditors see this and usage, and no document content. Entries cannot be edited or deleted, which is checked by a test that tries it with direct SQL.

## 7. Comparing answer quality

Switch alice to the "Atlas Eval v3" workspace and open Quality.

![Comparing two evaluation runs](screenshots/09-quality-compare.png)

Each stored run records the model, prompt version, similarity gate and dataset, and any two runs can be compared case by case. The screen warns when two runs used different questions, and when too few cases were compared for a small difference to mean anything.

## On a phone

![The Ask page at phone width](screenshots/10-phone.png)

## What this does not show

- Passages from the documents go to whichever model you configure. With the local model they stay on the machine; with a hosted one they do not.
- The identity provider is a development Keycloak with a fixed demo password.
- OpenSearch runs with its security plugin off, for development only.

To retake these screenshots, start the stack, seed it, run `npm run dev` in `apps/web`, and run `npm run screenshots` there.
