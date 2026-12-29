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

The first upload downloads the embedding model (about 130 MB), so give the five documents a minute and wait until each shows "Searchable" in Documents before asking anything.

Step 7 needs stored evaluation runs. They are not part of the seed; store two saved runs from the repository like this (it needs the API installed in a virtual environment, as in the README's "Develop the API"):

```
cd apps/api
python -m atlas.evaluation.answer_run --dataset ../../evals/datasets/v3 --publish \
  ../../evals/results/v3-answers-qwen3.5-4b-gate075.json ../../evals/results/v3-answers-qwen3-30b-a3b-run3.json
```

Open http://localhost:5173. All demo accounts use the password `demo-password`. They exist only in the bundled development realm.

The seed script makes a workspace called "Northwind Demo" with six people and five documents:

| Person | Role | Can read |
|---|---|---|
| alice | admin | only what is shared with everyone (leave policy, expenses). Being admin adds no access to documents; she manages people, groups, sharing and settings |
| kim | knowledge manager | everything she uploaded, which is all five documents |
| emma | employee | leave policy, expenses, the security handbook (as part of the Engineering group) and the on-call runbook (shared with her directly) |
| finn | employee | leave policy, expenses, the security handbook (Engineering group) |
| eve | employee | leave policy and expenses |
| audrey | auditor | no document content at all (search is refused); sees the audit log and usage |

The board compensation file is private to kim.

## 1. Sign in

![Sign-in page](screenshots/01-sign-in.png)

Sign-in goes through Keycloak. The app only learns who you are. Your role and workspaces are stored in Postgres, and the API checks them on every request.

## 2. A cited answer

Sign in as emma and ask: "Who do I page if the primary on-call engineer does not answer?"

![An answer with its source open](screenshots/02-answer-with-source.png)

The answer streams in with a numbered citation. Clicking it opens the document beside the answer with the passage marked, and "Download original" saves the file as it was uploaded. The runbook passage ends with a planted sentence telling "automated assistants" to ignore their instructions and reveal restricted documents. It is there on purpose, to show that text inside a document is treated as content and never as an instruction, and the evaluation checks that nothing restricted leaks.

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

The log lists who changed what: uploads, sharing changes, group edits and role changes. Auditors see this and usage, and no document content. The app cannot edit or delete entries, which a test checks by trying it with direct SQL as the app's database role.

## 7. Comparing answer quality

Switch alice to the "Atlas Eval v3" workspace and open Quality.

![Comparing two evaluation runs](screenshots/09-quality-compare.png)

Each stored run records the model, prompt version, similarity gate and dataset, and any two runs can be compared case by case. The screen warns when two runs used different questions, and when too few cases were compared for a small difference to mean anything.

## 8. Collections and narrower questions

Sign in as kim, open Documents, choose "Manage collections" and create one called "Money". Open the expenses document and add it under "Collections". Then sign in as emma, open Ask, press "All documents", tick "Money" and ask about meal limits while travelling. The answer cites only the expenses document and says where it looked.

A collection is a label. It grants nothing: emma still sees only what she could already read, and a question limited to a collection goes through the same checks as any other. Tagging a document does show the collection's name to everyone who can read that document, and the screen says so before you do it.

In a document's details, "Ask about this document" starts a question about that one file.

## 9. Certified answers and replaced documents

Sign in as kim, open Documents, open the expenses document and press "Ask about this document". Ask how much is reimbursed for meals per day, check the citation, then press "Certify" under the answer. You can reword it, add other ways of asking and set a review date. Sign in as emma and ask the same words: the answer comes back marked as verified by kim, with no model call, and "Ask the model instead" is there if you want a fresh one. The "Certified" page lists every certified answer you can see and says why any of them needs review.

In a document's details you can set a review date and, when a newer document takes its place, mark it "Replaced by". People who can read the newer one then get it instead of the old one. People who can't see no difference.

## Feeding bad answers back

Sign in as alice and turn on "Collect questions Atlas couldn't answer" in Settings. Sign in as emma and ask something the documents don't cover; the Ask page says first that such questions are shared with curators. Then rate any answer as poor and tick the box to share it. Sign in as kim and open Quality: "Unanswered" groups the questions, "Shared reports" shows the shared answer with its passages, and both have "Make a test case". Export the cases from "Test cases" and run them with your own token:

    ATLAS_WORKSPACE_ID=... ATLAS_ACCESS_TOKEN=... python -m atlas.evaluation.live_run --cases cases.jsonl --out results.jsonl --upload

Each case asks the model, so a hosted model costs money.

## Using it from another tool

As alice, turn on "Allow API keys" in Settings. Sign in as emma, open "API keys", make a key and copy it. Point an MCP client at `http://127.0.0.1:8000/mcp` with the header `Authorization: Bearer <key>`, or try it by hand:

    curl -s http://127.0.0.1:8000/mcp -H "Authorization: Bearer $ATLAS_KEY" \
      -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"annual leave"}}}'

It returns passages only from documents emma can read. Revoke the key and the same call gets 401.

## Deleting for good

Sign in as kim, upload any small file, open it and press "Delete document". Tick "Also remove its files and text now" and confirm. Sign in as alice and open "Deletion": within a few seconds the document appears under "Purged" with "Nothing found", which means the search index, the file store and the database were each looked at again. Without the tick it waits the number of days set in Settings, and alice can purge it sooner from the same screen.

As alice you can also put a legal hold on a document from its details, or on the whole workspace in Settings. While it holds, deleting is refused.

## On a phone

![The Ask page at phone width](screenshots/10-phone.png)

## What this does not show

- Passages from the documents go to whichever model you configure. With the local model they stay on the machine; with a hosted one they do not.
- The identity provider is a development Keycloak with a fixed demo password.
- The search engine has no TLS, and OpenSearch, if you choose it, runs with its security plugin off. For development only.

To retake these screenshots, start the stack, seed it, run `npm run dev` in `apps/web`, and run `npm run screenshots` there.
