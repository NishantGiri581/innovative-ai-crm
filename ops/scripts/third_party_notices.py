"""Write THIRD_PARTY_NOTICES.md from the wheels actually bundled in a release, and enforce the licence policy.

    python3 ops/scripts/third_party_notices.py WHEELS_DIR OUT

* Lists every bundled Python package with the licence its metadata declares (so the list matches exactly what
  ships: no dev tools, no packages for other platforms).
* Lists the native libraries bundled inside binary wheels (e.g. psycopg-binary's libpq/OpenSSL/Kerberos).
* Appends the FULL licence texts: copied byte-for-byte from each wheel's licence files, plus the vendored texts in
  ops/licenses/ for native libraries (from the SPDX licence list).
* Fails (exit 1) if a package's licence is unknown or outside the allowed list, or if a binary wheel bundles a
  native library that is not in NATIVE_LIBS below — a release never ships something nobody has checked.
"""

from __future__ import annotations

import re
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

LICENSE_DIR = Path(__file__).resolve().parent.parent / "licenses"

# Licences allowed in the bundle (as declared in package metadata). Copyleft is limited to LGPL libraries that
# are shipped unmodified and loaded dynamically (psycopg).
ALLOWED = {
    "BSD-3-Clause", "BSD-2-Clause", "BSD License", "MIT", "MIT License", "Apache-2.0",
    "Apache Software License", "Apache-2.0 OR BSD-2-Clause", "PSF-2.0", "Python Software Foundation License",
    "LGPL-3.0-only", "GNU Lesser General Public License v3 (LGPLv3)",
}  # fmt: skip

# Native libraries found in binary wheels' *.libs/ folders: file-name prefix → (component, licence, text file or
# None, upstream licence URL). A text of None means the licence is not in the SPDX list in a form we vendor:
# the upstream link is given and the item is listed for review before publishing.
NATIVE_LIBS = {
    "libpq": ("libpq (PostgreSQL client library)", "PostgreSQL", "PostgreSQL.txt",
              "https://www.postgresql.org/about/licence/"),
    "libssl": ("OpenSSL 3 (libssl)", "Apache-2.0", "Apache-2.0.txt", "https://www.openssl.org/source/license.html"),
    "libcrypto": ("OpenSSL 3 (libcrypto)", "Apache-2.0", "Apache-2.0.txt",
                  "https://www.openssl.org/source/license.html"),
    "libcrypt": ("libxcrypt", "LGPL-2.1-or-later", "LGPL-2.1-or-later.txt",
                 "https://github.com/besser82/libxcrypt/blob/develop/COPYING.LIB"),
    "libkeyutils": ("keyutils library", "LGPL-2.1-or-later", "LGPL-2.1-or-later.txt",
                    "https://git.kernel.org/pub/scm/linux/kernel/git/dhowells/keyutils.git/tree/LICENCE.LGPL"),
    "libldap": ("OpenLDAP (libldap)", "OLDAP-2.8", "OLDAP-2.8.txt", "https://www.openldap.org/software/release/license.html"),
    "liblber": ("OpenLDAP (liblber)", "OLDAP-2.8", "OLDAP-2.8.txt", "https://www.openldap.org/software/release/license.html"),
    "libgssapi_krb5": ("MIT Kerberos (libgssapi_krb5)", "MIT Kerberos licence (MIT-style)", None,
                       "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libkrb5": ("MIT Kerberos (libkrb5)", "MIT Kerberos licence (MIT-style)", None,
                "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libkrb5support": ("MIT Kerberos (libkrb5support)", "MIT Kerberos licence (MIT-style)", None,
                       "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libk5crypto": ("MIT Kerberos (libk5crypto)", "MIT Kerberos licence (MIT-style)", None,
                    "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libcom_err": ("com_err (from MIT Kerberos / e2fsprogs)", "MIT-style", None,
                   "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libsasl2": ("Cyrus SASL", "BSD-style (CMU)", None, "https://github.com/cyrusimap/cyrus-sasl/blob/master/COPYING"),
}  # fmt: skip

LICENSE_FILE = re.compile(r"\.dist-info/(licenses/.+|LICEN[CS]E[^/]*|COPYING[^/]*|NOTICE[^/]*)$", re.I)


def license_of(meta) -> str:
    expr = meta.get("License-Expression")
    if expr:
        return expr
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    text = (meta.get("License") or "").strip().splitlines()
    return text[0][:80] if text else "UNKNOWN"


def read_wheel(path: Path):
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        meta = Parser().parsestr(zf.read(next(n for n in names if n.endswith(".dist-info/METADATA"))).decode("utf-8"))
        texts = [(n.split(".dist-info/", 1)[1], zf.read(n).decode("utf-8", "replace")) for n in names
                 if LICENSE_FILE.search(n) and not n.endswith("/")]  # fmt: skip
        libs = sorted({Path(n).name for n in names if re.search(r"\.libs/[^/]+\.so", n)})
    return meta, texts, libs


def native_key(filename: str) -> str:
    """libgssapi_krb5-923083ce.so.2.2 → libgssapi_krb5"""
    return re.sub(r"(-[0-9a-f]{8})?\.so.*$", "", filename)


def build(wheels_dir: str) -> tuple[str, list[str]]:
    wheels = sorted(Path(wheels_dir).glob("*.whl"))
    if not wheels:
        raise SystemExit(f"No wheels found in {wheels_dir}")
    errors, packages, natives = [], [], {}
    for path in wheels:
        meta, texts, libs = read_wheel(path)
        name, version, lic = meta["Name"], meta["Version"], license_of(meta)
        if lic not in ALLOWED:
            errors.append(f"{name} {version}: licence {lic!r} is not in the allowed list")
        if not texts:
            errors.append(f"{name} {version}: wheel contains no licence file")
        packages.append((name, version, lic, texts))
        for lib in libs:
            key = native_key(lib)
            if key not in NATIVE_LIBS:
                errors.append(f"{name}: bundles native library {lib} that is not reviewed (add it to NATIVE_LIBS)")
            else:
                natives.setdefault(key, set()).add(name)
    packages.sort(key=lambda p: p[0].lower())

    out = [
        "# Third-party notices — Innovative Ai CRM",
        "",
        "This release bundles the components below. Their licences are reproduced in full at the end of this file.",
        "",
        "## Python packages (in `wheels/`)",
        "",
        "| Package | Version | Licence |",
        "|---|---|---|",
        *[f"| {n} | {v} | {lic} |" for n, v, lic, _ in packages],
        "",
        "psycopg is LGPL-3.0: it is shipped unmodified as a separate wheel and loaded dynamically; its source is",
        "available at https://github.com/psycopg/psycopg.",
        "",
    ]
    review = []
    if natives:
        out += [
            "## Native libraries inside binary wheels",
            "",
            "| Library | Shipped in | Licence | Upstream licence |",
            "|---|---|---|---|",
        ]
        for key in sorted(natives):
            component, lic, text, url = NATIVE_LIBS[key]
            out.append(f"| {component} | {', '.join(sorted(natives[key]))} | {lic} | {url} |")
            if text is None:
                review.append(component)
        out.append("")
    out += [
        "## Not bundled",
        "",
        "Installed from Ubuntu packages on the server, under their own licences: Python 3.12 (PSF-2.0),",
        "PostgreSQL 16 (PostgreSQL), Caddy 2 (Apache-2.0), GnuPG (GPL-3.0-or-later; run as a separate program).",
        "",
        "---",
        "",
        "# Licence texts",
        "",
    ]
    for name, version, _lic, texts in packages:
        for fname, text in texts:
            out += [f"## {name} {version} — {fname}", "", "```text", text.rstrip(), "```", ""]
    seen = set()
    for key in sorted(natives):
        component, lic, text, url = NATIVE_LIBS[key]
        if text and text not in seen:
            seen.add(text)
            body = (LICENSE_DIR / text).read_text(encoding="utf-8")
            users = ", ".join(NATIVE_LIBS[k][0] for k in sorted(natives) if NATIVE_LIBS[k][2] == text)
            out += [f"## {lic} — {users}", "", "```text", body.rstrip(), "```", ""]
    if review:
        out += [
            "## Licences referenced by link",
            "",
            "The texts for these components are published upstream at the links in the table above: "
            + ", ".join(review)
            + ".",
            "",
        ]
    return "\n".join(out), errors + ([f"REVIEW: licence text by link only for: {', '.join(review)}"] if review else [])


def main(wheels_dir: str, out_path: str) -> None:
    text, problems = build(wheels_dir)
    blocking = [p for p in problems if not p.startswith("REVIEW:")]
    for p in problems:
        print(("WARNING " if p.startswith("REVIEW:") else "ERROR ") + p, file=sys.stderr)
    if blocking:
        raise SystemExit("Licence check failed — the release was not built.")
    Path(out_path).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
