"""Write THIRD_PARTY_NOTICES.md for the runtime dependencies of a release.

Only packages pinned in the locked runtime requirements file are listed (dev tools are excluded):
    uv run python ops/scripts/third_party_notices.py requirements.txt OUT
"""

import re
import sys
from importlib.metadata import distributions


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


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


def runtime_names(requirements_path: str) -> set[str]:
    names = set()
    with open(requirements_path, encoding="utf-8") as fh:
        for line in fh:
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==", line.strip())
            if m:
                names.add(_norm(m.group(1)))
    return names


def main(requirements_path: str, out_path: str) -> None:
    wanted = runtime_names(requirements_path)
    rows = sorted(
        {(d.metadata["Name"], d.version, license_of(d)) for d in distributions() if _norm(d.metadata["Name"]) in wanted}
    )
    missing = wanted - {_norm(r[0]) for r in rows}
    if missing:
        raise SystemExit(f"Not installed, cannot read licence metadata: {sorted(missing)}")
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
    main(sys.argv[1], sys.argv[2])
