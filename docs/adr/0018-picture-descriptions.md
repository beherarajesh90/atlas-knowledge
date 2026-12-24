# 0018: Descriptions of charts and diagrams by a vision model

Status: accepted (version 0.2.2)

## Context

Text recognition (ADR 0017) reads the words in a picture, not what it shows. A vision model can write the missing sentence, such as "revenue rose every quarter". Doing so sends the picture to a model. For a local model that stays on the machine, and for a hosted model it leaves the organisation, which is a decision for an admin, not for whoever uploads a file.

## Decisions

Off by default, per workspace, switched by an admin only (`tenant_settings.describe_images`). Turning it on needs a vision model configured on the server, a confirmation sent by the screen after it shows the model and whether it is local or hosted, and it is written to the audit log with the model and where the pictures go. The model is a server setting. A request can not name another model or address.

Pictures are found in the parser container (a third operation, `/pictures`, with the recognition limits and slot), re-encoded to PNG at no more than 1568 pixels on the long side so the original, its metadata and its colour profile never leave the container. Icons under 150 pixels, repeats of the same picture and pictures on pages that are scans are skipped. At most 10 pictures per file. The worker, which can reach the model, sends them one at a time after the file is already indexed and ready, so a slow or absent model delays nothing else, and any failure is a sentence in the file's notes, never a failed file. A per-workspace daily cap (default 200, adjustable) and a ten minute budget per file bound the cost.

The request to the model carries the picture and a fixed instruction and nothing else: no tools, no documents, no history. The picture is untrusted, so the instruction says that words inside it are part of the picture and not orders, the reply is capped at 600 characters, and a reply of `NOT_A_CHART` (a photograph, logo or decoration) stores nothing. The stored passage has `extraction = 'described'` and is labelled "Written by a model from a picture. It may be wrong." wherever it is shown. It is indexed, cited, and as private as its document. The version records which model wrote the descriptions. Processing a file again applies the setting as it is then, and removes descriptions if the switch is off.

Each call is recorded without text or picture in `description_events` (model, tokens, cost, time), apart from `usage_events`, so descriptions do not use up anyone's question limit.

## Consequences and limits

A wrong description is a wrong passage that search can return and an answer can cite. The label says so, and the evaluation set `pictures-v1` and a real model run are how to find out how often. Pictures drawn as vector graphics in PDFs, pictures inside Word and PowerPoint files, and photographs are not described. A picture file with no readable text still fails with "no readable text". With a hosted model the pictures of every file processed while the switch is on go to that provider. A model that obeys instructions written in a picture can only produce a wrong sentence, since it has no tools and sees nothing else, but that sentence is then stored and could say something misleading, which is why it is labelled and why the evaluation includes such a picture.
