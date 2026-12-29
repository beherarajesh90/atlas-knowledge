"""Fail the build on a known vulnerability in a locked dependency, unless the dated ignore list
names it.

Needs pip-audit installed and npm on the path. Run from anywhere: python infra/ci/audit.py
"""

import datetime
import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IGNORE = ROOT / "infra" / "ci" / "audit-ignore.txt"

Finding = tuple[set[str], str]  # every name the advisory goes by, and a line to print


def ignored(today: datetime.date) -> set[str]:
    names = set()
    for line in IGNORE.read_text("utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(maxsplit=2)
        if len(parts) < 3:
            raise SystemExit(f"audit-ignore.txt needs an id, a date and a reason: {line!r}")
        if datetime.date.fromisoformat(parts[1]) >= today:
            names.add(parts[0])
    return names


def run(command: list[str], cwd: Path) -> dict:  # type: ignore[type-arg]
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    try:
        return json.loads(done.stdout)  # type: ignore[no-any-return]
    except ValueError:
        raise SystemExit(f"{command[0]} gave no report:\n{done.stderr[-2000:]}") from None


def python_findings() -> Iterator[Finding]:
    report = run(
        [sys.executable, "-m", "pip_audit", "--requirement", "requirements.lock", "--no-deps",
         "--disable-pip", "--format", "json", "--progress-spinner", "off"],
        ROOT / "apps" / "api",
    )
    for dep in report["dependencies"]:
        if "skip_reason" in dep:  # not checked is not the same as fine
            yield {dep["name"]}, f"{dep['name']}: not checked, {dep['skip_reason']}"
        for v in dep.get("vulns", []):
            yield {v["id"], *v.get("aliases", [])}, f"{dep['name']} {dep['version']}: {v['id']}"


def npm_findings() -> Iterator[Finding]:
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("npm is not on the path")
    report = run([npm, "audit", "--omit=dev", "--json"], ROOT / "apps" / "web")
    if "vulnerabilities" not in report:
        raise SystemExit(f"npm audit failed: {report.get('message') or report.get('error')}")
    for name, entry in report["vulnerabilities"].items():
        for via in entry["via"]:
            if isinstance(via, dict):  # a string names another package in this same report
                advisory = via["url"].rsplit("/", 1)[-1]
                yield {advisory}, f"{name}: {advisory} {via.get('title', '')}"


def main() -> int:
    skip = ignored(datetime.date.today())
    bad = [line for names, line in [*python_findings(), *npm_findings()] if not names & skip]
    for line in bad:
        print(line)
    print(f"{len(bad)} findings not on the ignore list")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
