/** File types the server can read. Keep in step with SUPPORTED_EXTENSIONS in the API. */
const SOURCE = [".c", ".cpp", ".cs", ".go", ".h", ".ini", ".java", ".js", ".jsx", ".log", ".php", ".py", ".rb", ".rs", ".sh", ".sql", ".toml", ".ts", ".tsx", ".xml", ".yaml", ".yml"];

export const ACCEPT = [".pdf", ".docx", ".xlsx", ".pptx", ".html", ".htm", ".md", ".txt", ".csv", ".json", ".eml", ...SOURCE].join(",");

export const FORMATS_HELP = "PDF, Word, Excel, PowerPoint, HTML, Markdown, text, CSV, JSON, email (.eml) and common source files, up to 20 MB";

/** What a passage's position means for a kind of file, as a word for people. */
export function positionLabel(locator: string, page: number | null): string | null {
  if (page === null) return null;
  const word = locator === "section" || locator === "file" ? "Part" : locator[0]!.toUpperCase() + locator.slice(1);
  return `${word} ${page}`;
}
