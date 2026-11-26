"""The release licence gate (ops/scripts/third_party_notices.py) on small fake wheels."""

import importlib.util
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "ops" / "scripts" / "third_party_notices.py"
spec = importlib.util.spec_from_file_location("third_party_notices", SCRIPT)
notices = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notices)


def wheel(folder, name, version, licence, *, license_text="Permission is hereby granted...", libs=()):
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        meta = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\nLicense-Expression: {licence}\n"
        zf.writestr(f"{name}-{version}.dist-info/METADATA", meta)
        if license_text is not None:
            zf.writestr(f"{name}-{version}.dist-info/licenses/LICENSE", license_text)
        for lib in libs:
            zf.writestr(f"{name}.libs/{lib}", b"\x7fELF")
    return path


def test_full_licence_texts_and_native_libraries_are_included(tmp_path):
    wheel(tmp_path, "goodpkg", "1.0", "MIT", license_text="MIT text for goodpkg")
    wheel(tmp_path, "psycopg-binary", "2.0", "LGPL-3.0-only", libs=["libpq-e9b5c9ac.so.5.18", "libssl-6a9b88ec.so.3"])
    text, problems = notices.build(str(tmp_path))
    assert not problems, problems
    assert "| goodpkg | 1.0 | MIT |" in text and "MIT text for goodpkg" in text
    assert "libpq (PostgreSQL client library)" in text and "OpenSSL 3 (libssl)" in text
    # Vendored texts for native libraries are reproduced in full.
    assert "PostgreSQL Database Management System" in text and "Apache License" in text
    # LGPL-3.0 (psycopg-binary) pulls in the GPL-3.0 text too (LGPL-3.0 §4(b)).
    assert "GNU GENERAL PUBLIC LICENSE" in text


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"licence": "GPL-3.0-only"}, "not in the allowed list"),
        ({"licence": "MIT", "license_text": None}, "no licence file"),
        ({"licence": "MIT", "libs": ["libmystery-12345678.so.1"]}, "not reviewed"),
    ],
)
def test_release_is_refused_for_unchecked_licences(tmp_path, kwargs, message):
    licence = kwargs.pop("licence")
    wheel(tmp_path, "pkg", "1.0", licence, **kwargs)
    _text, problems = notices.build(str(tmp_path))
    assert any(message in p for p in problems)
    with pytest.raises(SystemExit, match="Licence check failed"):
        notices.main(str(tmp_path), str(tmp_path / "OUT.md"))
    assert not (tmp_path / "OUT.md").exists()


def test_every_vendored_licence_text_exists():
    for _component, _lic, texts, _url in notices.NATIVE_LIBS.values():
        for text in texts:
            assert (notices.LICENSE_DIR / text).is_file(), text
    assert (notices.LICENSE_DIR / notices.GPL3).is_file()


def test_lgpl_not_allowed_for_an_unreviewed_package(tmp_path):
    """LGPL-3.0 is only reviewed for psycopg/psycopg-binary — any other package stays blocked."""
    wheel(tmp_path, "someotherpkg", "1.0", "LGPL-3.0-only")
    _text, problems = notices.build(str(tmp_path))
    assert any("not in the allowed list for this package" in p for p in problems)


def test_old_openssl_soname_is_refused(tmp_path):
    """Only the reviewed OpenSSL 3 (.so.3) build is accepted; an older libssl must be re-reviewed."""
    wheel(tmp_path, "pkg", "1.0", "MIT", libs=["libssl-6a9b88ec.so.1.1"])
    _text, problems = notices.build(str(tmp_path))
    assert any("not the reviewed major version" in p for p in problems)


def test_lgpl21_source_statement_present_for_libxcrypt(tmp_path):
    wheel(tmp_path, "psycopg-binary", "3.3.9", "LGPL-3.0-only", libs=["libcrypt-bc2db45e.so.1"])
    text, problems = notices.build(str(tmp_path))
    assert not problems, problems
    assert "Source for the LGPL-2.1 libraries" in text
    assert "psycopg-binary 3.3.9" in text


def wheel_with_metadata(folder, name, version, metadata_extra, *, license_text="text", top_level=False):
    """Like wheel(), but writes METADATA lines directly (for classifier/License: fallback paths)
    and can place the licence file at the top level (LICENSE) instead of under licenses/."""
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        meta = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n{metadata_extra}"
        zf.writestr(f"{name}-{version}.dist-info/METADATA", meta)
        dest = f"{name}-{version}.dist-info/LICENSE" if top_level else f"{name}-{version}.dist-info/licenses/LICENSE"
        zf.writestr(dest, license_text)
    return path


def test_classifier_licence_fallback(tmp_path):
    """No License-Expression: falls back to the trove classifier (as gunicorn/sqlparse ship today)."""
    wheel_with_metadata(tmp_path, "classifierpkg", "1.0", "Classifier: License :: OSI Approved :: MIT License\n")
    _text, problems = notices.build(str(tmp_path))
    assert any("not in the allowed list for this package" in p for p in problems)  # not pre-approved for this name


def test_top_level_license_file_is_found(tmp_path):
    """A licence file directly under .dist-info/ (not under licenses/) is still picked up."""
    wheel_with_metadata(
        tmp_path, "toplevelpkg", "1.0", "License-Expression: MIT\n", top_level=True, license_text="top-level text"
    )
    text, problems = notices.build(str(tmp_path))
    assert not problems, problems
    assert "top-level text" in text
