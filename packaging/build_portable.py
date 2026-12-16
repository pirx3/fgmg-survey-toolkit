"""Build a portable FGMG Survey Toolkit distribution folder and `.zip` archive via PyInstaller."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from pathlib import Path

from fgmg_survey_toolkit import __version__

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = PROJECT_ROOT / "packaging" / "fgmg_survey_toolkit.spec"
DIST_ROOT = PROJECT_ROOT / "dist"
BUNDLE_DIR = DIST_ROOT / "FGMG-Survey-Toolkit"

_PORTABLE_README = f"""FGMG Survey Toolkit v{__version__} — Portable Edition
======================================================

No installation or administrator privileges required.

Quick Start (Windows):
  1. Unzip this folder anywhere on your PC (e.g. C:\\Tools\\FGMG-Survey-Toolkit\\).
  2. Double-click `FGMG-Survey-Toolkit.exe` to open the desktop application.
  3. For batch terminal processing, double-click `open_cli_shell.bat` or run:
       fgmg-survey.exe --help
       fgmg-survey.exe svp-report <folder> --project-file <project.toml>

Inside the GUI, click "Help / Guide" for project folder layout, TOML config examples,
legacy Setup.txt import instructions, and CLI quick reference.
See `CHANGELOG.md` in this folder for full release notes and version history.
"""

_OPEN_CLI_BAT = """@echo off
set "PATH=%~dp0;%PATH%"
echo FGMG Survey Toolkit CLI ready. Try: fgmg-survey --help
cmd /k
"""


def _platform_tag() -> str:
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    if sys_name == "windows":
        return "win64" if "64" in arch else arch
    return f"{sys_name}-{arch}"


def build_portable_zip() -> Path:
    """Run PyInstaller and package `dist/FGMG-Survey-Toolkit/` into a versioned portable `.zip`."""
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        str(SPEC_PATH),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=PROJECT_ROOT, check=True)

    if not BUNDLE_DIR.is_dir():
        raise FileNotFoundError(
            f"Expected PyInstaller bundle directory at {BUNDLE_DIR}"
        )

    (BUNDLE_DIR / "README_PORTABLE.txt").write_text(_PORTABLE_README, encoding="utf-8")
    changelog_src = PROJECT_ROOT / "CHANGELOG.md"
    if changelog_src.is_file():
        shutil.copy2(changelog_src, BUNDLE_DIR / "CHANGELOG.md")
    if platform.system().lower() == "windows":
        (BUNDLE_DIR / "open_cli_shell.bat").write_text(_OPEN_CLI_BAT, encoding="utf-8")

    archive_base = DIST_ROOT / f"FGMG-Survey-Toolkit-v{__version__}-{_platform_tag()}"
    zip_path = Path(
        shutil.make_archive(str(archive_base), "zip", DIST_ROOT, "FGMG-Survey-Toolkit")
    )
    print(
        f"Created portable archive: {zip_path} ({zip_path.stat().st_size / (1024 * 1024):.1f} MB)"
    )
    return zip_path


if __name__ == "__main__":
    build_portable_zip()
