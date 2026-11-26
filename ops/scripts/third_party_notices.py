"""Write THIRD_PARTY_NOTICES.md from the wheels actually bundled in a release.

Reads each wheel's METADATA, so the list matches exactly what ships (no dev tools,
no platform-specific packages that are not bundled):
    python3 ops/scripts/third_party_notices.py WHEELS_DIR OUT
"""

import sys
import zipfile
from email.parser import Parser
from pathlib import Path


def license_of(meta) -> str:
    expr = meta.get("License-Expression")
    if expr:
        return expr
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    text = (meta.get("License") or "").strip().splitlines()
    return text[0][:80] if text else "UNKNOWN — check upstream"


def wheel_metadata(path: Path):
    with zipfile.ZipFile(path) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        return Parser().parsestr(zf.read(name).decode("utf-8"))


def main(wheels_dir: str, out_path: str) -> None:
    rows = sorted(
        {(m["Name"], m["Version"], license_of(m)) for m in map(wheel_metadata, Path(wheels_dir).glob("*.whl"))},
        key=lambda r: r[0].lower(),
    )
    if not rows:
        raise SystemExit(f"No wheels found in {wheels_dir}")
    lines = [
        "# Third-party notices — Innovative Ai CRM",
        "",
        "Runtime Python packages bundled in this release, with the licence each package declares.",
        "Full licence texts are inside each wheel (`*.dist-info/`) in the `wheels/` directory.",
        "",
        "| Package | Version | Licence |",
        "|---|---|---|",
        *[f"| {n} | {v} | {lic} |" for n, v, lic in rows],
        "",
        "Not bundled (installed from the operating system): Python, PostgreSQL (PostgreSQL License).",
        "psycopg is LGPL-3.0: it is shipped unmodified as a separate wheel and loaded dynamically;",
        "its source is available at https://github.com/psycopg/psycopg.",
        "The psycopg-binary wheel also contains compiled copies of libpq (PostgreSQL License) and OpenSSL",
        "(Apache-2.0) with their dependencies; their licence files are inside that wheel.",
        "",
    ]
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
