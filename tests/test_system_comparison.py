"""Tests for generic ASCII reader, System Comparison core engine, CLI, real data, and GUI."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.readers.timeseries import read_generic_timeseries
from fgmg_survey_toolkit.core.tools.system_comparison import (
    SystemComparisonConfig,
    compute_system_comparison_stats,
    make_system_comparison_plotly_figure,
    run_system_comparison,
)
from fgmg_survey_toolkit.gui.app import MainWindow

REAL_FGAU_HDG_DIR = Path(
    "/home/paul/Developer/QGIS-Processing-Scripts/test-data/"
    "20250612_FGAU_DGPS_HDG_VERIF/04_Observed_HDG"
)
REAL_SP330_TXT = REAL_FGAU_HDG_DIR / "20250612_FGAU_HDG_VERIF_Seapath330_UTC.txt"
REAL_SP385_TXT = REAL_FGAU_HDG_DIR / "20250612_FGAU_HDG_VERIF_Seapath385_UTC.txt"
REAL_LOGO_PATH = Path("/home/paul/Developer/Dataplotter/resources/fugro_logo.png")


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    return QApplication([])


def test_generic_timeseries_delimiters_and_custom_columns(tmp_path: Path) -> None:
    # Semicolon-delimited file with metadata comment on row 1, header on row 2, data on row 3,
    # datetime in col 2, value in col 4
    semi_file = tmp_path / "sensor_a.txt"
    semi_file.write_text(
        "# Instrument export\n"
        "ID;Timestamp;Flag;Depth_m\n"
        "1;2025-07-21 12:00:00;OK;10.50\n"
        "2;2025-07-21 12:00:01;OK;10.60\n"
        "3;2025-07-21 12:00:02;OK;10.70\n",
        encoding="utf-8",
    )
    parsed = read_generic_timeseries(
        semi_file,
        role="Main",
        header_row=2,
        value_start_row=3,
        datetime_col=2,
        value_col=4,
    )
    assert parsed.value_label == "Depth_m"
    assert len(parsed.data) == 3
    assert parsed.data["Value_Main"].iloc[0] == pytest.approx(10.50)

    # Out-of-bounds column index raises clear error
    with pytest.raises(ValueError, match="has 4 column"):
        read_generic_timeseries(
            semi_file,
            header_row=2,
            value_start_row=3,
            datetime_col=2,
            value_col=9,
        )


def test_system_comparison_offsets_time_alignment_and_outliers(tmp_path: Path) -> None:
    main_file = tmp_path / "main.csv"
    ref_file = tmp_path / "ref.tsv"

    # Main is UTC, Reference is GPS (+18s), with 1 huge outlier spike in Main
    main_rows = ["Time,Pitch_deg"]
    ref_rows = ["Time\tPitch_deg"]
    for i in range(20):
        val_main = 1.0 + (100.0 if i == 10 else 0.0)
        val_ref = 0.8
        main_rows.append(f"2025-07-21 12:00:{i:02d},{val_main:.3f}")
        ref_rows.append(f"2025-07-21 12:00:{i + 18:02d}\t{val_ref:.3f}")
    main_file.write_text("\n".join(main_rows) + "\n", encoding="utf-8")
    ref_file.write_text("\n".join(ref_rows) + "\n", encoding="utf-8")

    result = run_system_comparison(
        SystemComparisonConfig(
            main_path=main_file,
            reference_path=ref_file,
            output_folder=tmp_path / "out",
            main_name="MRU-1",
            reference_name="MRU-2",
            main_adjustment=-0.2,
            reference_adjustment=0.0,
            main_time_system="UTC",
            reference_time_system="GPS",
            leap_seconds=18,
            remove_outliers=True,
            save_png=True,
            save_csv=True,
            save_html=True,
            offline_html=False,
        )
    )
    # Outlier removed -> remaining 19 epochs have (1.0 - 0.2) - 0.8 = 0.0 exactly!
    assert result.stats.outliers_removed == 1
    assert result.stats.observations_count == 19
    assert result.stats.time_system_label == "GPS Time"
    assert result.stats.delta_mean == pytest.approx(0.0, abs=1e-6)
    assert result.pdf_file.is_file()
    assert result.png_file is not None and result.png_file.is_file()
    assert result.csv_file is not None and result.csv_file.is_file()
    assert result.html_file is not None and result.html_file.is_file()


@pytest.mark.skipif(
    not (REAL_SP330_TXT.is_file() and REAL_SP385_TXT.is_file()),
    reason="Real FGAU dual Seapath files not present",
)
def test_real_dual_seapath_system_comparison_cli(tmp_path: Path) -> None:
    proj_file = tmp_path / "fgau.toml"
    ProjectConfig(
        name="FGAU Dual Gyro Check",
        client="BSH",
        vessel="Fugro Gauss",
        location="Malta",
        default_output_folder="cli_sys_out",
    ).save(proj_file)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "system-compare",
            str(REAL_SP330_TXT),
            str(REAL_SP385_TXT),
            "--project-file",
            str(proj_file),
            "--main-name",
            "Seapath 330",
            "--ref-name",
            "Seapath 385",
            "--cdn-html",
        ],
    )
    assert res.exit_code == 0, res.output
    out_dir = tmp_path / "cli_sys_out"
    assert list(out_dir.glob("*_System_Comparison_Report.pdf"))
    assert list(out_dir.glob("*_System_Comparison_Report.html"))
    assert list(out_dir.glob("*_System_Comparison_Report.csv"))


def test_gui_switches_to_system_comparison(qapp: QApplication, tmp_path: Path) -> None:
    proj_file = tmp_path / "proj.toml"
    ProjectConfig(
        name="Campaign X",
        client="Client Y",
        vessel="Polaris",
        location="Bremerhaven",
    ).save(proj_file)

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    window.set_active_project(ProjectConfig.load(proj_file))

    window._tool_list.setCurrentRow(4)
    assert window.current_form.tool.tool_id == "system_comparison"
    vals = window.current_form.get_values()
    assert vals["vessel"] == "Polaris"
    assert vals["project_name"] == "Campaign X"
    assert vals["location"] == "Bremerhaven"
    assert vals["main_datetime_col"] == 1
    assert vals["main_value_col"] == 2
    window.close()


def test_system_comparison_plotly_escapes_html_in_labels(tmp_path: Path) -> None:
    """B24: system names and value label with <, >, & must be HTML-escaped in Plotly."""
    merged_df = pd.DataFrame(
        {
            "Datetime": pd.date_range("2025-07-21 12:00:00", periods=5, freq="1s"),
            "Value_Main": [10.0, 10.1, 10.2, 10.1, 10.0],
            "Value_Reference": [9.9, 10.0, 10.1, 10.0, 9.9],
            "Delta": [0.1, 0.1, 0.1, 0.1, 0.1],
        }
    )
    stats = compute_system_comparison_stats(
        merged_df,
        time_system_label="UTC",
        value_label="Pitch <deg> & 1",
    )
    config = SystemComparisonConfig(
        main_path=tmp_path / "main.csv",
        reference_path=tmp_path / "ref.csv",
        output_folder=tmp_path,
        main_name="Main <A> & 1",
        reference_name="Ref <B> & 2",
    )

    fig = make_system_comparison_plotly_figure(merged_df, stats, config)

    escaped_main = "Main &lt;A&gt; &amp; 1"
    escaped_ref = "Ref &lt;B&gt; &amp; 2"

    annotation_texts = [str(ann.text) for ann in fig.layout.annotations]
    joined_annotations = "\n".join(annotation_texts)
    assert f"{escaped_main} vs. {escaped_ref}" in joined_annotations
    assert f"Delta ({escaped_main} − {escaped_ref})" in joined_annotations
    assert "<A>" not in joined_annotations
    assert "<B>" not in joined_annotations

    table_cells = [str(cell) for col in fig.data[0].cells.values for cell in col]
    joined_table = "\n".join(table_cells)
    assert escaped_main in joined_table
    assert escaped_ref in joined_table
    assert "<A>" not in joined_table
    assert "<B>" not in joined_table

    yaxis_title = str(fig.layout.yaxis.title.text)
    assert yaxis_title == "Pitch &lt;deg&gt; &amp; 1"
    assert "<deg>" not in yaxis_title


def test_system_comparison_plotly_applies_manual_yaxis_limits(tmp_path: Path) -> None:
    """B25: manual Y-axis limits must apply to Plotly absolute and delta panels."""
    merged_df = pd.DataFrame(
        {
            "Datetime": pd.date_range("2025-07-21 12:00:00", periods=5, freq="1s"),
            "Value_Main": [10.0, 10.1, 10.2, 10.1, 10.0],
            "Value_Reference": [9.9, 10.0, 10.1, 10.0, 9.9],
            "Delta": [0.1, 0.1, 0.1, 0.1, 0.1],
        }
    )
    stats = compute_system_comparison_stats(
        merged_df,
        time_system_label="UTC",
        value_label="Pitch_deg",
    )

    manual_cfg = SystemComparisonConfig(
        main_path=tmp_path / "main.csv",
        reference_path=tmp_path / "ref.csv",
        output_folder=tmp_path,
        yaxis_autoscale_abs=False,
        yaxis_min_abs=-5.0,
        yaxis_max_abs=15.0,
        yaxis_autoscale_delta=False,
        yaxis_min_delta=-1.5,
        yaxis_max_delta=1.5,
    )
    fig_manual = make_system_comparison_plotly_figure(merged_df, stats, manual_cfg)
    assert list(fig_manual.layout.yaxis.range) == [-5.0, 15.0]
    assert list(fig_manual.layout.yaxis2.range) == [-1.5, 1.5]

    auto_cfg = SystemComparisonConfig(
        main_path=tmp_path / "main.csv",
        reference_path=tmp_path / "ref.csv",
        output_folder=tmp_path,
        yaxis_autoscale_abs=True,
        yaxis_min_abs=-5.0,
        yaxis_max_abs=15.0,
        yaxis_autoscale_delta=True,
        yaxis_min_delta=-1.5,
        yaxis_max_delta=1.5,
    )
    fig_auto = make_system_comparison_plotly_figure(merged_df, stats, auto_cfg)
    assert fig_auto.layout.yaxis.range is None
    assert fig_auto.layout.yaxis2.range is None

    invalid_cfg = SystemComparisonConfig(
        main_path=tmp_path / "main.csv",
        reference_path=tmp_path / "ref.csv",
        output_folder=tmp_path,
        yaxis_autoscale_abs=False,
        yaxis_min_abs=15.0,
        yaxis_max_abs=-5.0,
        yaxis_autoscale_delta=False,
        yaxis_min_delta=1.5,
        yaxis_max_delta=1.5,
    )
    fig_invalid = make_system_comparison_plotly_figure(merged_df, stats, invalid_cfg)
    assert fig_invalid.layout.yaxis.range is None
    assert fig_invalid.layout.yaxis2.range is None
