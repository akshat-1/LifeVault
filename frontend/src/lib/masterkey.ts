/**
 * Client-side mirror of the server's LVK1 validation (Base32 + 2-byte SHA-256 checksum,
 * canonical encoding). Lets the UI flag a typo instantly, before anything is sent.
 */
const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const BODY_LEN = 55;

export type KeyCheck =
  | { state: "empty" }
  | { state: "incomplete"; have: number }
  | { state: "invalid"; reason: string }
  | { state: "valid"; normalized: string };

function base32Decode(body: string): Uint8Array {
  const out: number[] = [];
  let bits = 0;
  let value = 0;
  for (const ch of body) {
    value = (value << 5) | ALPHABET.indexOf(ch);
    bits += 5;
    if (bits >= 8) {
      out.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return new Uint8Array(out);
}

function base32Encode(bytes: Uint8Array): string {
  let out = "";
  let bits = 0;
  let value = 0;
  for (const b of bytes) {
    value = (value << 8) | b;
    bits += 8;
    while (bits >= 5) {
      out += ALPHABET[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += ALPHABET[(value << (5 - bits)) & 31];
  return out;
}

export function groupKey(body: string): string {
  return ["LVK1", ...(body.match(/.{1,4}/g) ?? [])].join("-");
}

export async function checkMasterKey(input: string): Promise<KeyCheck> {
  const cleaned = input.replace(/\s+/g, "").toUpperCase();
  if (!cleaned) return { state: "empty" };
  if (!cleaned.startsWith("LVK1")) return { state: "invalid", reason: "Master Keys start with LVK1-" };
  const body = cleaned.slice(4).replace(/-/g, "");
  const bad = [...new Set(body.split("").filter((c) => !ALPHABET.includes(c)))];
  if (bad.length) return { state: "invalid", reason: `“${bad.join("")}” can’t appear in a key (only A–Z and 2–7)` };
  if (body.length < BODY_LEN) return { state: "incomplete", have: body.length };
  if (body.length > BODY_LEN) return { state: "invalid", reason: "That’s longer than a Master Key" };
  const raw = base32Decode(body);
  const key = raw.slice(0, 32);
  const check = raw.slice(32, 34);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", key));
  const canonical = base32Encode(raw);
  if (digest[0] !== check[0] || digest[1] !== check[1] || canonical !== body) {
    return { state: "invalid", reason: "Checksum doesn’t match. There’s probably a typo." };
  }
  return { state: "valid", normalized: groupKey(body) };
}
