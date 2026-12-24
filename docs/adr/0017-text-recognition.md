# 0017: Reading images and scanned pages

Status: accepted (version 0.2.1)

## Context

A lot of company knowledge is pixels: photos of whiteboards, screenshots, scanned contracts. Text recognition (OCR) turns it into text, with mistakes, and costs far more time and memory than reading a text file. It also adds a large dependency to the part of the system that reads hostile files.

## Decisions

RapidOCR with ONNX Runtime (Apache 2.0, CPU only) for recognition, `pypdfium2` to render PDF pages, Pillow to decode images. The models ship inside the `rapidocr` wheel, so nothing is downloaded at run time, which matters because the parser container has no internet. The libraries are in an `ocr` extra and a separate parser image (`infra/docker/parser.Dockerfile`), so the API and worker images do not grow. The API checks that an image is the type its name claims from the first bytes alone, and no image decoder runs outside the parser container.

A PDF page is a scan when it has fewer than 20 characters of text and one image covers at least half of the page. A blank page or a page holding only a page number has no large image and is left alone, so a normal PDF never touches recognition. A scanned page with a short text footer still counts, because the image decides.

The parser service has two operations. `/parse` is the cheap first pass with the old limits (1 GB of address space, 20 CPU seconds, 25 seconds wall time); it returns the text it found and the pages that need recognition. `/ocr` reads a batch of up to ten pages (the client sends five) with larger limits (4 GB of address space, 120 CPU seconds, 90 seconds wall time) and its own single slot, so recognition cannot crowd out text parsing. Address space is generous because ONNX Runtime reserves a lot it does not use; the container's memory limit is what bounds real use, and a recognition used a few hundred MB in measurements. The sandbox check in CI reads five dense A4 scans in one batch: 24 seconds on a GitHub-hosted runner and a 754 MB peak for the whole container, so a batch has about three times of headroom against the wall limit. The CPU limit counts every thread, so it is set at 120 seconds.

The client sends the pages in batches and renews the job lease before every request, including retries (the lease is 5 minutes and a file can take several). It stops after a budget of 8 minutes of actual reading per file, naming the pages it did not reach. Waiting for a free reader does not count against that budget. The service waits at most 5 seconds for a slot and then answers 503 `parser_busy`; the client renews the lease, waits 3 seconds and asks again, for up to 10 minutes in total, and after that the job is retried later like any other infrastructure failure. A caller that gave up would otherwise leave its request running in the container with nobody waiting for the result. A batch that crashes is retried twice, and a batch that times out once. For a PDF a batch that still fails is named and the rest of the file is kept. An image that fails fails the file with `parser_failed`. At most 50 scanned pages per PDF and 20 frames per TIFF are read, the remainder is named, and a page too large to render under 40 megapixels even at 72 DPI is skipped and named. Images over 40 megapixels are refused from the header before decoding. The Dramatiq task has an explicit 15-minute limit.

The id of a passage includes a hash of its text (`uuid5(version, "ordinal:md5(text)")`). Processing a file again can change what passage number 0 says, for example when a scanned page is read for the first time and every later passage moves. With the old ids an answer written before would then cite words it never saw. With the text in the id, that citation finds no passage and is shown as replaced. Index entries of the same version that are not in the new set are deleted after a run. The cost is that reprocessing a file whose passages did not change still gives new ids once, because ids written before this release had no text in them, so older citations show as replaced after the first "Process again".

Recognised text is stored with `extraction = 'ocr'` (migration 0010) and shown with a label in the extracted-text view, in search results and in an opened source, because it can contain mistakes. Notes about pages that were not read are stored on the version (`parse_notes`) and shown in the document panel and the extracted-text view. Image metadata (EXIF, GPS, camera serial numbers) is never read or stored; only the orientation flag is applied. Text with a recognition confidence below 0.5 is dropped. Reading order is lines top to bottom, left to right, with a paragraph break at a large gap. Tables are read as lines of text, which loses the grid.

A PDF read by an older parser version (the only kind of file a newer reader can add to) is flagged in the panel with an offer to process it again, so scans in PDFs that were ingested before this release can be picked up without uploading again. Nothing reprocesses by itself.

## Not built

Descriptions of charts and diagrams by a vision model (they send images to a model and need their own privacy decision), handwriting, right-to-left and non-Latin scripts, table structure, and Docling. Recognition accuracy on poor real-world photos will be lower than on the clean and lightly degraded test images, and the evaluation says which is which.
