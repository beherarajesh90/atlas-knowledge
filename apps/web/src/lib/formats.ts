/** File types the server can read. Keep in step with SUPPORTED_EXTENSIONS in the API. */
const SOURCE = [".c", ".cpp", ".cs", ".go", ".h", ".ini", ".java", ".js", ".jsx", ".log", ".php", ".py", ".rb", ".rs", ".sh", ".sql", ".toml", ".ts", ".tsx", ".xml", ".yaml", ".yml"];

export const ACCEPT = [".pdf", ".docx", ".xlsx", ".pptx", ".html", ".htm", ".md", ".txt", ".csv", ".json", ".eml", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ...SOURCE].join(",");

export const FORMATS_HELP = "PDF (scans too), Word, Excel, PowerPoint, HTML, Markdown, text, CSV, JSON, email (.eml), images (PNG, JPEG, WebP, TIFF) and common source files, up to 20 MB";

/** What a passage's position means for a kind of file, as a word for people. */
export function positionLabel(locator: string, page: number | null): string | null {
  if (page === null) return null;
  const word = locator === "section" || locator === "file" ? "Part" : locator[0]!.toUpperCase() + locator.slice(1);
  return `${word} ${page}`;
}

/** Said wherever text that did not come straight from the file is shown. */
export const OCR_NOTE = "Read from an image by text recognition. It may contain mistakes.";
export const DESCRIBED_NOTE = "Written by a model from a picture. It may be wrong.";

/** The note for a passage, or null when its text was read directly from the file. */
export function extractionNote(extraction: string | null | undefined): string | null {
  if (extraction === "ocr") return OCR_NOTE;
  if (extraction === "described") return DESCRIBED_NOTE;
  return null;
}

/** The short badge text for a passage, or null. */
export function extractionBadge(extraction: string | null | undefined): string | null {
  if (extraction === "ocr") return "Recognised text";
  if (extraction === "described") return "Described by a model";
  return null;
}

/** How the viewer draws a file. Everything not listed is shown as the text Atlas read. */
export function viewerKind(mime: string): "pdf" | "image" | "table" | "text" {
  if (mime === "application/pdf") return "pdf";
  if (["image/png", "image/jpeg", "image/webp"].includes(mime)) return "image";
  if (mime === "text/csv" || mime === "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") return "table";
  return "text";
}
