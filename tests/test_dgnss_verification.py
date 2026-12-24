"""Tests for geodesy, time-series, GNSS readers, unified DGNSS verification, CLI, and GUI."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QComboBox
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.geodesy import (
    dms_to_decimal_degrees,
    meridian_convergence_deg,
    utm_epsg_from_lat_lon,
    wgs84_to_utm,
)
from fgmg_survey_toolkit.core.project import (
    ProjectConfig,
    SensorCatalog,
    TimeSystemDefaults,
)
from fgmg_survey_toolkit.core.readers.gnss import read_gnss_position_file
from fgmg_survey_toolkit.core.timeseries import (
    align_time_systems,
    calculate_sampling_frequency,
    deduplicate_and_sort_timestamps,
    remove_outliers_sigma,
)
from fgmg_survey_toolkit.core.tools.dgnss_verification import (
    DgnssVerificationConfig,
    compute_dgnss_stats,
    make_dgnss_plotly_figure,
    run_dgnss_verification,
)
from fgmg_survey_toolkit.gui.app import MainWindow
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command

REAL_FGAU_DIR = Path(
    "/home/paul/Developer/QGIS-Processing-Scripts/test-data/20250612_FGAU_DGPS_HDG_VERIF"
)
REAL_NRCAN_POS = (
    REAL_FGAU_DIR / "02_GNSS_PPP/TRM-AC_PPP_NRCAN/Trimble_AC202506122000_prim.pos"
)
REAL_IE_TXT = REAL_FGAU_DIR / "02_GNSS_PPP/TRM-AC_PPP_IE/250612_TRM-AC-1_epochs.txt"
REAL_QINSY_OBS = (
    REAL_FGAU_DIR / "03_Observed_GNSS/20250612_FGAU_DGPS_VERIF_Seapath330_TRM-AC.txt"
)
REAL_LEGACY_CSV = (
    REAL_FGAU_DIR
    / "06_Reports/20250612_FGAU_DGPS_VERIF_Seapath-330_TRM-AC_NRCAN"
    / "250716_135024_DGPS_Verification_Report.pdf.csv"
)
REAL_LOGO_PATH = Path("/home/paul/Developer/Dataplotter/resources/fugro_logo.png")


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_geodesy_utm_meridian_and_dms() -> None:
    epsg, zone, north = utm_epsg_from_lat_lon(38.0109, 12.5101)
    assert (epsg, zone, north) == (32633, 33, True)

    epsg_s, zone_s, north_s = utm_epsg_from_lat_lon(-33.86, 151.21)
    assert (epsg_s, zone_s, north_s) == (32756, 56, False)

    conv, used_epsg = meridian_convergence_deg(38.01089653, 12.51016354)
    assert used_epsg == 32633
    assert conv == pytest.approx(-1.5339, abs=1e-3)

    e, n, proj_epsg = wgs84_to_utm(np.array([35.878414]), np.array([14.500534]))
    assert proj_epsg == 32633
    assert e[0] == pytest.approx(454915.14, abs=1.0)
    assert n[0] == pytest.approx(3970578.10, abs=1.0)

    # Signed DMS including -0 degrees
    vals = dms_to_decimal_degrees(
        np.array([35.0, -0.0, -8.0]),
        np.array([30.0, 30.0, 15.0]),
        np.array([0.0, 0.0, 0.0]),
    )
    assert vals[0] == pytest.approx(35.5)
    assert vals[1] == pytest.approx(-0.5)
    assert vals[2] == pytest.approx(-8.25)


def test_timeseries_frequency_gaps_alignment_and_outliers() -> None:
    # 1 Hz stream with a 20-second dropout gap: median interval must stay 1.0 Hz
    times = pd.to_datetime(
        [
            "2025-06-12 20:00:00",
            "2025-06-12 20:00:01",
            "2025-06-12 20:00:02",
            "2025-06-12 20:00:03",
            "2025-06-12 20:00:23",
            "2025-06-12 20:00:24",
            "2025-06-12 20:00:25",
        ]
    )
    logs: list[tuple[str, str]] = []
    freq = calculate_sampling_frequency(
        pd.Series(times),
        log=lambda lvl, msg: logs.append((lvl, msg)),
        source_label="test.txt",
    )
    assert freq.frequency_hz == pytest.approx(1.0)
    assert freq.large_gap_count == 1
    assert freq.max_gap_s == pytest.approx(20.0)
    assert any(lvl == "warning" and "gap" in msg.lower() for lvl, msg in logs)

    # Matching UTC/UTC must not shift timestamps
    df_a = pd.DataFrame({"Datetime": pd.to_datetime(["2025-06-12 20:00:00"])})
    df_b = pd.DataFrame({"Datetime": pd.to_datetime(["2025-06-12 20:00:00"])})
    a_out, b_out, label = align_time_systems(df_a, "UTC", df_b, "UTC", leap_seconds=18)
    assert label == "UTC"
    assert a_out["Datetime"].iloc[0] == pd.Timestamp("2025-06-12 20:00:00")

    # Mixed UTC vs GPS shifts UTC by +18s
    a_mix, b_mix, label_mix = align_time_systems(
        df_a, "UTC", df_b, "GPS Time", leap_seconds=18
    )
    assert label_mix == "GPS Time"
    assert a_mix["Datetime"].iloc[0] == pd.Timestamp("2025-06-12 20:00:18")
    assert b_mix["Datetime"].iloc[0] == pd.Timestamp("2025-06-12 20:00:00")

    # Zero-SD column should not drop all rows
    df_out = pd.DataFrame({"const": [5.0] * 10, "val": [0.0] * 9 + [100.0]})
    filtered, removed = remove_outliers_sigma(
        df_out, columns=["const", "val"], sigma=2.0
    )
    assert removed == 1
    assert len(filtered) == 9

    # Duplicate and unsorted timestamps are deduplicated and sorted cleanly
    dup_logs: list[tuple[str, str]] = []
    df_dups = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(
                [
                    "2025-06-12 20:00:02",
                    "2025-06-12 20:00:00",
                    "2025-06-12 20:00:00",
                    "2025-06-12 20:00:01",
                ]
            ),
            "val": [3.0, 1.0, 99.0, 2.0],
        }
    )
    cleaned = deduplicate_and_sort_timestamps(
        df_dups,
        label="dup.txt",
        log=lambda lvl, msg: dup_logs.append((lvl, msg)),
    )
    assert len(cleaned) == 3
    assert cleaned["val"].tolist() == [1.0, 2.0, 3.0]
    assert any(lvl == "warning" and "duplicate" in msg.lower() for lvl, msg in dup_logs)

    # CLI builder emits --leap-seconds when customized without a project file
    cmd = build_cli_command(
        "dgnss_verification",
        {
            "observed_path": "obs.txt",
            "reference_path": "ref.pos",
            "leap_seconds": 19,
        },
    )
    assert "--leap-seconds 19" in cmd


def test_gnss_readers_reject_heading_2col_and_read_posmv(tmp_path: Path) -> None:
    hdg_file = tmp_path / "wrong_hdg.txt"
    hdg_file.write_text(
        "Time,Heading\n2025-06-12 20:00:00,123.45\n2025-06-12 20:00:01,123.50\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="requires at least 3 columns"):
        read_gnss_position_file(hdg_file)

    posmv_file = tmp_path / "posmv_sample.txt"
    posmv_file.write_text(
        "UTCTime\tGPSTime\tEasting\tNorthing\tHeading\n"
        "2025-06-12 20:00:00\t1234.0\t454915.10\t3970578.20\t90.1\n"
        "2025-06-12 20:00:01\t1235.0\t454915.12\t3970578.21\t90.2\n",
        encoding="utf-8",
    )
    df = read_gnss_position_file(posmv_file, role="Observed")
    assert len(df) == 2
    assert "UTM_EASTING_Observed" in df.columns
    assert df["UTM_EASTING_Observed"].iloc[0] == pytest.approx(454915.10)


@pytest.mark.skipif(
    not (REAL_NRCAN_POS.is_file() and REAL_QINSY_OBS.is_file()),
    reason="Real FGAU DGNSS test dataset not present",
)
def test_real_dgnss_nrcan_and_histogram_parity(tmp_path: Path) -> None:
    out_dir = tmp_path / "dgnss_hist"
    result = run_dgnss_verification(
        DgnssVerificationConfig(
            observed_path=REAL_QINSY_OBS,
            reference_path=REAL_NRCAN_POS,
            output_folder=out_dir,
            observed_name="Seapath 330",
            reference_name="Trimble AC NRCAN PPP",
            observed_time_system="UTC",
            reference_time_system="GPS",
            vessel="Fugro Gauss",
            location="Malta",
            project_name="FGAU Cal",
            client_name="Fugro",
            company_logo=REAL_LOGO_PATH if REAL_LOGO_PATH.exists() else None,
            include_histogram=True,
            save_png=True,
            save_csv=True,
            save_html=True,
            offline_html=False,
        )
    )
    assert result.pdf_file.is_file() and result.pdf_file.stat().st_size > 1000
    assert result.png_file is not None and result.png_file.is_file()
    assert result.csv_file is not None and result.csv_file.is_file()
    assert result.html_file is not None and result.html_file.is_file()
    assert result.stats.observations_count > 5000
    assert result.stats.frequency_hz == pytest.approx(1.0)

    # Numerical parity against the legacy QGIS script CSV output
    if REAL_LEGACY_CSV.is_file():
        legacy = pd.read_csv(REAL_LEGACY_CSV)
        assert result.stats.observations_count == len(legacy)
        assert result.stats.delta_mean_e == pytest.approx(
            float(legacy["Delta Easting"].mean()), abs=1e-4
        )
        assert result.stats.delta_mean_n == pytest.approx(
            float(legacy["Delta Northing"].mean()), abs=1e-4
        )


@pytest.mark.skipif(
    not (REAL_IE_TXT.is_file() and REAL_QINSY_OBS.is_file()),
    reason="Real Inertial Explorer test dataset not present",
)
def test_cli_dgnss_ie_with_project_file(tmp_path: Path) -> None:
    proj_file = tmp_path / "fgau.toml"
    ProjectConfig(
        name="FGAU IE Test",
        client="BSH",
        vessel="Fugro Gauss",
        location="Malta",
        default_output_folder="cli_dgnss_out",
        time_systems=TimeSystemDefaults(observed_gnss="UTC", observed_hdg="UTC"),
        sensors=SensorCatalog(gnss_systems=["Seapath 330 Starfix"]),
    ).save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "dgnss-verify",
            str(REAL_QINSY_OBS),
            str(REAL_IE_TXT),
            "--project-file",
            str(proj_file),
            "--reference-ts",
            "UTC",
            "--histogram",
            "--dynamic",
            "--remove-outliers",
            "--cdn-html",
        ],
    )
    assert res.exit_code == 0, res.output
    out_dir = tmp_path / "cli_dgnss_out"
    assert list(out_dir.glob("*_DGNSS_Verification_Hist_Report.pdf"))
    assert list(out_dir.glob("*_DGNSS_Verification_Hist_Report.html"))
    assert list(out_dir.glob("*_DGNSS_Verification_Hist_Report.csv"))


def test_gui_dgnss_populates_project_gnss_sensors(
    qapp: QApplication, tmp_path: Path
) -> None:
    proj_file = tmp_path / "arctic.toml"
    ProjectConfig(
        name="National Seagrass Mapping",
        client="ISPRA",
        vessel="Arctic",
        location="Trapani",
        leap_seconds=18,
        sensors=SensorCatalog(
            gnss_systems=[
                "POS MV GNSS Marinestar G4+",
                "Seapath380 GNSS Starfix G4+",
            ]
        ),
    ).save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.set_active_project(ProjectConfig.load(proj_file))

    window._tool_list.setCurrentRow(2)
    assert window.current_form.tool.tool_id == "dgnss_verification"

    obs_combo = window.current_form._widgets["observed_name"]
    assert isinstance(obs_combo, QComboBox)
    combo_items = [obs_combo.itemText(i) for i in range(obs_combo.count())]
    assert combo_items == [
        "POS MV GNSS Marinestar G4+",
        "Seapath380 GNSS Starfix G4+",
    ]
    vals = window.current_form.get_values()
    assert vals["observed_name"] == "POS MV GNSS Marinestar G4+"
    assert vals["location"] == "Trapani"
    assert vals["leap_seconds"] == 18
    window.close()


def test_make_dgnss_plotly_figure_escapes_html_in_system_names(tmp_path: Path) -> None:
    obs_name = "GNSS <Primary> & Backup"
    ref_name = "Ref <PPP> & RTK"
    merged_df = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(
                ["2025-06-12 20:00:00", "2025-06-12 20:00:01", "2025-06-12 20:00:02"]
            ),
            "UTM_EASTING_Observed": [454915.10, 454915.12, 454915.11],
            "UTM_NORTHING_Observed": [3970578.20, 3970578.21, 3970578.19],
            "UTM_EASTING_Reference": [454915.15, 454915.16, 454915.15],
            "UTM_NORTHING_Reference": [3970578.25, 3970578.26, 3970578.24],
            "Delta Easting": [0.05, 0.04, 0.04],
            "Delta Northing": [0.05, 0.05, 0.05],
        }
    )
    stats = compute_dgnss_stats(merged_df, time_system_label="UTC")
    config = DgnssVerificationConfig(
        observed_path=tmp_path / "obs.txt",
        reference_path=tmp_path / "ref.pos",
        output_folder=tmp_path,
        observed_name=obs_name,
        reference_name=ref_name,
    )

    fig = make_dgnss_plotly_figure(merged_df, stats, config)

    escaped_obs = "GNSS &lt;Primary&gt; &amp; Backup"
    escaped_ref = "Ref &lt;PPP&gt; &amp; RTK"

    annotation_texts = [str(ann.text) for ann in fig.layout.annotations]
    assert any(
        escaped_obs in text and escaped_ref in text for text in annotation_texts
    )
    for text in annotation_texts:
        assert "<Primary>" not in text
        assert "<PPP>" not in text

    table_trace = fig.data[0]
    flat_cells = [str(cell) for col in table_trace.cells.values for cell in col]
    assert any(escaped_obs in cell and escaped_ref in cell for cell in flat_cells)
    for cell in flat_cells:
        assert "<Primary>" not in cell
        assert "<PPP>" not in cell
