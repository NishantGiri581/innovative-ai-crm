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
    wheel(tmp_path, "binpkg", "2.0", "LGPL-3.0-only", libs=["libpq-e9b5c9ac.so.5.18", "libssl-6a9b88ec.so.3"])
    text, problems = notices.build(str(tmp_path))
    assert not [p for p in problems if not p.startswith("REVIEW:")]
    assert "| goodpkg | 1.0 | MIT |" in text and "MIT text for goodpkg" in text
    assert "libpq (PostgreSQL client library)" in text and "OpenSSL 3 (libssl)" in text
    # Vendored texts for native libraries are reproduced in full.
    assert "PostgreSQL Database Management System" in text and "Apache License" in text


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
    for _component, _lic, text, _url in notices.NATIVE_LIBS.values():
        if text:
            assert (notices.LICENSE_DIR / text).is_file(), text
