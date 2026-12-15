from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unicodedata import normalize
from xml.sax.saxutils import escape

import reportlab
from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer

from config.branding import BRAND_FULL_LOGO, BRAND_NAME

INK = colors.HexColor("#122832")
ACCENT = colors.HexColor("#155B65")
MUTED = colors.HexColor("#435660")
RULE = colors.HexColor("#BECED1")


class VoucherPDFError(ValueError):
    pass


@lru_cache(maxsize=4)
def _font(path):
    try:
        font = TTFont("Voucher-" + sha256(path.encode()).hexdigest()[:12], path)
    except (OSError, TTFError) as exc:
        raise VoucherPDFError("The voucher font could not be loaded. Contact your administrator.") from exc
    pdfmetrics.registerFont(font)
    return font


@sensitive_variables("snapshot", "sections", "lines", "line", "text", "story", "output")
def render_voucher(number, version, issued, snapshot):
    path = settings.CRM_VOUCHER_FONT or str(Path(reportlab.__file__).with_name("fonts") / "Vera.ttf")
    font = _font(path)
    face = font.face.charToGlyph
    styles = {
        "title": ParagraphStyle(
            "title", fontName="Helvetica-Bold", fontSize=28, leading=34, textColor=INK, spaceAfter=7, keepWithNext=True
        ),
        "meta": ParagraphStyle("meta", fontName="Helvetica", fontSize=11, leading=16, textColor=MUTED, spaceAfter=12),
        "heading": ParagraphStyle(
            "heading",
            fontName="Helvetica-Bold",
            fontSize=13,
            leading=17,
            spaceBefore=13,
            spaceAfter=5,
            textColor=ACCENT,
            keepWithNext=True,
        ),
        "body": ParagraphStyle(
            "body",
            fontName=font.fontName,
            fontSize=10,
            leading=15,
            textColor=INK,
            spaceAfter=5,
            shaping=bool(settings.CRM_VOUCHER_FONT),
        ),
    }
    sections = snapshot["sections"]
    if sum(len(line) for _, lines in sections for line in lines) > 100_000:
        raise VoucherPDFError("The voucher is too long. Select a shorter itinerary or use the reservation schedule.")
    story = [
        Image(str(settings.BASE_DIR / "static" / BRAND_FULL_LOGO), width=180, height=62, kind="proportional"),
        Spacer(1, 8),
        Paragraph(BRAND_NAME, ParagraphStyle("brand", fontName="Helvetica-Bold", fontSize=11, textColor=ACCENT)),
        Spacer(1, 10),
        Paragraph("Travel voucher", styles["title"]),
        Paragraph(f"{number}  /  Version {version}  /  Issued {issued}", styles["meta"]),
    ]
    for title, lines in sections:
        story.append(Paragraph(escape(title), styles["heading"]))
        for line in lines:
            line = normalize("NFC", line).replace("\t", " ")
            if any(ord(char) not in face for char in line if char not in "\r\n"):
                raise VoucherPDFError(
                    "The voucher font cannot display some characters. "
                    "Ask your administrator to configure a compatible font."
                )
            text = escape(line).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
            story.append(Paragraph(text, styles["body"]))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(RULE)
        canvas.line(doc.leftMargin, 46, A4[0] - doc.rightMargin, 46)
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(MUTED)
        canvas.drawString(doc.leftMargin, 31, f"{number} / v{version}")
        canvas.drawRightString(A4[0] - doc.rightMargin, 31, f"Page {doc.page}")
        canvas.restoreState()

    output = BytesIO()
    doc = SimpleDocTemplate(
        output,
        pagesize=A4,
        leftMargin=50,
        rightMargin=50,
        topMargin=47,
        bottomMargin=65,
        title=f"Travel voucher {number} v{version}",
        allowSplitting=True,
    )
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
