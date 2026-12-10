import re
from pathlib import Path

ARTICLES = {
    p.stem: p.read_text()
    for p in sorted((Path(__file__).resolve().parent.parent / "help_center").glob("*.md"))
}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9-]+", text.lower()) if len(w) > 2}


def search(query: str, limit: int = 3) -> list[dict]:
    query_words = _words(query)
    scored = []
    for slug, text in ARTICLES.items():
        overlap = len(query_words & _words(text)) + 3 * len(query_words & _words(slug.replace("-", " ")))
        if overlap:
            scored.append((overlap, slug, text))
    scored.sort(reverse=True)
    return [{"article": slug, "text": text} for _, slug, text in scored[:limit]]
