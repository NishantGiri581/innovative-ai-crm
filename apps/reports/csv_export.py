"""Permission-scoped CSV exports with spreadsheet formula escaping."""

from __future__ import annotations

import csv

from django.http import StreamingHttpResponse
from django.utils import timezone

MAX_EXPORT_ROWS = 50_000
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")


def safe_cell(value) -> str:
    """Neutralise spreadsheet formulas (CSV injection): prefix risky cells with an apostrophe.

    Phone numbers such as +91… are therefore exported as '+91…, which spreadsheets show as text.
    """
    if value is None:
        return ""
    text = str(value)
    if text.lstrip(" ").startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


class _Echo:
    def write(self, value):
        return value


def stream_csv(filename: str, header: list[str], rows) -> StreamingHttpResponse:
    writer = csv.writer(_Echo())

    def generate():
        yield "﻿"  # BOM so Excel opens UTF-8 (₹, names) correctly
        yield writer.writerow(header)
        for row in rows:
            yield writer.writerow([safe_cell(v) for v in row])

    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    response = StreamingHttpResponse(generate(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}-{stamp}.csv"'
    response["Cache-Control"] = "no-store"
    return response
