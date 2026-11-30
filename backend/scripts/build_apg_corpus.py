"""Build the pattern corpus from the WAI-ARIA Authoring Practices Guide (APG).

Downloads each pattern page from the w3c/aria-practices repository at a
pinned commit, splits it into one passage per section (about, examples,
keyboard interaction, roles/states/properties, and any others), and writes
`app/retrieval/data/apg_passages.jsonl`. Long sections are split at block
boundaries so each passage stays short enough to quote in a tool result.

The output is committed, so the app, the tests, and CI never need the
network. Rerun this only to update the corpus:

    uv run python scripts/build_apg_corpus.py            # pinned commit
    uv run python scripts/build_apg_corpus.py --ref main # latest, then update PINNED_REF

APG content is licensed under the W3C Software and Document License; see
`app/retrieval/data/APG_NOTICE.md`.
"""

from __future__ import annotations

import argparse
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import httpx  # dev dependency; bundles CA certificates (certifi)

REPO = "w3c/aria-practices"
PINNED_REF = "f14b2490a6728cda85fd7feafbd148b3c3eaf038"  # main on 2026-11-13
SITE = "https://www.w3.org/WAI/ARIA/apg/patterns"
OUT = Path(__file__).parents[1] / "app" / "retrieval" / "data" / "apg_passages.jsonl"
MAX_CHARS = 1800

BLOCK_TAGS = {"p", "li", "h2", "h3", "h4", "tr", "dt", "dd", "div", "pre", "figcaption", "caption"}
SKIP_TAGS = {"script", "style", "img", "head"}


def _get(url: str) -> bytes:
    r = httpx.get(url, headers={"User-Agent": "apg-corpus-builder"}, timeout=30)
    r.raise_for_status()
    return r.content


def pattern_pages(ref: str) -> list[tuple[str, str]]:
    """(pattern id, repo path) for every pattern page at `ref`. The page name
    doesn't always match its folder (radio/radio-group-pattern.html)."""
    api = f"https://api.github.com/repos/{REPO}/git/trees/{ref}?recursive=1"
    tree = json.loads(_get(api))
    if tree.get("truncated"):
        raise SystemExit("repository tree listing was truncated")
    found = re.compile(r"^content/patterns/([a-z0-9-]+)/[a-z0-9-]+-pattern\.html$")
    return sorted((m[1], m[0]) for x in tree["tree"] if (m := found.match(x["path"])))


class PatternPage(HTMLParser):
    """Collects the page title and each top-level <section> as lightweight
    Markdown lines (paragraphs, `- ` list items, `### ` subheadings)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.sections: list[dict] = []
        self._in_h1 = False
        self._skip = 0
        self._section_depth = 0
        self._list_depth = 0
        self._buf: list[str] = []
        self._prefix: str | None = None
        self._heading: str | None = None

    # -- helpers --
    @property
    def _current(self) -> dict | None:
        return self.sections[-1] if self.sections and self._section_depth else None

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        sec = self._current
        if not text or sec is None:
            self._prefix = None
            return
        if self._heading == "h2" and not sec["title"]:
            sec["title"] = text
        elif self._heading in ("h3", "h4"):
            sec["lines"].append("Note:" if text == "Note" else f"### {text}")
        else:
            indent = "  " * max(self._list_depth - 1, 0)
            prefix = (
                self._prefix
                if self._prefix is not None
                else (indent + "  " if self._list_depth else "")
            )
            sec["lines"].append(prefix + text)
        self._prefix = None

    # -- parser hooks --
    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            if tag != "img":
                self._skip += 1
            return
        if self._skip:
            return
        a = dict(attrs)
        if tag == "h1":
            self._in_h1 = True
        elif tag == "section":
            self._flush()
            self._section_depth += 1
            if self._section_depth == 1:
                self.sections.append({"id": a.get("id") or "", "title": "", "lines": []})
        elif tag in ("ul", "ol"):
            self._flush()
            self._list_depth += 1
        elif tag in BLOCK_TAGS:
            self._flush()
            if tag == "li":
                self._prefix = "  " * (self._list_depth - 1) + "- "
            if tag in ("h2", "h3", "h4"):
                self._heading = tag
        elif tag == "code":
            self._buf.append("`")
        elif tag == "q":
            self._buf.append('"')
        elif tag in ("td", "th"):
            self._buf.append(" | ")
        elif tag == "br":
            self._buf.append(" ")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            if tag != "img":
                self._skip -= 1
            return
        if self._skip:
            return
        if tag == "h1":
            self._in_h1 = False
        elif tag == "section":
            self._flush()
            self._section_depth -= 1
        elif tag in ("ul", "ol"):
            self._flush()
            self._list_depth -= 1
        elif tag in BLOCK_TAGS:
            self._flush()
            if tag in ("h2", "h3", "h4"):
                self._heading = None
        elif tag == "code":
            self._buf.append("`")
        elif tag == "q":
            self._buf.append('"')

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_h1:
            self.title += data
        else:
            self._buf.append(data)


def _blocks(lines: list[str]) -> list[str]:
    """Group lines so an indented line stays with the item above it."""
    blocks: list[str] = []
    for line in lines:
        if blocks and line.startswith("  "):
            blocks[-1] += "\n" + line
        else:
            blocks.append(line)
    return blocks


def _chunks(lines: list[str]) -> list[str]:
    chunks: list[str] = []
    current = ""
    for block in _blocks(lines):
        # Prefer to start a new chunk at a subheading.
        boundary = block.startswith("### ") and len(current) > 600
        if current and (boundary or len(current) + len(block) + 1 > MAX_CHARS):
            chunks.append(current)
            current = ""
        current = f"{current}\n{block}" if current else block
    if current:
        chunks.append(current)
    return chunks


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def passages_for(pattern: str, html: str) -> list[dict]:
    page = PatternPage()
    page.feed(html)
    name = re.sub(r"\s+", " ", page.title).strip().removesuffix(" Pattern")
    out = []
    for sec in page.sections:
        anchor = sec["id"] or _slug(sec["title"])
        chunks = _chunks(sec["lines"])
        for n, text in enumerate(chunks, start=1):
            out.append(
                {
                    "id": f"{pattern}/{anchor}" + (f"-{n}" if len(chunks) > 1 else ""),
                    "pattern": pattern,
                    "pattern_name": name,
                    "section": sec["title"],
                    "url": f"{SITE}/{pattern}/#{anchor}",
                    "text": text,
                }
            )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the APG pattern corpus.")
    parser.add_argument("--ref", default=PINNED_REF, help="aria-practices commit or branch")
    args = parser.parse_args()
    passages = []
    for pattern, path in pattern_pages(args.ref):
        url = f"https://raw.githubusercontent.com/{REPO}/{args.ref}/{path}"
        found = passages_for(pattern, _get(url).decode("utf-8"))
        print(f"{pattern:20} {len(found):3} passages")
        passages += found
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in passages))
    print(f"wrote {len(passages)} passages to {OUT}")


if __name__ == "__main__":
    main()
