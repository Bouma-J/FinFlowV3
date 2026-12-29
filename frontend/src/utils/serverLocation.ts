export function validServerFolder(path: string): boolean {
  const encoder = new TextEncoder();
  const parts = path.split("/");
  return encoder.encode(path).length <= 240 && parts.length <= 8 && parts.every(part =>
    /^[\p{L}\p{N}_-][\p{L}\p{N}_. -]*$/u.test(part)
    && !/[. ]$/.test(part) && encoder.encode(part).length <= 64);
}

export function createRequestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // Une installation intranet en HTTP dispose de getRandomValues.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
