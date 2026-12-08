# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec building portable DataPlotter GUI + CLI sharing one `_internal/` folder."""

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
    *collect_submodules("dataplotter_qt"),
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
    [str(SRC_ROOT / "dataplotter_qt" / "gui" / "app.py")],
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
    [str(SRC_ROOT / "dataplotter_qt" / "cli.py")],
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
    (a_gui, "DataPlotter", "DataPlotter"),
    (a_cli, "dataplotter-cli", "dataplotter-cli"),
)

pyz_gui = PYZ(a_gui.pure)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="DataPlotter",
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
    name="dataplotter-cli",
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
    name="DataPlotter",
)
