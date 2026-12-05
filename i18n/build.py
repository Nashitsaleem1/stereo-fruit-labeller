"""Build static/i18n-tr.js, the Turkish dictionary the pages load.

    python i18n/build.py

Inputs: i18n/strings.json (the English text, from extract.py), i18n/tr_*.json (Turkish, by string id) and
i18n/tr_extra.js (hand-written: text built at run time, values from the database, the server's messages).
Words the pages show that are missing from the dictionary simply stay in English.
"""
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    rows = {str(r["id"]): r for r in json.load(open(os.path.join(HERE, "strings.json"), encoding="utf-8"))}
    text, html, unknown = {}, {}, []
    for f in sorted(glob.glob(os.path.join(HERE, "tr_*.json"))):
        for i, t in json.load(open(f, encoding="utf-8")).items():
            r = rows.get(i)
            if r is None:
                unknown.append(i)
                continue
            (html if r["kind"] == "html" else text)[r["key"]] = t
    extra = open(os.path.join(HERE, "tr_extra.js"), encoding="utf-8").read()
    out = ("// Turkish dictionary for static/i18n.js. Made by i18n/build.py; edit i18n/tr_*.json or tr_extra.js, not this file.\n"
           "window.I18N_TR = (function () {\n" + extra +
           "\nconst text = " + json.dumps(text, ensure_ascii=False, indent=0) + ";\n"
           "const html = " + json.dumps(html, ensure_ascii=False, indent=0) + ";\n"
           "return { text: Object.assign(text, EXTRA.text), html: Object.assign(html, EXTRA.html), patterns: EXTRA.patterns };\n"
           "})();\n")
    open(os.path.join(HERE, "..", "static", "i18n-tr.js"), "w", encoding="utf-8").write(out)
    print(f"{len(text)} texts, {len(html)} blocks, {extra.count('[/^')} patterns" + (f"; unknown ids {unknown}" if unknown else ""))


if __name__ == "__main__":
    main()
