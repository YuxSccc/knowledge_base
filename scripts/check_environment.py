#!/usr/bin/env python3
"""Check local runtime dependencies for the personal knowledge base.

This script is intentionally separate from the `kb` CLI: it validates the
developer/runtime environment without implying that environment setup is a
knowledge-base operation.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    required: bool = True


def _cmd_version(command: str, *args: str) -> str:
    path = shutil.which(command)
    if not path:
        return ""
    try:
        completed = subprocess.run(
            [path, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except Exception as exc:  # pragma: no cover - defensive environment check
        return f"{path} ({exc})"
    text = (completed.stdout or completed.stderr).strip().splitlines()
    return text[0] if text else path


def check_command(name: str, command: str, version_arg: str = "--version", *, required: bool = True) -> CheckResult:
    version = _cmd_version(command, version_arg)
    if version:
        return CheckResult(name=name, ok=True, detail=version, required=required)
    return CheckResult(name=name, ok=False, detail=f"missing command: {command}", required=required)


def check_python_package(name: str, module: str, *, required: bool = True) -> CheckResult:
    code = f"import {module}; print(getattr({module}, '__version__', 'installed'))"
    completed = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
        timeout=8,
    )
    if completed.returncode == 0:
        return CheckResult(name=name, ok=True, detail=completed.stdout.strip() or "installed", required=required)
    return CheckResult(name=name, ok=False, detail=f"missing python package/module: {module}", required=required)


def check_file(name: str, path: Path, *, required: bool = True) -> CheckResult:
    if path.exists():
        return CheckResult(name=name, ok=True, detail=str(path.relative_to(ROOT)), required=required)
    return CheckResult(name=name, ok=False, detail=f"missing file: {path.relative_to(ROOT)}", required=required)


def check_xhs_install() -> list[CheckResult]:
    vendor = ROOT / "vendors" / "xhs_replay_downloader"
    results = [
        check_file("xhs package-lock", vendor / "package-lock.json"),
        check_command("node", "node", "--version", required=False),
        check_command("npm", "npm", "--version", required=False),
    ]
    playwright_dir = vendor / "node_modules" / "playwright"
    results.append(
        CheckResult(
            name="xhs npm dependencies",
            ok=playwright_dir.exists(),
            detail="installed" if playwright_dir.exists() else "run: bash scripts/setup_xhs_downloader.sh",
            required=False,
        )
    )
    return results


def check_elasticsearch() -> CheckResult:
    url = os.getenv("KB_ES_URL", "http://127.0.0.1:9200").rstrip("/")
    request = Request(url, method="GET")
    try:
        with urlopen(request, timeout=3) as response:  # noqa: S310 - local/dev diagnostic URL
            return CheckResult("elasticsearch", True, f"{url} -> HTTP {response.status}", required=False)
    except URLError as exc:
        return CheckResult("elasticsearch", False, f"{url} unavailable ({exc})", required=False)
    except Exception as exc:  # pragma: no cover - defensive environment check
        return CheckResult("elasticsearch", False, f"{url} unavailable ({exc})", required=False)


def collect_checks(include_optional: bool) -> list[CheckResult]:
    checks = [
        check_command("ffmpeg", "ffmpeg", "-version"),
        check_command("ffprobe", "ffprobe", "-version"),
        check_python_package("fastapi", "fastapi"),
        check_python_package("httpx", "httpx"),
        check_python_package("pdfplumber", "pdfplumber"),
        check_python_package("pymupdf", "fitz"),
    ]
    if include_optional:
        checks.extend(
            [
                check_command("tesseract", "tesseract", "--version", required=False),
                check_elasticsearch(),
                *check_xhs_install(),
            ]
        )
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Check local project runtime dependencies.")
    parser.add_argument("--required-only", action="store_true", help="Only check required core dependencies.")
    args = parser.parse_args()

    checks = collect_checks(include_optional=not args.required_only)
    width = max(len(check.name) for check in checks)
    failed_required = False
    for check in checks:
        marker = "OK" if check.ok else ("MISSING" if check.required else "OPTIONAL")
        print(f"{marker:8} {check.name:<{width}}  {check.detail}")
        if check.required and not check.ok:
            failed_required = True
    return 1 if failed_required else 0


if __name__ == "__main__":
    raise SystemExit(main())
