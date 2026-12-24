"""Tests for Heading Verification math, real NRCAN + Gyro data, CLI --baseline, and GUI baseline auto-fill."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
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
    compute_heading_stats,
    make_heading_plotly_figure,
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


def _write_synthetic_posmv_gnss(
    path: Path,
    timestamps: list[str],
    eastings: list[float],
    northings: list[float],
) -> None:
    lines = ["UTCTime\tEasting\tNorthing\tLat\tLong"]
    for ts, east, north in zip(timestamps, eastings, northings, strict=True):
        lines.append(f"{ts}\t{east:.4f}\t{north:.4f}\t38.000000\t12.500000")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_synthetic_heading(
    path: Path,
    timestamps: list[str],
    headings: list[float],
) -> None:
    lines = ["Datetime,Heading"]
    for ts, hdg in zip(timestamps, headings, strict=True):
        lines.append(f"{ts},{hdg:.4f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_static_outlier_filter_runs_after_heading_merge(tmp_path: Path) -> None:
    """B18: non-overlapping GNSS spikes must not skew 2σ thresholds or outliers_removed."""
    all_ts = [f"2025-07-21 12:00:{sec:02d}" for sec in range(20)]
    overlap_ts = all_ts[:10]

    # Case 1: Clean overlapping epochs + gross spike strictly outside observed heading window
    pos_clean = tmp_path / "pos_clean.txt"
    vec_clean = tmp_path / "vec_clean.txt"
    hdg_path = tmp_path / "obs_hdg.txt"

    pos_e_clean = [500000.0 + 0.001 * i for i in range(19)] + [501000.0]
    pos_n_clean = [4200000.0] * 20
    vec_e_clean = [500000.0 + 0.001 * i for i in range(20)]
    vec_n_clean = [4200010.0] * 20

    _write_synthetic_posmv_gnss(pos_clean, all_ts, pos_e_clean, pos_n_clean)
    _write_synthetic_posmv_gnss(vec_clean, all_ts, vec_e_clean, vec_n_clean)
    _write_synthetic_heading(hdg_path, overlap_ts, [0.0] * len(overlap_ts))

    res_clean = run_heading_verification(
        HeadingVerificationConfig(
            position_antenna_path=pos_clean,
            vector_antenna_path=vec_clean,
            observed_heading_path=hdg_path,
            output_folder=tmp_path / "out_clean",
            reference_time_system="UTC",
            observed_hdg_time_system="UTC",
            dynamic=False,
            remove_outliers=True,
            save_png=False,
            save_csv=False,
            save_html=False,
        )
    )
    assert res_clean.stats.outliers_removed == 0
    assert res_clean.stats.observations_count == 10

    # Case 2: In-overlap 5 m spike masked if out-of-window 1000 m spike inflates 2σ
    pos_masked = tmp_path / "pos_masked.txt"
    pos_e_masked = [500000.0] * 9 + [500005.0] + [500000.0] * 9 + [501000.0]
    _write_synthetic_posmv_gnss(pos_masked, all_ts, pos_e_masked, pos_n_clean)

    res_masked = run_heading_verification(
        HeadingVerificationConfig(
            position_antenna_path=pos_masked,
            vector_antenna_path=vec_clean,
            observed_heading_path=hdg_path,
            output_folder=tmp_path / "out_masked",
            reference_time_system="UTC",
            observed_hdg_time_system="UTC",
            dynamic=False,
            remove_outliers=True,
            save_png=False,
            save_csv=False,
            save_html=False,
        )
    )
    assert res_masked.stats.outliers_removed == 1
    assert res_masked.stats.observations_count == 9
    assert (
        res_masked.merged_df["Datetime"].max().strftime("%Y-%m-%d %H:%M:%S")
        == "2025-07-21 12:00:08"
    )


def test_heading_plotly_escapes_system_names_in_subtitles_and_table(
    tmp_path: Path,
) -> None:
    """B20: system names with <, >, & must be HTML-escaped in Plotly subplot titles and table."""
    merged_df = pd.DataFrame(
        {
            "Datetime": pd.date_range("2025-07-21 12:00:00", periods=5, freq="1s"),
            "AZIMUTH": [90.0, 90.1, 89.9, 90.0, 90.0],
            "HEADING_Observed": [89.9, 90.0, 89.8, 89.9, 90.0],
            "C-O": [0.1, 0.1, 0.1, 0.1, 0.0],
            "MERIDIAN_CONVERGENCE_Position_Antenna": [-1.5] * 5,
        }
    )
    stats = compute_heading_stats(
        merged_df,
        time_system_label="UTC",
        heading_adjustment_deg=0.5,
    )
    config = HeadingVerificationConfig(
        position_antenna_path=tmp_path / "pos.pos",
        vector_antenna_path=tmp_path / "vec.pos",
        observed_heading_path=tmp_path / "hdg.txt",
        output_folder=tmp_path,
        gnss_system_name="GNSS <Primary> & A",
        hdg_system_name="Gyro <Obs> & B",
    )

    fig = make_heading_plotly_figure(merged_df, stats, config)

    annotation_texts = [ann.text for ann in fig.layout.annotations]
    joined_annotations = "\n".join(annotation_texts)
    assert "GNSS &lt;Primary&gt; &amp; A" in joined_annotations
    assert "Gyro &lt;Obs&gt; &amp; B" in joined_annotations
    assert "<Primary>" not in joined_annotations
    assert "<Obs>" not in joined_annotations

    table_descriptions = list(fig.data[0].cells.values[0])
    joined_table = "\n".join(str(cell) for cell in table_descriptions)
    assert "GNSS &lt;Primary&gt; &amp; A" in joined_table
    assert "Gyro &lt;Obs&gt; &amp; B" in joined_table
    assert "<Primary>" not in joined_table
    assert "<Obs>" not in joined_table


