"""Write THIRD_PARTY_NOTICES.md from the wheels actually bundled in a release, and enforce the licence policy.

    python3 ops/scripts/third_party_notices.py WHEELS_DIR OUT

* Lists every bundled Python package with the licence its metadata declares (so the list matches exactly what
  ships: no dev tools, no packages for other platforms).
* Lists the native libraries bundled inside binary wheels (e.g. psycopg-binary's libpq/OpenSSL/Kerberos).
* Appends the FULL licence texts: copied from each wheel's licence files (text decoded as UTF-8), plus the
  vendored texts in ops/licenses/ for native libraries (upstream NOTICE/COPYRIGHT files and SPDX licence texts),
  and the GPL-3.0 text whenever an LGPL-3.0 package ships (LGPL-3.0 §4(b)).
* Fails (exit 1) if a package's licence is unknown or not allowed for that package, if a wheel has no licence
  file, or if a binary wheel bundles a native library that is not in NATIVE_LIBS (or has no vendored text) —
  a release never ships something nobody has checked.
"""

from __future__ import annotations

import re
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

LICENSE_DIR = Path(__file__).resolve().parent.parent / "licenses"

# Permissive licences allowed for any package (exact SPDX expressions as declared in metadata).
ALLOWED = {"BSD-3-Clause", "BSD-2-Clause", "MIT", "Apache-2.0", "Apache-2.0 OR BSD-2-Clause", "PSF-2.0"}
# Reviewed per package: vague trove classifiers, and LGPL (psycopg only: shipped unmodified, loaded dynamically).
PACKAGE_LICENCES = {
    "psycopg": {"LGPL-3.0-only"},
    "psycopg-binary": {"LGPL-3.0-only"},
    "gunicorn": {"MIT License"},  # classifier; LICENSE file is MIT
    "sqlparse": {"BSD License"},  # classifier; LICENSE file is BSD-3-Clause
}

# Native libraries found in binary wheels' *.libs/ folders: file-name prefix → (component, licence, vendored text
# files in ops/licenses/, upstream licence URL). Texts are upstream NOTICE/COPYRIGHT files (with the copyright
# statements the licences require) and SPDX licence texts.
NATIVE_LIBS = {
    "libpq": ("libpq (PostgreSQL client library)", "PostgreSQL", ("postgresql-COPYRIGHT.txt",),
              "https://www.postgresql.org/about/licence/"),
    "libssl": ("OpenSSL 3 (libssl)", "Apache-2.0", ("Apache-2.0.txt",), "https://www.openssl.org/source/license.html"),
    "libcrypto": ("OpenSSL 3 (libcrypto)", "Apache-2.0", ("Apache-2.0.txt",),
                  "https://www.openssl.org/source/license.html"),
    "libcrypt": ("libxcrypt / libcrypt", "LGPL-2.1-or-later", ("LGPL-2.1-or-later.txt",),
                 "https://github.com/besser82/libxcrypt/blob/develop/COPYING.LIB"),
    "libkeyutils": ("keyutils library", "LGPL-2.1-or-later", ("LGPL-2.1-or-later.txt",),
                    "https://git.kernel.org/pub/scm/linux/kernel/git/dhowells/keyutils.git/tree/LICENCE.LGPL"),
    "libldap": ("OpenLDAP (libldap)", "OLDAP-2.8", ("openldap-COPYRIGHT.txt", "OLDAP-2.8.txt"), "https://www.openldap.org/software/release/license.html"),
    "liblber": ("OpenLDAP (liblber)", "OLDAP-2.8", ("openldap-COPYRIGHT.txt", "OLDAP-2.8.txt"), "https://www.openldap.org/software/release/license.html"),
    "libgssapi_krb5": ("MIT Kerberos (libgssapi_krb5)", "MIT Kerberos licence (MIT-style)", ("krb5-NOTICE.txt",),
                       "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libkrb5": ("MIT Kerberos (libkrb5)", "MIT Kerberos licence (MIT-style)", ("krb5-NOTICE.txt",),
                "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libkrb5support": ("MIT Kerberos (libkrb5support)", "MIT Kerberos licence (MIT-style)", ("krb5-NOTICE.txt",),
                       "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libk5crypto": ("MIT Kerberos (libk5crypto)", "MIT Kerberos licence (MIT-style)", ("krb5-NOTICE.txt",),
                    "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libcom_err": ("com_err (from MIT Kerberos / e2fsprogs)", "MIT-style (MIT SIPB)", ("com_err-NOTICE.txt",),
                   "https://web.mit.edu/kerberos/krb5-latest/doc/mitK5license.html"),
    "libsasl2": ("Cyrus SASL", "BSD-style (CMU)", ("cyrus-sasl-COPYING.txt",), "https://github.com/cyrusimap/cyrus-sasl/blob/master/COPYING"),
}  # fmt: skip

# Libraries whose licence depends on the major version: only this soname is reviewed (e.g. OpenSSL 1.1 would be
# under the OpenSSL/SSLeay licence, not Apache-2.0).
REQUIRED_SONAME = {"libssl": ".so.3", "libcrypto": ".so.3"}
GPL3 = "GPL-3.0-only.txt"
# LGPL-2.1 object code needs the corresponding source: where the shipped build comes from.
LGPL21_SOURCE = (
    "The LGPL-2.1 libraries above (libxcrypt/libcrypt, keyutils) are shipped unmodified inside the psycopg-binary "
    "wheel, built by the psycopg project from the distribution packages of its manylinux build image. Build "
    "recipe: https://github.com/psycopg/psycopg/tree/master/tools/ci (psycopg-binary {version}). Upstream "
    "sources: https://github.com/besser82/libxcrypt and "
    "https://git.kernel.org/pub/scm/linux/kernel/git/dhowells/keyutils.git. A copy of the exact sources is "
    "available from the supplier of this release on request."
)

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
        meta_name = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
        if meta_name is None:
            raise SystemExit(f"{path.name}: not a valid wheel (no .dist-info/METADATA)")
        meta = Parser().parsestr(zf.read(meta_name).decode("utf-8"))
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
        if lic not in ALLOWED and lic not in PACKAGE_LICENCES.get(name.lower(), set()):
            errors.append(f"{name} {version}: licence {lic!r} is not in the allowed list for this package")
        if not texts:
            errors.append(f"{name} {version}: wheel contains no licence file")
        packages.append((name, version, lic, texts))
        for lib in libs:
            key = native_key(lib)
            if key not in NATIVE_LIBS:
                errors.append(f"{name}: bundles native library {lib} that is not reviewed (add it to NATIVE_LIBS)")
            elif key in REQUIRED_SONAME and REQUIRED_SONAME[key] not in lib:
                errors.append(f"{name}: {lib} is not the reviewed major version ({REQUIRED_SONAME[key]})")
            else:
                natives.setdefault(key, set()).add(name)
    for key in natives:
        for text in NATIVE_LIBS[key][2]:
            if not (LICENSE_DIR / text).is_file():
                errors.append(f"{NATIVE_LIBS[key][0]}: licence text ops/licenses/{text} is missing")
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
    if natives:
        out += [
            "## Native libraries inside binary wheels",
            "",
            "| Library | Shipped in | Licence | Upstream licence |",
            "|---|---|---|---|",
        ]
        for key in sorted(natives):
            component, lic, _texts, url = NATIVE_LIBS[key]
            out.append(f"| {component} | {', '.join(sorted(natives[key]))} | {lic} | {url} |")
        out.append("")
        if any(NATIVE_LIBS[k][1] == "LGPL-2.1-or-later" for k in natives):
            binary = next((v for n, v, _l, _t in packages if n.lower() == "psycopg-binary"), "?")
            out += ["### Source for the LGPL-2.1 libraries", "", LGPL21_SOURCE.format(version=binary), ""]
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
        for text in NATIVE_LIBS[key][2]:
            if text in seen or not (LICENSE_DIR / text).is_file():
                continue
            seen.add(text)
            body = (LICENSE_DIR / text).read_text(encoding="utf-8")
            users = ", ".join(NATIVE_LIBS[k][0] for k in sorted(natives) if text in NATIVE_LIBS[k][2])
            out += [f"## {text.removesuffix('.txt')} — {users}", "", "```text", body.rstrip(), "```", ""]
    if any(lic.startswith("LGPL-3.0") for _n, _v, lic, _t in packages):
        body = (LICENSE_DIR / GPL3).read_text(encoding="utf-8")
        out += [
            "## GPL-3.0 — referenced by LGPL-3.0 (psycopg, psycopg-binary)",
            "",
            "```text",
            body.rstrip(),
            "```",
            "",
        ]
    return "\n".join(out), errors


def main(wheels_dir: str, out_path: str) -> None:
    text, problems = build(wheels_dir)
    for p in problems:
        print("ERROR " + p, file=sys.stderr)
    if problems:
        raise SystemExit("Licence check failed — the release was not built.")
    Path(out_path).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
