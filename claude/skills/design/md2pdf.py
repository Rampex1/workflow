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
@page { size: Letter; margin: 18mm 16mm; }
body { font: 10.5pt/1.5 -apple-system, "Helvetica Neue", Arial, sans-serif; color: #1a1a1a; max-width: 100%; }
h1 { font-size: 20pt; margin: 0 0 4mm; } h2 { font-size: 14pt; margin: 7mm 0 2mm; border-bottom: 1px solid #ddd; }
h3 { font-size: 11.5pt; margin: 5mm 0 1.5mm; } h2, h3 { break-after: avoid; }
table { border-collapse: collapse; width: 100%; margin: 2mm 0 4mm; font-size: 9pt; break-inside: auto; }
th, td { border: 1px solid #ccc; padding: 3px 6px; text-align: left; vertical-align: top; }
th { background: #f3f3f3; } tr { break-inside: avoid; }
code { font: 9pt Menlo, monospace; background: #f5f5f5; padding: 0 2px; border-radius: 2px; }
pre { background: #f5f5f5; padding: 3mm; overflow-wrap: anywhere; white-space: pre-wrap; } pre code { background: none; }
img { max-width: 100%; display: block; margin: 3mm auto; break-inside: avoid; }
a { color: #0b5cad; text-decoration: none; } blockquote { color: #555; border-left: 3px solid #ddd; margin-left: 0; padding-left: 4mm; }
"""


def to_html(text: str) -> str:
    # GitHub starts a list right after a paragraph line; Python-Markdown needs a blank line first.
    text = re.sub(r"(?m)^((?![ \t]*(?:[-*+]|\d+\.)\s).+)\n(?=[ \t]*(?:[-*+]|\d+\.)\s)", r"\1\n\n", text)
    # GitHub nests a list at 2-3 spaces; Python-Markdown wants 4 per level, so double a list line's indent.
    text = re.sub(r"(?m)^( +)(?=(?:[-*+]|\d+\.)\s)", lambda m: m.group(1) * 2, text)
    return markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists", "toc"])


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
