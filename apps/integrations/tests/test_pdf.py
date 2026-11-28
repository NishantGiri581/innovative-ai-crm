"""The dependency-free quotation PDF writer. No PDF library is installed in this project (see
Ai.md for why) — these tests check the bytes are structurally a valid, single-page PDF, since
nothing here can simply hand them to a real PDF parser to open."""

from __future__ import annotations

import zlib

import pytest

from apps.integrations.pdf import render_lines_to_pdf, render_quotation_pdf
from conftest import make_customer, make_lead


def test_output_is_a_well_formed_pdf_file():
    data = render_lines_to_pdf("Title", ["line one", "line two"])
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in data
    assert b"/Type /Page" in data
    assert b"/BaseFont /Helvetica" in data


def test_xref_offsets_point_at_the_right_objects():
    data = render_lines_to_pdf("Title", ["a line"])
    xref_start = int(data.rstrip().rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
    xref_table = data[xref_start:]
    assert xref_table.startswith(b"xref\n")
    offset_lines = [line for line in xref_table.split(b"\n") if line.endswith(b" n ")]
    for i, line in enumerate(offset_lines, start=1):
        offset = int(line.split(b" ")[0])
        assert data[offset : offset + len(f"{i} 0 obj".encode())] == f"{i} 0 obj".encode()


def test_content_stream_is_valid_compressed_text_containing_the_wrapped_lines():
    long_line = "word " * 40  # forces word-wrap
    data = render_lines_to_pdf("T", [long_line])
    stream_start = data.index(b"stream\n", data.index(b"5 0 obj")) + len(b"stream\n")
    stream_end = data.index(b"\nendstream", stream_start)
    content = zlib.decompress(data[stream_start:stream_end])
    assert b"Tj" in content
    assert b"word word word" in content


def test_long_text_is_word_wrapped_not_truncated_mid_word():
    data = render_lines_to_pdf("T", ["a " * 50 + "finalword"])
    stream_start = data.index(b"stream\n", data.index(b"5 0 obj")) + len(b"stream\n")
    stream_end = data.index(b"\nendstream", stream_start)
    content = zlib.decompress(data[stream_start:stream_end]).decode("latin-1")
    assert "finalword" in content


def test_parentheses_and_backslashes_are_escaped():
    data = render_lines_to_pdf("T", ["Package (3 nights) \\ transfers"])
    stream_start = data.index(b"stream\n", data.index(b"5 0 obj")) + len(b"stream\n")
    stream_end = data.index(b"\nendstream", stream_start)
    content = zlib.decompress(data[stream_start:stream_end]).decode("latin-1")
    assert r"\(3 nights\)" in content
    assert "\\\\" in content


def test_em_dash_maps_to_its_winansi_byte_not_a_question_mark():
    data = render_lines_to_pdf("Quotation — Test", [])
    stream_start = data.index(b"stream\n", data.index(b"5 0 obj")) + len(b"stream\n")
    stream_end = data.index(b"\nendstream", stream_start)
    content = zlib.decompress(data[stream_start:stream_end])
    assert b"\x97" in content
    assert b"?" not in content


@pytest.mark.django_db
def test_render_quotation_pdf_includes_the_travel_enquirys_own_data(org, travel_pipeline):
    from apps.travel.models import TravelEnquiry

    customer = make_customer("Priya Sharma", "+919988776655", org["branch_a"], org["sales_a"])
    lead = make_lead(customer, travel_pipeline)
    TravelEnquiry.objects.create(lead=lead, destination="Maldives", quoted_amount=150000, quote_shared_on="2026-01-01")

    data = render_quotation_pdf(lead)
    assert data.startswith(b"%PDF")
    stream_start = data.index(b"stream\n", data.index(b"5 0 obj")) + len(b"stream\n")
    stream_end = data.index(b"\nendstream", stream_start)
    content = zlib.decompress(data[stream_start:stream_end]).decode("latin-1")
    assert "Priya Sharma" in content
    assert "Maldives" in content
    assert "150000" in content
