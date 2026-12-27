/** Save a file to disk. It is typed as plain bytes and only ever saved: a blob address belongs to
 * the app's own origin, so opening one holding HTML would run it as part of the app. */
export function saveBytes(bytes: ArrayBuffer, filename: string): void {
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  // Some browsers start the save after the click returns.
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
