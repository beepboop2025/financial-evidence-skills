#!/usr/bin/env python3
"""Generate the hosted and downloadable partner protocol from its Markdown source."""
import argparse
import json
from html import escape
from pathlib import Path

import markdown

PARTNERS = Path(__file__).resolve().parents[1] / "docs/partners"


def render() -> str:
    source = (PARTNERS / "adoption.md").read_text(encoding="utf-8")
    evaluation = json.loads((PARTNERS / "evaluation.json").read_text(encoding="utf-8"))
    title = escape(source.splitlines()[0].removeprefix("# "))
    body = markdown.markdown(source, extensions=["tables"])
    # The four-column comparison scrolls independently on small screens.
    body = body.replace("<table>", '<div class="table-wrap" role="region" aria-label="Compare research tasks" tabindex="0">\n<table>')
    body = body.replace("</table>", "</table>\n</div>")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | Financial Evidence</title>
<link rel="canonical" href="{escape(evaluation['browser_guide_url'], quote=True)}">
<link rel="stylesheet" href="../media/media.css">
<style>
.media-main {{ max-width: 62rem }}
.media-main > p, .media-main > ol {{ max-width: 76ch }}
.table-wrap:focus-visible {{ outline: 3px solid #d55e00; outline-offset: 2px }}
table {{ min-width: 40rem }}
@media print {{ .table-wrap {{ overflow: visible }} table {{ min-width: 0 }} }}
</style>
</head>
<body>
<main class="media-main">
{body}
</main>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    output = PARTNERS / "adoption.html"
    content = render().encode("utf-8")
    if args.check:
        if not output.is_file() or output.read_bytes() != content:
            raise SystemExit("Regenerate docs/partners/adoption.html with scripts/build_partner_guide.py")
    else:
        output.write_bytes(content)


if __name__ == "__main__":
    main()
