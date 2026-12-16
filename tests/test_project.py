"""Tests for TOML project management, Setup.txt import, CLI integration, and GUI dialog."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit import __version__
from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.project import (
    BaselineSpec,
    ProjectConfig,
    SensorCatalog,
    TimeSystemDefaults,
)
from fgmg_survey_toolkit.gui.app import MainWindow
from fgmg_survey_toolkit.gui.project_dialog import ProjectSettingsDialog

REAL_SETUP_TXT = (
    Path(__file__).resolve().parent.parent
    / "docs"
    / "20260804_ARC_DGPS_HDG_VERIF"
    / "20260804_ARC_DGPS_HDG_VERIF_Setup.txt"
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_project_toml_roundtrip_and_relative_paths(tmp_path: Path) -> None:
    proj_dir = tmp_path / "campaign"
    logos_dir = proj_dir / "logos"
    logos_dir.mkdir(parents=True)
    logo_file = logos_dir / "company.png"
    logo_file.write_bytes(b"png")

    proj_file = proj_dir / "Arctic_ISPRA.toml"
    cfg = ProjectConfig(
        name="National Seagrass Mapping",
        client="ISPRA",
        vessel="Arctic",
        location="Trapani",
        company_logo="logos/company.png",
        default_output_folder="outputs",
        leap_seconds=18,
        time_systems=TimeSystemDefaults(observed_gnss="UTC", observed_hdg="GPS"),
        sensors=SensorCatalog(
            gnss_systems=["POS MV GNSS Marinestar G4+", "Seapath380 GNSS Starfix G4+"],
            hdg_systems=["POS MV V5 WaveMaster", "Seapath 380-5+"],
        ),
        baselines=[
            BaselineSpec(name="Trimble-Along", hdg_adjustment_deg=0.556),
            BaselineSpec(name="Trimble-Across", hdg_adjustment_deg=-89.833),
        ],
    )
    cfg.update_tool_settings("svp_report", {"save_png": True, "offline_html": False})
    saved = cfg.save(proj_file)

    loaded = ProjectConfig.load(saved)
    assert loaded.name == "National Seagrass Mapping"
    assert loaded.client == "ISPRA"
    assert loaded.vessel == "Arctic"
    assert loaded.location == "Trapani"
    assert loaded.leap_seconds == 18
    assert loaded.time_systems.observed_hdg == "GPS"
    assert len(loaded.baselines) == 2
    assert loaded.find_baseline("across") is not None
    assert loaded.find_baseline("across").hdg_adjustment_deg == pytest.approx(-89.833)  # type: ignore[union-attr]
    assert loaded.resolve_path(loaded.company_logo) == logo_file.resolve()

    merged = loaded.get_tool_settings("svp_report")
    assert merged["vessel"] == "Arctic"
    assert merged["project_name"] == "National Seagrass Mapping"
    assert merged["save_png"] is True
    assert merged["offline_html"] is False


@pytest.mark.skipif(
    not REAL_SETUP_TXT.is_file(), reason="Setup.txt fixture not present"
)
def test_import_real_setup_txt_and_cli(tmp_path: Path) -> None:
    cfg = ProjectConfig.import_setup_txt(REAL_SETUP_TXT)
    assert cfg.vessel == "Arctic"
    assert cfg.location == "Trapani"
    assert cfg.client == "ISPRA"
    assert cfg.name == "National Seagrass Mapping"
    assert cfg.leap_seconds == 18
    assert cfg.time_systems.observed_gnss == "UTC"
    assert cfg.time_systems.observed_hdg == "UTC"
    assert len(cfg.baselines) == 3
    assert cfg.baselines[0].hdg_adjustment_deg == pytest.approx(0.556)
    assert cfg.baselines[1].hdg_adjustment_deg == pytest.approx(-89.833)
    assert cfg.baselines[2].hdg_adjustment_deg == pytest.approx(-90.703)
    assert "POS MV GNSS Marinestar G4+" in cfg.sensors.gnss_systems
    assert "Seapath 380-5+" in cfg.sensors.hdg_systems

    toml_out = tmp_path / "imported.toml"
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["project", "import-setup", str(REAL_SETUP_TXT), "--out", str(toml_out)],
    )
    assert res.exit_code == 0, res.output
    assert toml_out.is_file()

    show_res = runner.invoke(cli_app, ["project", "show", str(toml_out)])
    assert show_res.exit_code == 0, show_res.output
    assert "National Seagrass Mapping" in show_res.output
    assert "-89.833" in show_res.output


def test_gui_project_dialog_and_mainwindow_restore(
    qapp: QApplication, tmp_path: Path
) -> None:
    proj_file = tmp_path / "vessel_proj.toml"
    cfg = ProjectConfig(
        name="North Sea Campaign",
        client="Fugro Client",
        vessel="Fugro Gauss",
        location="Bremen",
        leap_seconds=18,
        baselines=[BaselineSpec(name="Primary", hdg_adjustment_deg=1.25)],
        sensors=SensorCatalog(gnss_systems=["Starfix"], hdg_systems=["Seapath"]),
    )
    cfg.save(proj_file)

    dialog = ProjectSettingsDialog(cfg)
    rebuilt = dialog.to_project_config()
    assert rebuilt.name == "North Sea Campaign"
    assert rebuilt.vessel == "Fugro Gauss"
    assert len(rebuilt.baselines) == 1
    assert rebuilt.baselines[0].hdg_adjustment_deg == pytest.approx(1.25)
    dialog.close()

    settings_path = tmp_path / "gui_settings.ini"
    s1 = QSettings(str(settings_path), QSettings.Format.IniFormat)
    win1 = MainWindow(settings=s1)
    win1.set_active_project(ProjectConfig.load(proj_file))
    vals = win1.current_form.get_values()
    assert vals["vessel"] == "Fugro Gauss"
    assert vals["project_name"] == "North Sea Campaign"
    assert vals["client_name"] == "Fugro Client"
    win1.close()

    # Restart window: should automatically restore the last active project
    s2 = QSettings(str(settings_path), QSettings.Format.IniFormat)
    win2 = MainWindow(settings=s2)
    assert win2.active_project is not None
    assert win2.active_project.name == "North Sea Campaign"
    assert win2.current_form.get_values()["vessel"] == "Fugro Gauss"

    # Built-in Help & Workflow Guide page opens and switches cleanly back to tools
    win2.show_help_page()
    assert win2._right_stack.currentWidget() is win2._help_page
    help_text = win2._help_page.browser.toPlainText()
    assert f"v{__version__}" in help_text
    assert "Current Release:" in help_text
    assert "YYYYMMDD_VESSEL_DGNSS_HDG_VERIF/" in help_text
    assert "YYYYMMDD_VESSEL_DGNSS_HDG_VERIF_Setup.txt" in help_text
    assert "DGPS" not in help_text
    assert "01_GNSS_Raw" in help_text
    assert "06_Reports" in help_text
    assert "[[baselines]]" in help_text
    assert "Baseline Trimble-Across HDG adjustment" in help_text

    # Verify sample folder structure helper creates full mobilization hierarchy safely
    from fgmg_survey_toolkit.gui.help_page import create_sample_folder_structure

    scaffold_dir = tmp_path / "20260804_ARC_VERIF"
    created = create_sample_folder_structure(scaffold_dir)
    assert len(created) >= 14
    assert (scaffold_dir / "01_GNSS_Raw" / "TRM-AL_Raw").is_dir()
    assert (scaffold_dir / "02_GNSS_PPP" / "TRM-AC_PPP_NRCAN").is_dir()
    assert (scaffold_dir / "05_Logos").is_dir()
    assert (scaffold_dir / "06_Reports").is_dir()
    assert (scaffold_dir / "07_SVP").is_dir()
    assert (scaffold_dir / "08_Weather").is_dir()
    assert (scaffold_dir / "Sample_Project.toml").is_file()
    assert (scaffold_dir / "Sample_Setup.txt").is_file()

    win2._tool_list.setCurrentRow(0)
    assert win2._right_stack.currentIndex() == 0
    win2.close()


def test_release_version_consistency() -> None:
    """Keep package __version__, pyproject.toml, and CHANGELOG.md strictly in sync."""
    repo_root = Path(__file__).resolve().parent.parent
    pyproject_data = tomllib.loads(
        (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert pyproject_data["project"]["version"] == __version__

    changelog_text = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{__version__}]" in changelog_text
