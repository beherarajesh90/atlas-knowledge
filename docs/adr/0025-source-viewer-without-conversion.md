# 0025: Source viewer, with no file conversion

Status: accepted (version 0.5.0). The plan and behaviour are in `docs/design/0.5.0-source-viewer.md`.

## Context

A citation showed the stored passage as a quote. To check it, the reader had to find the file and the place in it. The viewer opens the document beside the answer, for fourteen kinds of file.

## Decision

Draw each kind with what the browser can already do well, and convert nothing. PDFs are drawn page by page with PDF.js and the passage is marked there. Spreadsheets are tables. PNG, JPEG and WebP are pictures. Everything else is the text Atlas read, and every file can be downloaded as it was uploaded.

The alternative was to convert each upload to PDF with LibreOffice and draw everything one way. It would have made the parser image much bigger and given hostile files a large program to attack, and it doesn't keep layouts faithfully, spreadsheets least of all. Showing only text was the cheapest option, with an exact mark, but nobody would see the original.

Spreadsheet rows are read while the file is processed and saved beside the original. Reading them when a file is opened would need a route from the API to the parser, and the parser's network is only shared with the worker.

The mark on a PDF page is found in the browser by comparing characters, because the server reads PDFs with pypdf and the browser with PDF.js, and their lines and spaces differ. Less than half of a passage found means nothing is marked. No positions are stored, so documents uploaded earlier work as they are.

## Result

On the 25 PDFs in `evals/`, all 182 passages were marked, with no mark outside a passage and none out of order. Only two of the files, with 16 passages, were made by something other than our own generator (`evals/datasets/viewer-v1`).

## What is given up

- A Word or PowerPoint file doesn't look like itself on screen.
- Scanned pages and pictures are shown without a mark, since that needs word positions from text recognition.
- The mark can be missing where the two PDF readers disagree about a page.
- Atlas now sends original files. Anyone who can read a document can download it, and there is no view-only setting.
- The web app carries PDF.js: about 500 KB of code and a 1.3 MB worker, fetched when a PDF is first opened.
- Spreadsheets uploaded before this release need "Process again" to get a table.
