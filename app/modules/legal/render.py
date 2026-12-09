"""Renders a legal document as a small, self-contained, mobile-friendly HTML page."""

from html import escape

from app.modules.legal.documents import LegalDocument

_STYLE = """
body{margin:0;background:#f5f7f6;color:#14201b;font:16px/1.6 -apple-system,Roboto,"Segoe UI",sans-serif}
main{max-width:720px;margin:0 auto;padding:32px 20px 48px}
h1{font-size:28px;line-height:1.2;margin:0 0 4px}
h2{font-size:18px;margin:28px 0 8px}
p{margin:0 0 12px}
.meta{color:#5b6b64;font-size:14px;margin-bottom:20px}
.draft{background:#fff4d6;border:1px solid #f0d58a;border-radius:12px;padding:10px 14px;font-size:14px;margin-bottom:20px}
@media (prefers-color-scheme:dark){body{background:#0f1513;color:#e3ebe7}.meta{color:#9fb0a8}
.draft{background:#3a3016;border-color:#6b5a26}}
"""


def render_document(document: LegalDocument, *, lang: str, version: str) -> str:
    sections = "".join(
        f"<h2>{escape(section.heading)}</h2>" + "".join(f"<p>{escape(p)}</p>" for p in section.paragraphs)
        for section in document.sections
    )
    return (
        f'<!DOCTYPE html><html lang="{escape(lang)}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(document.title)} · SportSpot</title><style>{_STYLE}</style></head>"
        f"<body><main><h1>{escape(document.title)}</h1>"
        f'<div class="meta">{escape(document.updated_label)}: {escape(version)}</div>'
        f'<div class="draft">{escape(document.draft_notice)}</div>'
        f"<p>{escape(document.intro)}</p>{sections}</main></body></html>"
    )
