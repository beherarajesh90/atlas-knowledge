# Product

<!-- impeccable:product-schema 1 -->


## Platform

web

## Stack
React, TypeScript and Vite in `apps/web`, against the FastAPI backend. Chosen from the spec's baseline; the owner delegated the choice.

## Users
Workspace administrators who set up people and access. Knowledge managers who register and share documents. Employees who find and read what they are allowed to. Auditors who inspect who did what, without reading content.

## Product Purpose
Atlas turns company documents into searchable, cited answers that respect who may read what. It covers sign-in, workspaces, people, groups, document access, file processing, search, answers, a source viewer and the audit trail. Success is that an employee can check any cited claim against the document in a click, and that an administrator can answer "who can read this?" in seconds.

## Positioning
Access control is enforced inside the database and the search query, and the interface says plainly what a role can and cannot see. A neighbouring chatbot product could not truthfully show an effective-access preview or an append-only audit log.

## Operating Context
Used at a desk during work hours, in a browser. Administrators move between many small tasks. Mistakes in sharing have real consequences, so confirmations and previews matter more than speed.

## Capabilities and Constraints
Roles live in Atlas, not in the identity provider. Admins have no implicit access to document content. Auditors never see content. Anyone who can read a document can download it. A collection is a label for narrowing a question or search and grants nothing; its name is visible to everyone who can read one of its documents. The interface must not imply a view-only setting, or that a mark on a page shows everything the model read.

## Brand Commitments
Working name: Atlas Knowledge. No logo or palette exists yet.

## Evidence on Hand
No customers, metrics or testimonials exist. Do not invent any.

## Product Principles
Say what a role cannot see, not only what it can. Show the consequence of a sharing change before it is saved. Never present an unfinished capability as working. Errors name the problem and the next step.

## Accessibility & Inclusion
Aim for WCAG 2.2 AA: full keyboard use, visible focus, labelled controls, no colour-only status.
