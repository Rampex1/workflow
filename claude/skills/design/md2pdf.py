"""A design doc's Markdown as a PDF beside it: Markdown -> HTML (tables, code, images) -> Chrome prints it.

    uv run --with markdown python ~/.claude/skills/design/md2pdf.py research/design/<slug>.md
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import markdown

CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
CSS = """
@page { size: Letter; margin: 17mm 17mm 18mm; }
:root { --ink: #1f2430; --navy: #17325c; --accent: #2a64c5; --muted: #5d6675; --line: #dfe3ea; --tint: #f4f7fc; }
body { font: 10.5pt/1.58 -apple-system, "Helvetica Neue", Arial, sans-serif; color: var(--ink); }
h1 { font-size: 23pt; line-height: 1.2; color: var(--navy); margin: 0 0 3mm; padding-top: 5mm; border-top: 5px solid var(--accent); }
h1 + p { color: var(--muted); font-size: 9.5pt; margin-top: 0; padding-bottom: 3mm; border-bottom: 1px solid var(--line); }
h2 { font-size: 15pt; color: var(--navy); margin: 9mm 0 2.5mm; padding-bottom: 1.5mm; border-bottom: 2px solid var(--line); }
h3 { font-size: 12pt; color: var(--accent); margin: 6mm 0 1.5mm; }
h2, h3, h4 { break-after: avoid; } p, li { orphans: 3; widows: 3; } strong { color: #111827; }
table { border-collapse: collapse; width: 100%; margin: 3mm 0 5mm; font-size: 9pt; }
th { background: var(--navy); color: #fff; font-weight: 600; text-align: left; padding: 5px 7px; }
td { padding: 4px 7px; border-bottom: 1px solid var(--line); vertical-align: top; }
tbody tr:nth-child(even) td { background: #f8f9fb; } tr { break-inside: avoid; }
code { font: 8.6pt Menlo, monospace; color: #3b4a66; background: #eef1f6; padding: 0 3px; border-radius: 3px; }
pre { background: #f6f8fb; border: 1px solid var(--line); border-radius: 6px; padding: 3mm 4mm; white-space: pre-wrap; break-inside: avoid; }
pre code { background: none; padding: 0; color: var(--ink); }
blockquote { margin: 4mm 0; padding: 3mm 5mm; background: var(--tint); border-left: 4px solid var(--accent); border-radius: 0 6px 6px 0; break-inside: avoid; }
blockquote p { margin: 1.5mm 0; }
.callout { border-left-color: var(--c); background: var(--bg); }
.callout-title { font-weight: 700; color: var(--c); font-size: 8.5pt; letter-spacing: .06em; text-transform: uppercase; margin-bottom: 1mm; }
.note { --c: #2a64c5; --bg: #f1f6fe; } .tip { --c: #1a7f4b; --bg: #effaf3; } .important { --c: #6e40c9; --bg: #f5f1fd; }
.warning { --c: #a3620a; --bg: #fdf7ec; } .caution { --c: #b42318; --bg: #fdf1f0; }
figure { margin: 5mm 0; break-inside: avoid; text-align: center; }
figure img { max-width: 100%; max-height: 150mm; border: 1px solid var(--line); border-radius: 8px; }
figcaption { color: var(--muted); font-size: 8.8pt; margin-top: 2mm; }
img { max-width: 100%; }
a { color: var(--accent); text-decoration: none; }
hr { border: none; border-top: 1px solid var(--line); margin: 6mm 0; }
"""


def to_html(text: str) -> str:
    # GitHub starts a list right after a paragraph line; Python-Markdown needs a blank line first.
    text = re.sub(r"(?m)^((?![ \t]*(?:[-*+]|\d+\.)\s).+)\n(?=[ \t]*(?:[-*+]|\d+\.)\s)", r"\1\n\n", text)
    # GitHub nests a list at 2-3 spaces; Python-Markdown wants 4 per level, so double a list line's indent.
    text = re.sub(r"(?m)^( +)(?=(?:[-*+]|\d+\.)\s)", lambda m: m.group(1) * 2, text)
    html = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists", "toc"])
    # GitHub alerts (> [!NOTE], [!TIP], [!IMPORTANT], [!WARNING], [!CAUTION]) as coloured callouts.
    html = re.sub(r"<blockquote>\s*<p>\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*",
                  lambda m: f'<blockquote class="callout {m[1].lower()}"><div class="callout-title">{m[1].title()}</div><p>', html)
    # An image alone in its paragraph, with an optional link after it, becomes a figure captioned by its alt text.
    return re.sub(r'<p><img alt="([^"]*)" src="([^"]*)" />\s*(<a [^>]*>[^<]*</a>)?</p>',
                  lambda m: f'<figure><img alt="{m[1]}" src="{m[2]}" /><figcaption>{m[1]}'
                            f'{" · " + m[3] if m[3] else ""}</figcaption></figure>', html)


def main(md_path: str) -> Path:
    src = Path(md_path).resolve()
    body = to_html(src.read_text())
    html = src.with_suffix(".print.html")  # beside the doc, so its relative image paths resolve
    pdf = src.with_suffix(".pdf")
    html.write_text(f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{src.stem}</title>"
                    f"<style>{CSS}</style></head><body>{body}</body></html>")
    try:
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", html.as_uri()], check=True, capture_output=True, timeout=120)
    finally:
        html.unlink(missing_ok=True)
    if not pdf.exists() or pdf.stat().st_size < 1000:
        raise SystemExit(f"Chrome made no PDF for {src}")
    return pdf


if __name__ == "__main__":
    print(main(sys.argv[1]))
