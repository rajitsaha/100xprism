"""Build the Factory and prism-ledger pages of the 100xprism site from their READMEs.

Usage: uv run --with markdown --with pymdown-extensions python3 _tools/build_pages.py . ../100xprism-factory
Copy updated images from 100xprism-factory/docs/diagrams into img/ first.
"""
import re, sys, pathlib, html
import markdown

site, factory = map(pathlib.Path, sys.argv[1:3])
index = (site / "index.html").read_text()
style = re.search(r"<style>.*?</style>", index, re.S).group(0)
GH = "https://github.com/rajitsaha/100xprism-factory/blob/main/"

PAGES = [
    ("factory", factory / "README.md", "", "100xPrism Factory",
     "Self-hosted software factory for epic delivery and live run monitoring."),
    ("ledger", factory / "prism-ledger" / "README.md", "prism-ledger/", "prism-ledger",
     "Durable Postgres cost and audit ledger for 100xprism-factory and 100xprism token economics."),
]

EXTRA_CSS = """<style>
.doc{max-width:860px;margin:0 auto;padding:120px 22px 80px;position:relative;z-index:2}
.doc h1{font-size:2.2rem;margin:0 0 .4em}.doc h2{margin-top:2em}.doc h3{margin-top:1.6em}
.doc table{border-collapse:collapse;width:100%;display:block;overflow-x:auto;font-size:.9rem;margin:1em 0}
.doc th,.doc td{border:1px solid var(--line,#ddd);padding:6px 10px;text-align:left;vertical-align:top}
.doc pre{overflow-x:auto}.doc img{max-width:100%}
.doc p,.doc li{line-height:1.65}
.doc figure.viz{margin:1.6em 0;padding:0}.doc figure.viz img{display:block;width:100%;border:1px solid #d8dde6;border-radius:14px;background:#fff}
.doc figure.viz figcaption{font-size:.85rem;color:#5b6475;margin-top:.5em}
</style>"""


def nav(active):
    items = [("../", "100xPrism", "prism"), ("../factory/", "Factory", "factory"), ("../ledger/", "prism-ledger", "ledger")]
    on = ' class="on"'
    links = "".join(f'<a href="{h}"{on if k == active else ""}>{t}</a>' for h, t, k in items)
    return f"""<nav class="top"><div class="wrap">
<a class="brand" href="../"><span class="dot"></span>100xPrism</a>
<div class="navlinks">{links}</div>
<a class="nav-cta" href="https://github.com/rajitsaha/100xprism-factory">GitHub ↗</a>
</div></nav>"""


def fix_links(md, prefix):
    md = md.replace("docs/brand/", "../img/brand/")
    md = re.sub(r"!\[([^\]]*)\]\((?:\.\./)?docs/diagrams/([^)]+)\)", r'<img src="../img/\2" alt="\1" loading="lazy">', md)
    def repl(m):
        text, url = m.group(1), m.group(2)
        if re.match(r"(https?:|mailto:|#)", url):
            return m.group(0)
        path = (prefix + url).replace("prism-ledger/../", "")
        if path.rstrip("/") in ("prism-ledger/README.md", "prism-ledger"):
            return f"[{text}](../ledger/)"
        if path in ("README.md", "../README.md"):
            return f"[{text}](../factory/)"
        return f"[{text}]({GH}{path})"
    return re.sub(r"\[([^\]]*)\]\(([^)\s]+)\)", repl, md)


def fig(src, alt, cap):
    return f'\n<figure class="viz"><img src="../img/{src}" alt="{alt}" loading="lazy"><figcaption>{cap}</figcaption></figure>\n\n'

INSERTS = {
    "factory": [
        ("## Why this repository exists", fig("how-it-fits.svg", "How 100xPrism, Factory and prism-ledger fit together", "How the three tools fit together.")),
        ("### One-time setup (recommended)", fig("one-time-setup.svg", "One-time setup in five steps", "One-time setup, run once from your home folder.")),
        ("### From plan to release", fig("factory-dashboard.jpg", "Factory dashboard showing an epic task graph with passed, failed, running and waiting tasks", "The live epic dashboard (<code>100xprism-factory dashboard --fixture</code> demo data): task graph, per-task gates and evidence.")),
    ],
    "ledger": [
        ("## Dashboard", fig("ledger-dashboard.jpg", "prism-ledger dashboard showing known spend, sessions, tokens, Factory epics, spend per day and by model, and spend by task", "The integrated dashboard on real data (repository name greyed out): spend, sessions and tokens, Factory epics, spend per day and by model, and spend per task with its issue and PR.")),
        ("## Install", fig("how-it-fits.svg", "How 100xPrism, Factory and prism-ledger fit together", "prism-ledger reads both local SQLite files and copies them to Postgres.") + fig("one-time-setup.svg", "One-time setup in five steps", "One-time setup, run once from your home folder.")),
    ],
}

for slug, src, prefix, title, desc in PAGES:
    text = src.read_text()
    for anchor, block in INSERTS.get(slug, []):
        assert text.count(anchor) == 1, anchor
        text = text.replace(anchor, block + anchor)
    body = markdown.markdown(fix_links(text, prefix),
                             extensions=["tables", "pymdownx.superfences", "toc"])
    out = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8" /><meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)} — 100xPrism documentation</title>
<meta name="description" content="{html.escape(desc)}" />
<link rel="canonical" href="https://rajitsaha.github.io/100xprism/{slug}/" />
<!-- Generated from {GH}{prefix}README.md; edit the README, not this file. -->
{style}
{EXTRA_CSS}
</head><body>
<div class="mesh"></div><div class="grain"></div>
{nav(slug)}
<main class="doc">
{body}
</main>
</body></html>
"""
    (site / slug).mkdir(exist_ok=True)
    (site / slug / "index.html").write_text(out)
    print("wrote", slug)
