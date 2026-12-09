# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec building portable FGMG Survey Toolkit GUI + CLI sharing one `_internal/` folder."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).parent
SRC_ROOT = PROJECT_ROOT / "src"

common_datas = [
    *collect_data_files("pyproj"),
    *collect_data_files("plotly"),
]
resources_dir = PROJECT_ROOT / "resources"
if resources_dir.is_dir():
    common_datas.append((str(resources_dir), "resources"))

common_hiddenimports = [
    *collect_submodules("fgmg_survey_toolkit"),
    "pyproj.datadir",
    "openpyxl",
]

common_excludes = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtQuick",
    "PySide6.QtQml",
    "tkinter",
    "pytest",
    "mypy",
    "ruff",
]

a_gui = Analysis(
    [str(SRC_ROOT / "fgmg_survey_toolkit" / "gui" / "app.py")],
    pathex=[str(SRC_ROOT)],
    binaries=[],
    datas=common_datas,
    hiddenimports=common_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=common_excludes,
    noarchive=False,
)

a_cli = Analysis(
    [str(SRC_ROOT / "fgmg_survey_toolkit" / "cli.py")],
    pathex=[str(SRC_ROOT)],
    binaries=[],
    datas=common_datas,
    hiddenimports=common_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=common_excludes,
    noarchive=False,
)

MERGE(
    (a_gui, "FGMG-Survey-Toolkit", "FGMG-Survey-Toolkit"),
    (a_cli, "fgmg-survey", "fgmg-survey"),
)

pyz_gui = PYZ(a_gui.pure)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="FGMG-Survey-Toolkit",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

pyz_cli = PYZ(a_cli.pure)
exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="fgmg-survey",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.datas,
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    strip=False,
    upx=False,
    name="FGMG-Survey-Toolkit",
)
