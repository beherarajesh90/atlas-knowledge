# Passage matching in the source viewer

The viewer marks a cited passage on a PDF page by finding the server's text in what PDF.js reads. This set measures that. The other PDFs in these datasets were all generated the same simple way, so two made differently are added here from `handbook.md`, which is invented:

- `corpus/handbook-print.pdf`: printed by a browser in two columns, justified and hyphenated, with real ligature characters and a running header and footer (`print_pdf.mjs`).
- `corpus/handbook-word.pdf`: exported from Microsoft Word (`word_pdf.ps1`).

The handbook repeats one sentence in three places and has a table of figures.

`passages.json` holds the passages the server makes from every PDF in the datasets. Remake it after a change to PDF parsing or chunking:

```
apps/api/.venv/Scripts/python evals/viewer_passages.py
```

`npm test` in `apps/web` then looks for each one on its page and prints the counts. The run fails if fewer than nine in ten are marked, if anything outside a passage is marked, or if marks land out of order.

## Results for 0.5.0

| Files | Passages marked | Characters marked |
| --- | --- | --- |
| 23 generated PDFs from v4, v5 and formats-v1 | 166 of 166 | 94% |
| Browser print | 8 of 8 | 100% |
| Word export | 8 of 8 | 100% |

The two new files give 16 passages between them, which is a small sample. It says nothing about PDFs made by design tools, right-to-left text, or scans, which are never marked.
