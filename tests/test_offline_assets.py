"""The CRM must run with the internet disconnected: no external assets or calls."""

import re
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
EXTERNAL_REF = re.compile(
    r"""(?:src|href|action)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//|@import\s+["']?(?:https?:)?//""",
    re.I,
)
NETWORK_MODULES = re.compile(
    r"^\s*(?:import|from)\s+(requests|httpx|urllib3|aiohttp|openai|anthropic)\b|urllib\.request", re.M
)


def _files(*patterns):
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            if ".venv" not in path.parts and "staticfiles" not in path.parts:
                yield path


def test_templates_and_static_have_no_external_assets():
    offenders = [
        str(p.relative_to(ROOT))
        for p in _files("templates/**/*.html", "apps/**/templates/**/*.html", "static/**/*.css", "static/**/*.js")
        if EXTERNAL_REF.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_application_code_makes_no_network_calls():
    offenders = [
        str(p.relative_to(ROOT))
        for p in _files("apps/**/*.py", "config/**/*.py")
        if "tests" not in p.parts and NETWORK_MODULES.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []
