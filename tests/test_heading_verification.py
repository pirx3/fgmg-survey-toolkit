"""Tests for Heading Verification math, real NRCAN + Gyro data, CLI --baseline, and GUI baseline auto-fill."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QComboBox
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.project import (
    BaselineSpec,
    ProjectConfig,
    SensorCatalog,
    TimeSystemDefaults,
)
from fgmg_survey_toolkit.core.tools.heading_verification import (
    HeadingVerificationConfig,
    calculate_grid_bearing,
    circular_diff_deg,
    circular_mean_and_2sigma,
    run_heading_verification,
)
from fgmg_survey_toolkit.gui.app import MainWindow

REAL_ARC_DIR = Path(
    "/home/paul/Developer/QGIS-Processing-Scripts/test-data/20250721_ARC_DGPS_HDG_VERIF"
)
REAL_PRIM_POS = (
    REAL_ARC_DIR / "02_GNSS_PPP/TRM-AL_PPP_NRCAN/5835C00952202507211200_prim.pos"
)
REAL_SEC_POS = (
    REAL_ARC_DIR / "02_GNSS_PPP/TRM-AL_PPP_NRCAN/5835C00952202507211200_sec.pos"
)
REAL_OBS_HDG = (
    REAL_ARC_DIR / "04_Observed_HDG/20250721_ARC_HDG_VERIF__Gyro_Trimble_Along_UTC.txt"
)
REAL_LOGO_PATH = Path("/home/paul/Developer/Dataplotter/resources/fugro_logo.png")


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_heading_circular_math_and_grid_bearing() -> None:
    bearings = calculate_grid_bearing(
        np.array([0.0, 0.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 0.0, 0.0]),
        np.array([0.0, 10.0, 0.0, -10.0]),
        np.array([10.0, 0.0, -10.0, 0.0]),
    )
    assert bearings == pytest.approx([0.0, 90.0, 180.0, 270.0])

    # Circular difference across 0/360 seam
    diffs = circular_diff_deg(
        np.array([0.5, 359.5, 180.0]), np.array([359.5, 0.5, 0.0])
    )
    assert diffs == pytest.approx([1.0, -1.0, 180.0])

    # Circular mean across 359° / 1° must be 0°, not 180°
    mean_deg, sd2_deg = circular_mean_and_2sigma(np.array([359.0, 1.0]))
    assert mean_deg == pytest.approx(0.0, abs=1e-6)
    assert sd2_deg == pytest.approx(2.0, abs=1e-6)


@pytest.mark.skipif(
    not (REAL_PRIM_POS.is_file() and REAL_SEC_POS.is_file() and REAL_OBS_HDG.is_file()),
    reason="Real 20250721_ARC Heading Verification dataset not present",
)
def test_real_heading_verification_and_cli_baseline(tmp_path: Path) -> None:
    logs: list[tuple[str, str]] = []
    out_dir = tmp_path / "hdg_out"
    result = run_heading_verification(
        HeadingVerificationConfig(
            position_antenna_path=REAL_PRIM_POS,
            vector_antenna_path=REAL_SEC_POS,
            observed_heading_path=REAL_OBS_HDG,
            output_folder=out_dir,
            gnss_system_name="Trimble-Along GNSS",
            hdg_system_name="Seapath-Along",
            heading_adjustment_deg=0.556,
            reference_time_system="GPS",
            observed_hdg_time_system="UTC",
            vessel="Arctic",
            location="Trapani",
            project_name="National Seagrass Mapping",
            client_name="ISPRA",
            company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
            save_png=True,
            save_csv=True,
            save_html=True,
            offline_html=False,
        ),
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert result.pdf_file.is_file() and result.pdf_file.stat().st_size > 1000
    assert result.png_file is not None and result.png_file.is_file()
    assert result.csv_file is not None and result.csv_file.is_file()
    assert result.html_file is not None and result.html_file.is_file()
    assert result.stats.observations_count > 1000
    assert result.stats.frequency_hz == pytest.approx(1.0)
    assert result.stats.mean_convergence_deg == pytest.approx(-1.5339, abs=1e-3)
    assert result.stats.heading_adjustment_deg == pytest.approx(0.556)
    # Real Arctic dataset has a multi-day logging gap; median-interval warning must fire
    assert any(lvl == "warning" and "gap" in msg.lower() for lvl, msg in logs)

    # CLI test using --project-file + --baseline auto-fill
    proj_file = tmp_path / "arctic.toml"
    ProjectConfig(
        name="National Seagrass Mapping",
        client="ISPRA",
        vessel="Arctic",
        location="Trapani",
        default_output_folder="cli_hdg_out",
        leap_seconds=18,
        time_systems=TimeSystemDefaults(observed_gnss="UTC", observed_hdg="UTC"),
        sensors=SensorCatalog(hdg_systems=["Seapath 380-5+"]),
        baselines=[
            BaselineSpec(name="Trimble-Along", hdg_adjustment_deg=0.556),
            BaselineSpec(name="Trimble-Across", hdg_adjustment_deg=-89.833),
        ],
    ).save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "heading-verify",
            str(REAL_PRIM_POS),
            str(REAL_SEC_POS),
            str(REAL_OBS_HDG),
            "--project-file",
            str(proj_file),
            "--baseline",
            "Trimble-Along",
            "--cdn-html",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "+0.556" in res.output
    cli_out = tmp_path / "cli_hdg_out"
    assert list(cli_out.glob("*_Heading_Verification_Report.pdf"))
    assert list(cli_out.glob("*_Heading_Verification_Report.html"))
    assert list(cli_out.glob("*_Heading_Verification_Report.csv"))


def test_gui_heading_baseline_dropdown_autofills_adjustment(
    qapp: QApplication, tmp_path: Path
) -> None:
    proj_file = tmp_path / "arctic_baselines.toml"
    ProjectConfig(
        name="National Seagrass Mapping",
        client="ISPRA",
        vessel="Arctic",
        location="Trapani",
        leap_seconds=18,
        sensors=SensorCatalog(
            hdg_systems=["POS MV V5 WaveMaster", "Seapath 380-5+"],
        ),
        baselines=[
            BaselineSpec(name="Trimble-Along", hdg_adjustment_deg=0.556),
            BaselineSpec(name="Trimble-Across", hdg_adjustment_deg=-89.833),
            BaselineSpec(name="POSMV", hdg_adjustment_deg=-90.703),
        ],
    ).save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.set_active_project(ProjectConfig.load(proj_file))

    # Switch sidebar to Heading Verification (row 3)
    window._tool_list.setCurrentRow(3)
    assert window.current_form.tool.tool_id == "heading_verification"

    # First baseline auto-populates +0.556°
    vals = window.current_form.get_values()
    assert vals["gnss_system_name"] == "Trimble-Along"
    assert vals["heading_adjustment_deg"] == pytest.approx(0.556)
    assert vals["hdg_system_name"] == "POS MV V5 WaveMaster"

    # Switching baseline dropdown to Trimble-Across automatically updates adjustment to -89.833°
    baseline_combo = window.current_form._widgets["gnss_system_name"]
    assert isinstance(baseline_combo, QComboBox)
    baseline_combo.setCurrentText("Trimble-Across")
    assert window.current_form.get_values()["heading_adjustment_deg"] == pytest.approx(
        -89.833
    )

    baseline_combo.setCurrentText("POSMV")
    assert window.current_form.get_values()["heading_adjustment_deg"] == pytest.approx(
        -90.703
    )
    window.close()
