"""Collect every piece of English text the pages show, for translation.

    python i18n/extract.py            -> i18n/strings.json  (id, kind, key, source)

kind "html": a block (paragraph, list item...) whose text has inline tags; key = its visible text, normalised.
kind "text": a single piece of text or an attribute (title, placeholder...); key = the text, normalised.
kind "pat":  a JavaScript template with ${...} in it; key = the template, translated into a regular expression later.
The same rules are used by static/i18n.js when it translates a page.
"""
import html, json, os, re
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "static")
SKIP = {"script", "style", "canvas", "svg", "textarea", "code", "pre"}
INLINE = {"b", "i", "em", "strong", "kbd", "code", "a", "small", "br", "sup", "sub", "span", "u"}
VOID = {"br", "img", "input", "meta", "link", "hr", "source"}
ATTRS = ("title", "placeholder", "aria-label", "alt")
norm = lambda s: re.sub(r"\s+", " ", s).strip()
has_words = lambda s: bool(re.search(r"[A-Za-z]{2,}", s))


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.kids = tag, dict(attrs), parent, []


class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", [], None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.cur)
        self.cur.kids.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, d):
        self.cur.kids.append(d)


def text_of(n):
    return "".join(k if isinstance(k, str) else text_of(k) for k in n.kids)


def html_of(n):
    out = []
    for k in n.kids:
        if isinstance(k, str):
            out.append(html.escape(k, quote=False))
        else:
            a = "".join(f' {x}="{html.escape(v or "")}"' for x, v in k.attrs.items())
            out.append(f"<{k.tag}{a}>" + ("" if k.tag in VOID else html_of(k) + f"</{k.tag}>"))
    return "".join(out)


def inline_only(n):
    for k in n.kids:
        if isinstance(k, str):
            continue
        cls = k.attrs.get("class") or ""
        if k.tag not in INLINE or k.attrs.get("id") or (k.tag == "span" and cls and cls not in ("muted", "small", "nowrap")):
            return False
        if not inline_only(k):
            return False
    return True


def walk(n, out, src):
    if isinstance(n, str):
        v = norm(n)
        if v and has_words(v):
            out.append(("text", v, v, src))
        return
    if n.tag in SKIP or "data-no-i18n" in n.attrs:
        return
    for a in ATTRS:
        v = n.attrs.get(a)
        if v and has_words(v) and "${" not in v:
            out.append(("text", norm(v), norm(v), src))
    if n.tag != "root" and any(not isinstance(k, str) for k in n.kids) and inline_only(n):
        t = norm(text_of(n))
        if t and has_words(t):
            out.append(("html", t, norm(html_of(n)), src))
            return
    for k in n.kids:
        walk(k, out, src)


BS = chr(92)   # a backslash, written this way to survive shells
LIT = re.compile('"((?:[^"' + BS * 2 + BS + 'n]|' + BS * 2 + '.)*)"|' + "'((?:[^'" + BS * 2 + BS + "n]|" + BS * 2 + ".)*)'|`((?:[^`" + BS * 2 + "]|" + BS * 2 + ".)*)`", re.S)


def js_strings(code, src, out):
    for m in LIT.finditer(code):
        s = next(g for g in m.groups() if g is not None)
        if not has_words(s) or len(s) < 3:
            continue
        if re.match(r"^(/|\.|#|\[|https?:|data:|mailto:)", s) or re.search(r"[{};]\s*$", s) and "${" not in s:
            continue
        if " " not in s and not re.match(r"^[A-Z][a-z]+$", s):
            continue            # identifiers, css classes, keys
        if re.match(r"^[a-z\-]+( [a-z\-]+)*$", s) and len(s.split()) <= 3 and not re.match(r"^(to do|done|skipped)$", s):
            if not re.search(r"(no |yes |not |the |a |an )", s):
                pass
        if "<" in s and "${" not in s:
            # an HTML snippet: its blocks and texts
            t = Tree(); t.feed(s); walk(t.root, out, src)
            continue
        if "${" in s:
            out.append(("pat", norm(s), norm(s), src))
        else:
            out.append(("text", norm(s), norm(s), src))


def main():
    out = []
    for f in sorted(os.listdir(STATIC)):
        p = os.path.join(STATIC, f)
        if f.startswith("i18n") or not f.endswith((".html", ".js")):
            continue
        code = open(p, encoding="utf-8").read()
        if f.endswith(".html"):
            t = Tree(); t.feed(code); walk(t.root, out, f)
            for s in re.findall(r"<script>(.*?)</script>", code, re.S):
                js_strings(s, f, out)
            ti = re.search(r"<title>(.*?)</title>", code)
            if ti:
                out.append(("text", norm(ti.group(1)), norm(ti.group(1)), f))
        else:
            js_strings(code, f, out)
    seen, rows = {}, []
    for kind, key, src_html, f in out:
        k = (kind, key)
        if k in seen:
            if f not in rows[seen[k]]["files"]:
                rows[seen[k]]["files"].append(f)
            continue
        seen[k] = len(rows)
        rows.append(dict(id=len(rows) + 1, kind=kind, key=key, source=src_html, files=[f]))
    json.dump(rows, open(os.path.join(HERE, "strings.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    from collections import Counter
    print(len(rows), Counter(r["kind"] for r in rows), Counter(r["files"][0] for r in rows))


if __name__ == "__main__":
    main()
