"""Tests for Phase 6 UX enhancements (CLI builder, drag-and-drop, recent projects) and packaging."""

from __future__ import annotations

import ast
import importlib.util
import shlex
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from fgmg_survey_toolkit.core.project import BaselineSpec, ProjectConfig
from fgmg_survey_toolkit.gui.app import MainWindow, PathPickerWidget
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_cli_builder_all_six_tools_with_project(tmp_path: Path) -> None:
    proj = tmp_path / "Arctic ISPRA.toml"

    # 1. SVP Report
    cmd_svp = build_cli_command(
        "svp_report",
        {
            "input_path": str(tmp_path / "my svp folder"),
            "output_folder": str(tmp_path / "out dir"),
            "individual_pdfs": True,
            "save_png": True,
            "save_csv": True,
            "save_html": True,
            "save_map": False,
            "offline_html": False,
            "remove_zero_depth": False,
            "max_depth": 120.5,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_svp)
    assert tokens[0:2] == ["fgmg-survey", "svp-report"]
    assert "--project-file" in tokens and str(proj) in tokens
    assert "--individual-pdfs" in tokens
    assert "--png" in tokens
    assert "--no-map" in tokens
    assert "--cdn-html" in tokens
    assert "--keep-zero-depth" in tokens
    assert "--max-depth" in tokens and "120.5" in tokens

    # 2. SVP Comparison
    cmd_cmp = build_cli_command(
        "svp_comparison",
        {
            "primary_path": "/data/cast1.unb",
            "secondary_path": "/data/cast2.s01",
            "plot_residuals": False,
            "save_png": True,
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_cmp)
    assert tokens[0:4] == [
        "fgmg-survey",
        "svp-compare",
        "/data/cast1.unb",
        "/data/cast2.s01",
    ]
    assert "--no-residuals" in tokens
    assert "--png" in tokens

    # 3. DGNSS Verification
    cmd_dgnss = build_cli_command(
        "dgnss_verification",
        {
            "observed_path": "/data/obs.txt",
            "reference_path": "/data/ref.pos",
            "observed_name": "POS MV GNSS",
            "include_histogram": True,
            "dynamic": True,
            "remove_outliers": True,
            "start_time": datetime(2025, 7, 21, 8, 30, 0),
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_dgnss)
    assert tokens[0:2] == ["fgmg-survey", "dgnss-verify"]
    assert "--histogram" in tokens
    assert "--dynamic" in tokens
    assert "--remove-outliers" in tokens
    assert "--start" in tokens and "2025-07-21T08:30:00" in tokens

    # 4. Heading Verification
    cmd_hdg = build_cli_command(
        "heading_verification",
        {
            "position_antenna_path": "/data/pos.pos",
            "vector_antenna_path": "/data/vec.pos",
            "observed_heading_path": "/data/hdg.txt",
            "gnss_system_name": "Trimble-Across (Ant#01-#04)",
            "heading_adjustment_deg": -89.833,
            "hdg_system_name": "Seapath 380-5+",
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_hdg)
    assert tokens[0:2] == ["fgmg-survey", "heading-verify"]
    assert "--baseline" in tokens and "Trimble-Across (Ant#01-#04)" in tokens
    assert "--hdg-adjustment" in tokens and "-89.833" in tokens

    # 5. System Comparison
    cmd_sys = build_cli_command(
        "system_comparison",
        {
            "main_path": "/data/a.txt",
            "reference_path": "/data/b.txt",
            "main_adjustment": 1.25,
            "main_value_col": 4,
            "reference_header_row": 3,
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_sys)
    assert tokens[0:2] == ["fgmg-survey", "system-compare"]
    assert "--main-adj" in tokens and "1.25" in tokens
    assert "--main-val-col" in tokens and "4" in tokens
    assert "--ref-header-row" in tokens and "3" in tokens
    assert "--main-dt-col" not in tokens

    # 6. Weather Plots
    cmd_wx = build_cli_command(
        "weather_plots",
        {
            "excel_path": "/data/BOL.xlsx",
            "sheet_name": "BOL-Weather",
            "recording_interval_hours": 6.0,
            "segment": "Leg 1",
            "start_date": "2025-07-01",
            "end_date": "2025-07-31",
            "save_pdf": True,
            "save_png": True,
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=proj,
    )
    tokens = shlex.split(cmd_wx)
    assert tokens[0:2] == ["fgmg-survey", "weather-plots"]
    assert "--segment" in tokens and "Leg 1" in tokens
    assert "--png" in tokens


def test_cli_builder_without_project_includes_metadata() -> None:
    cmd = build_cli_command(
        "dgnss_verification",
        {
            "observed_path": "/data/obs.txt",
            "reference_path": "/data/ref.pos",
            "vessel": "Arctic",
            "location": "Trapani",
            "project_name": "Seagrass",
            "client_name": "ISPRA",
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
        project_path=None,
    )
    tokens = shlex.split(cmd)
    assert "--project-file" not in tokens
    assert "--vessel" in tokens and "Arctic" in tokens
    assert "--location" in tokens and "Trapani" in tokens
    assert "--project" in tokens and "Seagrass" in tokens
    assert "--client" in tokens and "ISPRA" in tokens


def test_cli_builder_system_comparison_canonical_keys() -> None:
    cmd = build_cli_command(
        "system_comparison",
        {
            "main_path": "/data/a.txt",
            "reference_path": "/data/b.txt",
            "main_datetime_col": 3,
            "main_value_col": 4,
            "reference_header_row": 5,
            "reference_value_row": 6,
            "reference_datetime_col": 7,
            "reference_value_col": 8,
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
    )
    tokens = shlex.split(cmd)
    expected_pairs = (
        ("--main-dt-col", "3"),
        ("--main-val-col", "4"),
        ("--ref-header-row", "5"),
        ("--ref-value-row", "6"),
        ("--ref-dt-col", "7"),
        ("--ref-val-col", "8"),
    )
    for flag, value in expected_pairs:
        assert flag in tokens
        assert tokens[tokens.index(flag) + 1] == value

    # Legacy non-canonical keys must not be accepted as fallback aliases.
    legacy_cmd = build_cli_command(
        "system_comparison",
        {
            "main_path": "/data/a.txt",
            "reference_path": "/data/b.txt",
            "main_dt_col": 3,
            "main_val_col": 4,
            "ref_header_row": 5,
            "ref_value_row": 6,
            "ref_dt_col": 7,
            "ref_val_col": 8,
            "save_csv": True,
            "save_html": True,
            "offline_html": True,
        },
    )
    legacy_tokens = shlex.split(legacy_cmd)
    for flag, _ in expected_pairs:
        assert flag not in legacy_tokens


def test_cli_builder_omitted_default_true_bools_do_not_emit_negated_flags() -> None:
    cmd = build_cli_command(
        "dgnss_verification",
        {
            "observed_path": "obs.txt",
            "reference_path": "ref.pos",
            "leap_seconds": 19,
        },
    )
    tokens = shlex.split(cmd)
    assert "--leap-seconds" in tokens and "19" in tokens
    assert "--no-csv" not in tokens
    assert "--no-html" not in tokens
    assert "--cdn-html" not in tokens

    explicit_false_cmd = build_cli_command(
        "dgnss_verification",
        {
            "observed_path": "obs.txt",
            "reference_path": "ref.pos",
            "leap_seconds": 19,
            "save_csv": False,
        },
    )
    explicit_tokens = shlex.split(explicit_false_cmd)
    assert "--no-csv" in explicit_tokens
    assert "--no-html" not in explicit_tokens
    assert "--cdn-html" not in explicit_tokens


def test_cli_builder_svp_comparison_remove_zero_depth_flag() -> None:
    cmd_keep = build_cli_command(
        "svp_comparison",
        {
            "primary_path": "a.unb",
            "secondary_path": "b.unb",
            "remove_zero_depth": False,
        },
    )
    tokens_keep = shlex.split(cmd_keep)
    assert "--keep-zero-depth" in tokens_keep
    assert "--remove-zero-depth" not in tokens_keep

    cmd_true = build_cli_command(
        "svp_comparison",
        {
            "primary_path": "a.unb",
            "secondary_path": "b.unb",
            "remove_zero_depth": True,
        },
    )
    tokens_true = shlex.split(cmd_true)
    assert "--keep-zero-depth" not in tokens_true
    assert "--remove-zero-depth" not in tokens_true

    cmd_absent = build_cli_command(
        "svp_comparison",
        {
            "primary_path": "a.unb",
            "secondary_path": "b.unb",
        },
    )
    tokens_absent = shlex.split(cmd_absent)
    assert "--keep-zero-depth" not in tokens_absent
    assert "--remove-zero-depth" not in tokens_absent


def test_path_picker_accepts_path(tmp_path: Path) -> None:
    _qapp()
    sample_file = tmp_path / "cast.unb"
    sample_file.write_text("test\n", encoding="utf-8")
    sample_dir = tmp_path / "folder"
    sample_dir.mkdir()

    file_only = PathPickerWidget(allow_file=True, allow_dir=False)
    assert file_only._accepts_path(sample_file) is True
    assert file_only._accepts_path(sample_dir) is False
    file_only.close()

    dir_only = PathPickerWidget(allow_file=False, allow_dir=True)
    assert dir_only._accepts_path(sample_file) is False
    assert dir_only._accepts_path(sample_dir) is True
    dir_only.close()

    both = PathPickerWidget(allow_file=True, allow_dir=True)
    assert both._accepts_path(sample_file) is True
    assert both._accepts_path(sample_dir) is True
    both.close()


def test_main_window_recent_projects_and_cli_copy(tmp_path: Path) -> None:
    _qapp()
    proj_file = tmp_path / "Arctic_Test.toml"
    cfg = ProjectConfig(
        name="National Seagrass Mapping",
        client="ISPRA",
        vessel="Arctic",
        baselines=[
            BaselineSpec(name="Trimble-Across (Ant#01-#04)", hdg_adjustment_deg=-89.833)
        ],
    )
    cfg.save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    win = MainWindow(settings=settings)
    # On initial fresh startup, Export PNG must be unchecked across all 6 tools
    for tool_id in (
        "svp_report",
        "svp_comparison",
        "dgnss_verification",
        "heading_verification",
        "system_comparison",
        "weather_plots",
    ):
        win._select_tool(tool_id)
        assert win.current_form.get_values()["save_png"] is False
    win._select_tool("svp_report")

    win.set_active_project(cfg, remember=True)

    recent = win._get_recent_projects()
    assert str(proj_file) in recent
    assert len(win._recent_menu.actions()) >= 1

    cmd = win.current_cli_command()
    assert "fgmg-survey svp-report" in cmd
    assert str(proj_file) in cmd

    win._select_tool("heading_verification")
    hdg_cmd = win.current_cli_command()
    assert "fgmg-survey heading-verify" in hdg_cmd
    assert "--baseline" in hdg_cmd
    assert "Trimble-Across (Ant#01-#04)" in hdg_cmd

    win.close()


def test_pyinstaller_spec_build_script_and_workflow_valid() -> None:
    spec_path = PROJECT_ROOT / "packaging" / "fgmg_survey_toolkit.spec"
    assert spec_path.is_file()
    spec_text = spec_path.read_text(encoding="utf-8")
    ast.parse(spec_text)
    assert 'name="FGMG-Survey-Toolkit"' in spec_text
    assert 'name="fgmg-survey"' in spec_text
    assert "PySide6.QtWebEngine" in spec_text
    assert 'collect_data_files("pyproj")' in spec_text
    assert 'collect_data_files("plotly")' in spec_text

    script_path = PROJECT_ROOT / "packaging" / "build_portable.py"
    assert script_path.is_file()
    spec = importlib.util.spec_from_file_location("build_portable", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tag = mod._platform_tag()
    assert isinstance(tag, str) and len(tag) > 0

    wf_path = PROJECT_ROOT / ".github" / "workflows" / "ci-and-release.yml"
    assert wf_path.is_file()
    wf_text = wf_path.read_text(encoding="utf-8")
    assert "windows-latest" in wf_text
    assert "packaging/build_portable.py" in wf_text
