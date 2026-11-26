"""Turn a loadtests/results/<stamp>/ folder into a markdown table (stdlib only).

    python3 loadtests/summarize.py loadtests/results/20261126-140000
"""

import json
import re
import sys
from pathlib import Path


def metric(metrics, name, key):
    m = metrics.get(name) or {}
    return m.get("values", m).get(key)


def peak_stats(path):
    cpu, mem = 0.0, 0.0
    if not path.exists():
        return None, None
    for line in path.read_text().splitlines():
        m = re.match(r"([\d.]+)%\s+([\d.]+)(MiB|GiB)", line)
        if m:
            cpu = max(cpu, float(m.group(1)))
            mem = max(mem, float(m.group(2)) * (1024 if m.group(3) == "GiB" else 1))
    return cpu, mem


def fmt(v, digits=0):
    return "—" if v is None else f"{v:,.{digits}f}"


def main(folder):
    out = Path(folder)
    rows = []
    for summary in sorted(out.glob("summary-*.json"), key=lambda p: int(p.stem.split("-")[1])):
        vus = int(summary.stem.split("-")[1])
        metrics = json.loads(summary.read_text())["metrics"]
        cpu, mem = peak_stats(out / f"stats-{vus}.txt")
        failed = metric(metrics, "http_req_failed", "value")
        checks = metric(metrics, "checks", "value")
        rows.append(
            "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                vus,
                fmt(metric(metrics, "http_reqs", "rate"), 1),
                fmt(metric(metrics, "http_req_duration{kind:read}", "med")),
                fmt(metric(metrics, "http_req_duration{kind:read}", "p(95)")),
                fmt(metric(metrics, "http_req_duration{kind:read}", "p(99)")),
                fmt(metric(metrics, "http_req_duration{kind:write}", "p(95)")),
                fmt(metric(metrics, "http_req_duration{kind:login}", "p(95)")),
                "—" if failed is None else f"{failed * 100:.2f}%",
                "—" if checks is None else f"{checks * 100:.2f}%",
                fmt(cpu) + "%" if cpu is not None else "—",
                fmt(mem) + " MiB" if mem is not None else "—",
            )
        )
    env = (out / "environment.txt").read_text() if (out / "environment.txt").exists() else ""
    print("Environment:\n\n```\n" + env.strip() + "\n```\n")
    print(
        "| VUs | req/s | read p50 ms | read p95 ms | read p99 ms | write p95 ms | login p95 ms | failed | checks ok "
        "| server CPU peak | server RAM peak |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    print("\n".join(rows))


if __name__ == "__main__":
    main(sys.argv[1])
