"""Write THIRD_PARTY_NOTICES.md for the runtime dependencies installed in the current environment.

Run with the runtime-only environment:  uv run --no-dev python ops/scripts/third_party_notices.py OUT
"""

import sys
from importlib.metadata import distributions

SKIP = {"pip", "setuptools", "wheel"}


def license_of(dist) -> str:
    meta = dist.metadata
    expr = meta.get("License-Expression")
    if expr:
        return expr
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    text = (meta.get("License") or "").strip().splitlines()
    return text[0][:80] if text else "UNKNOWN — check upstream"


def main(out_path: str) -> None:
    rows = sorted(
        {
            (d.metadata["Name"], d.version, license_of(d))
            for d in distributions()
            if d.metadata["Name"].lower() not in SKIP
        }
    )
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
        "",
    ]
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1])
