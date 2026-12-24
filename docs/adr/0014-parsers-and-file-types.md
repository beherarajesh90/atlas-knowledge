# 0014: Parsers and file types

Status: accepted (version 0.2.0)

## Context

Version 0.1 read PDF, Word, Markdown and text. Real knowledge lives in spreadsheets, slides, web pages, e-mail, JSON and code too. Every extra format is another parser reading hostile input, so the question is which libraries to trust and how to keep each one small.

## Decisions

Parsers are a package (`ingestion/parsers/`), one module per family, behind a registry that maps an extension to a mime type, a position label and a structural check. The file type is decided from the extension and then confirmed from the bytes, never from what the browser says. `.xlsx`, `.pptx` and `.docx` must be real zip files holding the part that type requires, `.csv` and `.json` must not be binary, and a mismatch is refused with a plain reason.

Libraries: `openpyxl` for spreadsheets (read-only, cached values, never formulas), `python-pptx` for slides, `python-docx` and `pypdf` as before, `BeautifulSoup` with `lxml` for HTML, the standard library for e-mail, CSV and JSON. All XML-based formats go through `defusedxml` or a parser with entity resolution off, and there are tests with external-entity and entity-expansion payloads for each (they fail if the protection is removed).

Output stays the same shape for every format: sections with a heading path and a position. A spreadsheet row becomes a sentence that repeats the column names ("Row 3: Category: Hotel; Daily limit: 180 EUR"), grouped under the sheet and row range, so a passage still makes sense on its own. Slides keep their number, speaker notes and tables. HTML keeps headings and drops navigation, footers, scripts, styles, form controls and hidden elements, so a page cannot smuggle text to the model that a reader would never see. E-mail keeps the headers and the body and lists attachments by name without opening them.

Limits are checked while reading: 500 pages, 100 MB after expansion, 10,000 zip entries, 5 million characters, 50,000 spreadsheet rows and 200 columns. A spreadsheet over the limit is refused, because a silent cut would make search miss rows without anyone knowing.

Refused on purpose, with a message that says why: old binary Office formats (`.doc`, `.xls`, `.ppt`), files with macros (`.xlsm`, `.docm`, `.pptm`), archives, and images (see the roadmap for version 0.2.1).

Search treats identifiers as words. The index analyzer splits `session_timeout_minutes`, `checkout_v2` and `maxLoginAttempts` into their parts and keeps the whole identifier too, so a question in plain words finds a setting name in a config file or a spreadsheet header. An index made before version 0.2.0 keeps working without this and logs a warning until `python -m atlas.reindex --wipe` rebuilds it.

## Consequences

Each format adds a dependency to patch, and the lockfile pins them. The parser version is stored with every version of a document, so a change to how a format is read can be re-run with "Process again". People can open "Extracted text" on a document to see what was read, which is how a bad parse gets noticed. The `formats-v1` dataset holds one invented fact per format and checks that each survives parsing and is found by keyword search.
