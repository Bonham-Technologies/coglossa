/** CGL-150: files the app fetches itself (to show the server's reason when there is none) and
 * then hands to the browser to save. */

/** The file name in a Content-Disposition header: its exact UTF-8 name, else its plain one,
 * else `fallback`. */
export function downloadName(header: string | null, fallback: string): string {
  const exact = /filename\*=UTF-8''([^;]+)/i.exec(header ?? "")?.[1];
  if (exact) {
    try {
      return decodeURIComponent(exact);
    } catch {
      // a broken escape: the plain name, if any
    }
  }
  return /filename="([^"]+)"/i.exec(header ?? "")?.[1] ?? fallback;
}

/** Saves `blob` as `filename` through a temporary link. */
export function saveFile(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  // Later, not at once: the browser may still be reading the file.
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
