"""Build the Factory and prism-ledger pages of the 100xprism site from their Markdown docs.

Usage: uv run --with markdown --with pymdown-extensions python3 _tools/build_pages.py . ../100xprism-factory
Copy updated images from 100xprism-factory/docs/diagrams into img/ first.

Each README becomes a section's front page and each doc it links to becomes a page under it.
Links between those docs stay on the site; links to anything else go to GitHub.
"""
import re, sys, pathlib, html, posixpath
import markdown

site, factory = map(pathlib.Path, sys.argv[1:3])
index = (site / "index.html").read_text()
style = re.search(r"<style>.*?</style>", index, re.S).group(0)
REPO = "rajitsaha/100xprism-factory"
GH = f"https://github.com/{REPO}/blob/main/"
PREFIXES = (f"https://github.com/{REPO}/blob/main/", f"https://github.com/{REPO}/tree/main/",
            f"https://raw.githubusercontent.com/{REPO}/main/")

# (site path, source file in the factory repo, nav section, title, description)
PAGES = [
    ("factory", "README.md", "factory", "100xPrism Factory",
     "Turn a feature request into an approved plan and a verified release with sandboxed AI workers."),
    ("factory/overview", "docs/OVERVIEW.md", "factory", "Factory overview",
     "Why Factory exists, the AI delivery lifecycle, its loops, and how it accounts for AI spend."),
    ("factory/configuration", "docs/CONFIGURATION.md", "factory", "Factory configuration",
     "Session providers, pair-loop, usage recording, Postgres and Supabase."),
    ("factory/troubleshooting", "docs/TROUBLESHOOTING.md", "factory", "Factory troubleshooting",
     "Every Factory error code with its cause and fix."),
    ("factory/runbook", "docs/RUNBOOK.md", "factory", "Factory runbook",
     "Every Factory command from intake to cleanup."),
    ("ledger", "prism-ledger/README.md", "ledger", "prism-ledger",
     "Scan, show and keep AI usage: log scanner, dashboard, and Postgres cost ledger."),
    ("ledger/design", "prism-ledger/docs/DESIGN.md", "ledger", "prism-ledger design",
     "Sources, background jobs, scanner, dashboard, data model, and why the numbers stay exact."),
    ("ledger/connect", "docs/portal-connect.md", "ledger", "Connect machines and people",
     "Send usage from every machine to one portal, invite people, and fix or disconnect a machine."),
    ("ledger/deploy", "docs/portal-deploy.md", "ledger", "Deploy the portal",
     "Run the shared prism-ledger dashboard on Vercel and Supabase."),
]
SITE_OF = {src: path for path, src, *_ in PAGES}
SITE_OF["prism-ledger"] = "ledger"

EXTRA_CSS = """<style>
.doc{max-width:860px;margin:0 auto;padding:120px 22px 80px;position:relative;z-index:2}
.doc h1{font-size:2.2rem;margin:0 0 .4em}.doc h2{margin-top:2em}.doc h3{margin-top:1.6em}
.doc table{border-collapse:collapse;width:100%;display:block;overflow-x:auto;font-size:.9rem;margin:1em 0}
.doc th,.doc td{border:1px solid var(--line,#ddd);padding:6px 10px;text-align:left;vertical-align:top}
.doc pre{overflow-x:auto}.doc img{max-width:100%}
.doc p,.doc li{line-height:1.65}
.doc figure.viz{margin:1.6em 0;padding:0}.doc figure.viz img{display:block;width:100%;border:1px solid #d8dde6;border-radius:14px;background:#fff}
.doc figure.viz figcaption{font-size:.85rem;color:#5b6475;margin-top:.5em}
.doc .crumb{font-size:.9rem;margin-bottom:1.2em}
.doc td code{white-space:normal;overflow-wrap:anywhere}
</style>"""


def nav(active, up):
    items = [("", "100xPrism", "prism"), ("factory/", "Factory", "factory"), ("ledger/", "prism-ledger", "ledger")]
    on = ' class="on"'
    links = "".join(f'<a href="{up}{h}"{on if k == active else ""}>{t}</a>' for h, t, k in items)
    return f"""<nav class="top"><div class="wrap">
<a class="brand" href="{up}"><span class="dot"></span>100xPrism</a>
<div class="navlinks">{links}</div>
<a class="nav-cta" href="https://github.com/{REPO}">GitHub ↗</a>
</div></nav>"""


def resolve(url, src, up):
    """Map a link found in ``src`` to a site page, a site image, or GitHub."""
    if url.startswith(("https://github.com/rajitsaha/100xprism#", "https://github.com/rajitsaha/100xprism)")) \
            or url == "https://github.com/rajitsaha/100xprism":
        return f"{up}#install" if "#uninstall" in url or "#install" in url else up
    base, _, frag = url.partition("#")
    frag = f"#{frag}" if frag else ""
    for p in PREFIXES:
        if base.startswith(p):
            path = base[len(p):]
            break
    else:
        if re.match(r"(https?:|mailto:)", url) or not base:
            return url
        path = posixpath.normpath(posixpath.join(posixpath.dirname(src), base))
    path = path.rstrip("/")
    if path in SITE_OF:
        return f"{up}{SITE_OF[path]}/{frag}"
    for folder in ("docs/diagrams/", "docs/brand/"):
        if path.startswith(folder):
            sub = "brand/" if folder.endswith("brand/") else ""
            return f"{up}img/{sub}{path[len(folder):]}"
    return f"{GH}{path}{frag}"


def fix_links(md, src, up):
    md = re.sub(r"\]\(([^)\s]+)\)", lambda m: f"]({resolve(m.group(1), src, up)})", md)
    return re.sub(r'src="([^"]+)"', lambda m: f'src="{resolve(m.group(1), src, up)}"', md)


def fig(src, alt, cap, up):
    return f'\n<figure class="viz"><img src="{up}img/{src}" alt="{alt}" loading="lazy"><figcaption>{cap}</figcaption></figure>\n\n'


# Figures placed before a heading on a page: (page, heading, image, alt, caption)
INSERTS = [
    ("factory", "## Prerequisites", "how-it-fits.svg", "How 100xPrism, Factory and prism-ledger fit together",
     "How the three tools fit together."),
    ("factory", "## Update", "factory-dashboard.jpg",
     "Factory dashboard showing an epic task graph with passed, failed, running and waiting tasks",
     "The live epic dashboard (<code>100xprism-factory dashboard --fixture</code> demo data): task graph, per-task gates and evidence."),
    ("ledger", "## Prerequisites", "ledger-dashboard.jpg",
     "prism-ledger dashboard showing known spend, sessions, tokens, Factory epics, spend per day and by model, and spend by task",
     "The integrated dashboard on real data (repository name greyed out): spend, sessions and tokens, Factory epics, spend per day and by model, and spend per task with its issue and PR."),
]

for path, src, section, title, desc in PAGES:
    up = "../" * (path.count("/") + 1)
    text = fix_links((factory / src).read_text(), src, up)
    for page, anchor, image, alt, cap in INSERTS:  # after fix_links: figures already use site paths
        if page == path:
            assert text.count(anchor) == 1, (path, anchor)
            text = text.replace(anchor, fig(image, alt, cap, up) + anchor)
    body = markdown.markdown(text, extensions=["tables", "pymdownx.superfences", "toc"])
    crumb = "" if "/" not in path else \
        f'<p class="crumb"><a href="{up}{section}/">← {html.escape(dict((p, t) for p, _, _, t, _ in PAGES)[section])}</a></p>\n'
    out = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8" /><meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)} — 100xPrism documentation</title>
<meta name="description" content="{html.escape(desc)}" />
<link rel="canonical" href="https://rajitsaha.github.io/100xprism/{path}/" />
<!-- Generated from {GH}{src}; edit that file, not this one. -->
{style}
{EXTRA_CSS}
</head><body>
<div class="mesh"></div><div class="grain"></div>
{nav(section, up)}
<main class="doc">
{crumb}{body}
</main>
</body></html>
"""
    (site / path).mkdir(parents=True, exist_ok=True)
    (site / path / "index.html").write_text(out)
    print("wrote", path)
