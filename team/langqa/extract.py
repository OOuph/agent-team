"""Turn inputs into segments {"id", "text", "where"} for the langqa engine.

- plain text: one segment per non-empty paragraph (blank line between);
- HTML (a built page or a fetched URL): <title>, meta description, and every block element's own text (p, li, h1–h6,
  td/th rows, figcaption, button, a with text, aria-label/alt/title attributes); <script>/<style> skipped; repeated
  texts (footer, menu) kept once per run;
- a Python source with templates (`bal/text.py`): string constants and f-strings; a placeholder becomes PLACEHOLDER.
"""
from __future__ import annotations

import ast
import hashlib
import logging
import re
from html.parser import HTMLParser
from typing import Any

log = logging.getLogger("team.langqa.extract")

# --- parameters -------------------------------------------------------------------------------------------------------
FLUSH_TAGS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "figcaption", "button", "caption", "dt", "dd",
              "summary", "label", "blockquote", "title", "option", "div", "section", "article", "header", "footer",
              "nav", "main", "table", "ul", "ol", "br"}
SKIP_TAGS = {"script", "style", "noscript", "svg", "code", "pre", "template"}
TEXT_ATTRS = ("aria-label", "alt", "title", "placeholder")
MIN_LETTERS = 2                      # a segment needs at least this many letters («C/F» passes, «3» does not)
PLACEHOLDER = "7"                    # f-string placeholders become a neutral number (LanguageTool is calm about it)
PY_MIN_LETTERS = 3


def _sid(prefix: str, text: str) -> str:
    return prefix + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def _letters(s: str) -> int:
    return sum(ch.isalpha() for ch in s)


def from_text(text: str, where: str = "text") -> list[dict[str, Any]]:
    parts = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    return [{"id": _sid("t", p + str(i)), "text": p, "where": f"{where}#{i + 1}"} for i, p in enumerate(parts)
            if _letters(p) >= MIN_LETTERS]


class _Blocks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[str, str]] = []      # (kind, text)
        self.buf: list[str] = []
        self.skip = 0
        self.in_title = False

    def _flush(self) -> None:
        t = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        t = re.sub(r" (?=[,.;:!?)»%])", "", t)            # the space a tag boundary left before punctuation
        self.buf = []
        if t:
            self.out.append(("title" if self.in_title else "text", t))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if tag == "meta" and (a.get("name") in ("description",) or a.get("property") in ("og:description", "og:title")):
            if a.get("content"):
                self.out.append(("meta", a["content"].strip()))
            return
        for k in TEXT_ATTRS:
            if a.get(k) and _letters(a[k]) >= MIN_LETTERS:
                self.out.append((f"@{k}", a[k].strip()))
        if tag in FLUSH_TAGS:
            self._flush()
        else:
            self.buf.append(" ")                           # <td>1</td><td>São Paulo</td>, <span>0</span>Atlético
        if tag == "title":
            self.in_title = True
        if tag in ("td", "th"):
            self.buf.append(" | " if self.buf else "")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag in FLUSH_TAGS:
            self._flush()
        else:
            self.buf.append(" ")
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def from_html(html: str, where: str = "page", seen: set[str] | None = None) -> list[dict[str, Any]]:
    """Segments of one HTML page. `seen` (shared across pages) drops texts already taken (menus, footers)."""
    p = _Blocks()
    p.feed(html)
    p.close()
    out = []
    for kind, t in p.out:
        t = t.strip(" |")
        if _letters(t) < MIN_LETTERS:
            continue
        if seen is not None:
            if t in seen:
                continue
            seen.add(t)
        out.append({"id": _sid("h", where + t), "text": t, "where": f"{where} ({kind})"})
    return out


def _fstring(node: ast.JoinedStr) -> str:
    parts = []
    for v in node.values:
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            parts.append(v.value)
        else:
            parts.append(PLACEHOLDER)
    return "".join(parts)


def from_python(source: str, where: str = "py") -> list[dict[str, Any]]:
    """String constants and f-strings of a Python template module; docstrings and identifiers-like strings skipped."""
    tree = ast.parse(source)
    doc_nodes = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                doc_nodes.add(id(first.value))
    inner = set()                                       # parts of f-strings, dict keys, subscripts, comparisons: code
    for n in ast.walk(tree):
        if isinstance(n, ast.Dict):
            inner |= {id(k) for k in n.keys if k is not None}
        elif isinstance(n, ast.Subscript):
            inner.add(id(n.slice))
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div):
            inner |= {id(n.left), id(n.right)}            # Path(...) / "config"
        elif isinstance(n, ast.Tuple) and n.elts and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) and re.fullmatch(r"[a-z_]+", e.value) for e in n.elts):
            inner |= {id(e) for e in n.elts}              # FAMILIES = ("corners", "cards", ...): identifiers
        elif isinstance(n, ast.Compare):
            inner |= {id(c) for c in [n.left, *n.comparators]}
            inner |= {id(e) for c in n.comparators if isinstance(c, (ast.Tuple, ast.List, ast.Set)) for e in c.elts}
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                inner.add(id(v))
    out, seen = [], set()
    for n in ast.walk(tree):
        if id(n) in doc_nodes or id(n) in inner:
            continue
        if isinstance(n, ast.JoinedStr):
            t = _fstring(n)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            t = n.value
        else:
            continue
        t = re.sub(r"\s+", " ", t).strip()
        if _letters(t) < PY_MIN_LETTERS or t in seen:
            continue
        if " " not in t and re.fullmatch(r"[\w./-]+", t) and re.search(r"[_./-]", t):
            continue                                        # identifiers, slugs, paths, keys
        seen.add(t)
        out.append({"id": _sid("p", t), "text": t, "where": f"{where}:{getattr(n, 'lineno', 0)}",
                    "template": isinstance(n, ast.JoinedStr)})
    return out
