// Post-build guard: the shipped bundle must not touch persistent browser storage.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const banned = [/\blocalStorage\b/, /\bsessionStorage\b/, /\bindexedDB\b/, /document\.cookie/];
const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.(js|html)$/.test(name)) files.push(p);
  }
};
walk("dist");
const hits = [];
for (const f of files) {
  const text = readFileSync(f, "utf8");
  for (const re of banned) if (re.test(text)) hits.push(`${f}: ${re}`);
}
if (hits.length) {
  console.error("Browser storage references found in the bundle:\n" + hits.join("\n"));
  process.exit(1);
}
console.log(`storage check: ${files.length} files clean`);
