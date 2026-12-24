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

/** Said wherever recognised text is shown, since recognition makes mistakes. */
export const OCR_NOTE = "Read from an image by text recognition. It may contain mistakes.";
