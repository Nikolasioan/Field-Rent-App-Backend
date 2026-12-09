"""One branded layout for every transactional email, rendered as plain text and HTML.

Every dynamic value is HTML-escaped; the HTML uses inline styles and tables only, which is what
email clients reliably support.
"""

from dataclasses import dataclass, field
from html import escape

_BRAND = "SportSpot"
_PRIMARY = "#0E7C66"
_INK = "#0F1A17"
_MUTED = "#55625D"
_BACKGROUND = "#F4F7F5"


@dataclass(frozen=True, slots=True)
class EmailContent:
    subject: str
    heading: str
    paragraphs: list[str]
    code: str | None = None
    code_hint: str | None = None
    footer: list[str] = field(default_factory=list)


def render_text(content: EmailContent) -> str:
    parts = [content.heading, ""]
    for i, paragraph in enumerate(content.paragraphs):
        parts.append(paragraph)
        parts.append("")
        if i == 0 and content.code:
            parts.extend([f"    {content.code}", ""])
            if content.code_hint:
                parts.extend([content.code_hint, ""])
    parts.extend(content.footer)
    parts.extend(["", f"— {_BRAND}"])
    return "\n".join(parts).strip() + "\n"


def render_html(content: EmailContent) -> str:
    blocks: list[str] = []
    for i, paragraph in enumerate(content.paragraphs):
        blocks.append(
            f'<p style="margin:0 0 16px;font-size:16px;line-height:24px;color:{_INK}">{escape(paragraph)}</p>'
        )
        if i == 0 and content.code:
            blocks.append(
                f'<div style="margin:8px 0 16px;padding:16px;border-radius:12px;background:{_BACKGROUND};'
                f"text-align:center;font-family:'SFMono-Regular',Menlo,Consolas,monospace;font-size:32px;"
                f'letter-spacing:8px;font-weight:700;color:{_PRIMARY}">{escape(content.code)}</div>'
            )
            if content.code_hint:
                blocks.append(
                    f'<p style="margin:0 0 16px;font-size:14px;line-height:20px;color:{_MUTED}">'
                    f"{escape(content.code_hint)}</p>"
                )
    footer = "".join(
        f'<p style="margin:0 0 8px;font-size:13px;line-height:18px;color:{_MUTED}">{escape(line)}</p>'
        for line in content.footer
    )
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(content.subject)}</title></head>
<body style="margin:0;padding:0;background:{_BACKGROUND};font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{_BACKGROUND}"><tr><td align="center" style="padding:32px 16px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#FFFFFF;border-radius:20px">
<tr><td style="padding:28px 32px 0"><span style="display:inline-block;padding:8px 14px;border-radius:12px;background:{_PRIMARY};color:#C6F432;font-weight:800;font-size:16px">{_BRAND}</span></td></tr>
<tr><td style="padding:24px 32px 8px"><h1 style="margin:0 0 16px;font-size:24px;line-height:30px;color:{_INK}">{escape(content.heading)}</h1>{"".join(blocks)}</td></tr>
<tr><td style="padding:0 32px 28px">{footer}</td></tr>
</table></td></tr></table></body></html>"""
