"""A minimal single-page PDF writer for quotation documents.

The document structure and text stream are written directly, with Pillow used to embed the
Business CRM logo. It uses the standard Helvetica font and wraps long lines for offline reading.
"""

from __future__ import annotations

import zlib
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image

from config.branding import BRAND_NAME

PAGE_WIDTH, PAGE_HEIGHT = 595, 842  # A4 in PDF points (72 dpi)
MARGIN = 50
FONT_SIZE = 11
LINE_HEIGHT = 16
WRAP_CHARS = 92


@lru_cache(maxsize=1)
def _logo_jpeg() -> bytes:
    """Return the full brand logo flattened for the quotation PDF image object."""
    logo_path = Path(__file__).resolve().parents[2] / "static" / "img" / "business-crm-logo.png"
    with Image.open(logo_path) as source:
        logo = source.convert("RGBA")
        white = Image.new("RGBA", logo.size, "white")
        white.alpha_composite(logo)
        output = BytesIO()
        white.convert("RGB").save(output, format="JPEG", quality=90, optimize=True)
    return output.getvalue()


# Common "smart" punctuation that falls outside Latin-1 but has a real WinAnsiEncoding byte —
# mapped explicitly so an em-dash doesn't turn into a "?" in the PDF.
_SMART_PUNCTUATION = {
    "\u2014": "\x97",  # em dash
    "\u2013": "\x96",  # en dash
    "\u2018": "\x91",  # left single quote
    "\u2019": "\x92",  # right single quote
    "\u201c": "\x93",  # left double quote
    "\u201d": "\x94",  # right double quote
    "\u2026": "\x85",  # ellipsis
}


def _escape(text: str) -> str:
    # Standard Helvetica has no embedded encoding beyond WinAnsi (~Latin-1): anything outside it
    # (after the substitutions above) is replaced rather than corrupting the file.
    for char, winansi in _SMART_PUNCTUATION.items():
        text = text.replace(char, winansi)
    text = text.encode("latin-1", "replace").decode("latin-1")
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def _wrap(text: str, width: int = WRAP_CHARS) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > width and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def render_lines_to_pdf(title: str, lines: list[str]) -> bytes:
    """``lines`` are plain strings, already in the order to print; long lines are wrapped. Returns
    the complete PDF file as bytes."""
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line) if line else [""])

    y = PAGE_HEIGHT - MARGIN - 120
    stream_parts = [
        "q 120 0 0 120 50 682 cm /Im1 Do Q",
        f"BT /F1 14 Tf {MARGIN} {y} Td ({_escape(BRAND_NAME + ' — ' + title)}) Tj ET",
    ]
    y -= LINE_HEIGHT * 2
    stream_parts.append(f"BT /F1 {FONT_SIZE} Tf {MARGIN} {y} Td 0 Tc ({_escape(wrapped[0])}) Tj ET" if wrapped else "")
    body = []
    for line in wrapped:
        body.append(f"BT /F1 {FONT_SIZE} Tf {MARGIN} {y} Td ({_escape(line)}) Tj ET")
        y -= LINE_HEIGHT
        if y < MARGIN:
            break  # Single page for v1; a quotation this long should be trimmed anyway.
    content = ("\n".join([*stream_parts[:2], *body])).encode("latin-1", "replace")
    compressed = zlib.compress(content)

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> "
            b"/XObject << /Im1 6 0 R >> >> "
            b"/MediaBox [0 0 %d %d] /Contents 5 0 R >>" % (PAGE_WIDTH, PAGE_HEIGHT)
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(compressed) + compressed + b"\nendstream",
        (
            b"<< /Type /XObject /Subtype /Image /Width 1254 /Height 1254 "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length %d >>\nstream\n"
            % len(_logo_jpeg())
            + _logo_jpeg()
            + b"\nendstream"
        ),
    ]

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for i, body_bytes in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body_bytes + b"\nendobj\n"
    xref_offset = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF".encode()
    return bytes(out)


def quotation_lines(lead, quotation=None) -> tuple[str, list[str]]:
    """Build the label/value lines for a Tour & Travel enquiry's quotation from data already on
    the lead and an optional version snapshot — no external call, works fully offline."""
    from apps.organizations.models import Business

    if quotation is None:
        from apps.travel.models import Quotation

        quotation = Quotation.objects.filter(lead=lead).order_by("-version").first()

    business = Business.current()
    travel = getattr(lead, "travel", None)
    lines = [
        f"{business.name if business else 'Quotation'}",
        "",
        f"Customer: {lead.customer.name}",
        f"Phone: {lead.customer.phone}",
        "",
    ]
    if travel:
        lines += [
            f"Destination: {travel.destination}",
            f"Departure city: {travel.departure_city or '-'}",
            f"Travel dates: {travel.travel_start or '-'} to {travel.travel_end or '-'}",
            f"Travellers: {travel.travellers}",
        ]
        if quotation is not None:
            lines += [
                f"Quotation: v{quotation.version}",
                f"Status: {quotation.get_status_display()}",
                f"Valid until: {quotation.valid_until}",
                f"Subtotal: {quotation.currency} {quotation.subtotal}",
                f"Discount: {quotation.currency} {quotation.discount}",
                f"Tax: {quotation.currency} {quotation.tax}",
                f"Grand total: {quotation.currency} {quotation.grand_total}",
            ]
            if quotation.inclusions:
                lines += ["", "Inclusions:", quotation.inclusions]
            if quotation.exclusions:
                lines += ["", "Exclusions:", quotation.exclusions]
            if quotation.terms:
                lines += ["", "Terms:", quotation.terms]
        elif travel.quoted_amount:
            lines.append(f"Quoted amount: {travel.quote_currency} {travel.quoted_amount}")
        if travel.package_requirements:
            lines += ["", "Package: " + travel.package_requirements]
        if travel.itinerary_notes:
            lines += ["", "Itinerary notes: " + travel.itinerary_notes]
    else:
        lines.append(f"Requirement: {lead.requirement}")
        if lead.expected_value:
            lines.append(f"Expected value: {lead.expected_value}")
    lines += ["", f"Prepared by: {lead.assigned_to}"]
    return f"Quotation — {lead.customer.name}", lines


def render_quotation_pdf(lead, quotation=None) -> bytes:
    title, lines = quotation_lines(lead, quotation)
    return render_lines_to_pdf(title, lines)
