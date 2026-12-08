import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";

const DOCS_DIR = path.join(process.cwd(), "content", "docs");

export type Doc = { slug: string; text: string };

export const docs: Doc[] = readdirSync(DOCS_DIR)
  .filter((f) => f.endsWith(".md"))
  .map((f) => ({ slug: f.replace(/\.md$/, ""), text: readFileSync(path.join(DOCS_DIR, f), "utf8") }));

const words = (s: string) => new Set(s.toLowerCase().match(/[a-z0-9]{3,}/g) ?? []);

export function searchDocs(query: string, limit = 3): Doc[] {
  const q = words(query);
  return docs
    .map((d) => {
      const w = words(d.text);
      let score = 0;
      q.forEach((t) => {
        if (w.has(t)) score += 1;
        if (d.slug.includes(t)) score += 3;
      });
      return { d, score };
    })
    .filter((x) => x.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, limit)
    .map((x) => x.d);
}
