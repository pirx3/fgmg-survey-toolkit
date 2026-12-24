"""Tests for Time-Series QC tool: multi-column ASCII reader, stats/limits, Plotly HTML, CLI, and GUI."""

from __future__ import annotations

import shlex
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from typer.testing import CliRunner

from fgmg_survey_toolkit.cli import app as cli_app
from fgmg_survey_toolkit.core.readers.timeseries import (
    MultiColTimeSeries,
    inspect_tabular_ascii,
    read_multicol_timeseries,
)
from fgmg_survey_toolkit.core.timeseries import FrequencyInfo
from fgmg_survey_toolkit.core.tools.timeseries_qc import (
    TimeSeriesQcConfig,
    compute_column_qc_stats,
    make_timeseries_qc_plotly_figure,
    run_timeseries_qc,
)
from fgmg_survey_toolkit.gui.app import MainWindow
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command


def _qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _write_sample_qc_csv(path: Path) -> Path:
    """Create a 1 Hz CSV with Roll, Pitch, Heave, a non-numeric Status col, a NaN, spikes, and a 30s gap."""
    rows = ["Datetime,Roll,Pitch,Heave,Status"]
    t0 = pd.Timestamp("2026-09-05 10:00:00")
    for i in range(40):
        offset_s = i if i < 20 else i + 30  # 30-second gap between row 19 and 20
        ts = (t0 + pd.Timedelta(seconds=offset_s)).strftime("%Y-%m-%d %H:%M:%S")
        roll = 0.05 * np.sin(i * 0.3)
        pitch = -0.02 + 0.03 * np.cos(i * 0.25)
        heave = 0.01 * np.sin(i * 0.5)
        if i == 10:
            roll = 0.65  # Upper exceedance
        if i == 25:
            roll = -0.55  # Lower exceedance
        pitch_str = "" if i == 15 else f"{pitch:.4f}"  # 1 missing NaN
        rows.append(f"{ts},{roll:.4f},{pitch_str},{heave:.4f},OK")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_inspect_and_read_multicol_ascii_formats(tmp_path: Path) -> None:
    csv_path = _write_sample_qc_csv(tmp_path / "motion_qc.csv")
    preview = inspect_tabular_ascii(csv_path)
    assert preview.detected_datetime_col == "Datetime"
    assert preview.numeric_columns == ["Roll", "Pitch", "Heave"]
    assert "Status" not in preview.numeric_columns
    assert preview.detected_delimiter == ","

    logs: list[tuple[str, str]] = []
    ds = read_multicol_timeseries(
        csv_path,
        data_cols=["Roll", "Pitch"],
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert ds.datetime_label == "Datetime"
    assert ds.data_columns == ["Roll", "Pitch"]
    assert len(ds.data) == 40
    assert ds.frequency.frequency_hz == pytest.approx(1.0, abs=0.05)
    assert ds.frequency.large_gap_count == 1
    assert ds.frequency.max_gap_s == pytest.approx(31.0, abs=0.1)
    assert any(lvl == "warning" and "gap" in msg.lower() for lvl, msg in logs)

    # Separate Date + Time tab-delimited file
    tsv_path = tmp_path / "split_dt.txt"
    tsv_path.write_text(
        "Date\tTime\tDepth\tTemp\n"
        "2026-09-05\t10:00:00\t12.5\t14.1\n"
        "2026-09-05\t10:00:01\t12.6\t14.2\n"
        "2026-09-05\t10:00:02\t12.4\t14.0\n",
        encoding="utf-8",
    )
    tsv_prev = inspect_tabular_ascii(tsv_path)
    assert tsv_prev.detected_datetime_col == "Date + Time"
    assert tsv_prev.numeric_columns == ["Depth", "Temp"]
    tsv_ds = read_multicol_timeseries(tsv_path)
    assert tsv_ds.data_columns == ["Depth", "Temp"]
    assert len(tsv_ds.data) == 3

    # Whitespace-delimited with no header (header_row=0, value_start_row=1)
    nohdr = tmp_path / "no_header.txt"
    nohdr.write_text(
        "2026-09-05T10:00:00 1.2 3.4\n2026-09-05T10:00:01 1.3 3.5\n",
        encoding="utf-8",
    )
    nohdr_ds = read_multicol_timeseries(nohdr, header_row=0, value_start_row=1)
    assert nohdr_ds.data_columns == ["Col_2", "Col_3"]
    assert len(nohdr_ds.data) == 2


def test_timeseries_qc_stacked_limits_histograms_rolling_and_gaps(
    tmp_path: Path,
) -> None:
    csv_path = _write_sample_qc_csv(tmp_path / "sensor.csv")
    out_dir = tmp_path / "qc_out"

    cfg = TimeSeriesQcConfig(
        input_path=csv_path,
        output_folder=out_dir,
        data_columns=("Roll", "Pitch", "Heave"),
        layout_mode="Stacked",
        show_mean=True,
        show_1sigma=True,
        show_2sigma=True,
        lower_limit=-0.20,
        upper_limit=0.20,
        highlight_exceedances=True,
        break_gaps=True,
        rolling_window=5,
        include_histogram=True,
        save_csv=True,
        offline_html=False,
        vessel="Arctic",
        project_name="Data QC Test",
    )
    res = run_timeseries_qc(cfg)
    assert res.html_file.is_file()
    assert res.csv_file is not None and res.csv_file.is_file()
    assert len(res.column_stats) == 3

    roll_st = next(s for s in res.column_stats if s.column == "Roll")
    pitch_st = next(s for s in res.column_stats if s.column == "Pitch")
    assert roll_st.count == 40
    assert roll_st.missing_count == 0
    assert roll_st.exceedance_count == 2  # +0.65 and -0.55 outside [-0.2, +0.2]
    assert roll_st.in_spec_pct == pytest.approx(95.0)
    assert "User" in roll_st.limit_basis
    assert pitch_st.count == 39
    assert pitch_st.missing_count == 1

    # Verify figure structure: Table + Scattergl + Rolling + Exceedance markers + 3 Histograms
    ds = read_multicol_timeseries(csv_path, data_cols=["Roll", "Pitch", "Heave"])
    fig = make_timeseries_qc_plotly_figure(ds, res.column_stats, cfg)
    assert any(t.type == "table" for t in fig.data)
    hist_traces = [t for t in fig.data if t.type == "histogram"]
    assert len(hist_traces) == 3
    roll_trace = next(t for t in fig.data if t.name == "Roll")
    # Gap-breaking inserted one NaN row -> len == 41 instead of 40
    assert len(roll_trace.y) == 41
    assert np.isnan(roll_trace.y).sum() == 1
    assert any("Rolling (5)" in (t.name or "") for t in fig.data)
    assert any("Out of Limit" in (t.name or "") for t in fig.data)

    # Regression checks for clean layout & annotations:
    # 1. No Plotly placeholder "new text" annotations on histogram hlines
    ann_texts = [a.text for a in fig.layout.annotations]
    assert all(txt != "new text" for txt in ann_texts)
    # 2. Mean annotations sit cleanly inside plot (top left, positive xshift) — never outside left over y-axis
    mean_anns = [
        a for a in fig.layout.annotations if (a.text or "").startswith("Mean (")
    ]
    assert len(mean_anns) == 3
    assert all(a.xanchor == "left" and (a.xshift or 0) > 0 for a in mean_anns)
    # 3. Histogram "Count" x-axis label only appears on the bottom histogram row
    count_xaxes = [
        ax
        for k, ax in fig.layout.to_plotly_json().items()
        if k.startswith("xaxis")
        and isinstance(ax, dict)
        and ax.get("title", {}).get("text") == "Count"
    ]
    assert len(count_xaxes) == 1

    # Zero is a valid limit (not treated as disabled)
    res_zero = run_timeseries_qc(
        TimeSeriesQcConfig(
            input_path=csv_path,
            output_folder=tmp_path / "qc_zero",
            data_columns=("Roll",),
            lower_limit=0.0,
            upper_limit=None,
            save_csv=False,
            offline_html=False,
        )
    )
    assert res_zero.column_stats[0].limit_basis == "User (L=0)"
    assert res_zero.column_stats[0].exceedance_count > 0

    # Invalid reversed limits must raise clear ValueError
    with pytest.raises(ValueError, match="cannot be greater"):
        run_timeseries_qc(
            TimeSeriesQcConfig(
                input_path=csv_path,
                output_folder=tmp_path / "qc_bad",
                lower_limit=1.0,
                upper_limit=-1.0,
            )
        )


def test_timeseries_qc_overlay_mode_and_sigma_limits(tmp_path: Path) -> None:
    csv_path = _write_sample_qc_csv(tmp_path / "overlay.csv")
    cfg = TimeSeriesQcConfig(
        input_path=csv_path,
        output_folder=tmp_path / "out_overlay",
        data_columns=("Roll", "Heave"),
        layout_mode="Overlay",
        show_1sigma=True,
        show_2sigma=True,
        lower_limit=None,
        upper_limit=None,
        include_histogram=True,
        save_csv=False,
        offline_html=False,
    )
    res = run_timeseries_qc(cfg)
    assert res.html_file.is_file()
    assert res.csv_file is None
    assert res.column_stats[0].limit_basis == "±2σ"

    ds = read_multicol_timeseries(csv_path, data_cols=["Roll", "Heave"])
    fig = make_timeseries_qc_plotly_figure(ds, res.column_stats, cfg)
    assert fig.layout.barmode == "overlay"
    assert len([t for t in fig.data if t.type == "histogram"]) == 2
    # Multi-column Overlay must not draw unlabeled single-series σ/Mean annotations across other columns
    ann_texts = [a.text or "" for a in fig.layout.annotations]
    assert not any(
        t.startswith("Mean (") or "+1σ" in t or "+2σ" in t for t in ann_texts
    )

    # Single-column Overlay DOES draw Mean / ±1σ / ±2σ annotations
    single_cfg = TimeSeriesQcConfig(
        input_path=csv_path,
        output_folder=tmp_path / "out_overlay_single",
        data_columns=("Roll",),
        layout_mode="Overlay",
        show_mean=True,
        show_1sigma=True,
        show_2sigma=True,
        save_csv=False,
        offline_html=False,
    )
    single_res = run_timeseries_qc(single_cfg)
    single_ds = read_multicol_timeseries(csv_path, data_cols=["Roll"])
    single_fig = make_timeseries_qc_plotly_figure(
        single_ds, single_res.column_stats, single_cfg
    )
    single_anns = [a.text or "" for a in single_fig.layout.annotations]
    assert any(t.startswith("Mean (") for t in single_anns)

    # Column headers containing HTML tags / '%' are safely escaped in Plotly title and hovertemplate
    special_csv = tmp_path / "special.csv"
    special_csv.write_text(
        "Datetime,O2 <pct> (%)\n2026-09-05 10:00:00,98.1\n2026-09-05 10:00:01,98.5\n",
        encoding="utf-8",
    )
    special_cfg = TimeSeriesQcConfig(
        input_path=special_csv,
        output_folder=tmp_path / "out_special",
        title='<script>alert("x")</script>',
        save_csv=False,
        offline_html=False,
    )
    special_res = run_timeseries_qc(special_cfg)
    special_ds = read_multicol_timeseries(special_csv)
    special_fig = make_timeseries_qc_plotly_figure(
        special_ds, special_res.column_stats, special_cfg
    )
    assert "<script>" not in (special_fig.layout.title.text or "")
    trace0 = next(t for t in special_fig.data if t.type == "scattergl")
    assert "&lt;pct&gt; (%%)" in (trace0.hovertemplate or "")


def test_cli_timeseries_qc_and_cli_builder(tmp_path: Path) -> None:
    csv_path = _write_sample_qc_csv(tmp_path / "cli_data.csv")
    out_dir = tmp_path / "cli_qc_out"

    runner = CliRunner()
    cli_res = runner.invoke(
        cli_app,
        [
            "timeseries-qc",
            str(csv_path),
            "--out",
            str(out_dir),
            "--columns",
            "Roll,Heave",
            "--lower-limit",
            "-0.2",
            "--upper-limit",
            "0.2",
            "--rolling-window",
            "3",
            "--histogram",
            "--cdn-html",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert list(out_dir.glob("*_Data_QC.html"))
    assert list(out_dir.glob("*_QC_Statistics.csv"))

    # Invalid ISO-8601 --start returns clean exit code 1 (no raw traceback)
    bad_start = runner.invoke(
        cli_app,
        ["timeseries-qc", str(csv_path), "--start", "not-a-timestamp"],
    )
    assert bad_start.exit_code == 1
    assert "Invalid ISO-8601 timestamp" in bad_start.output

    cmd = build_cli_command(
        "timeseries_qc",
        {
            "input_path": str(csv_path),
            "output_folder": str(out_dir),
            "datetime_column": "Datetime",
            "data_columns": ["Roll", "Heave"],
            "layout_mode": "Overlay",
            "show_1sigma": False,
            "show_2sigma": True,
            "lower_limit": 0.0,
            "upper_limit": 1.5,
            "rolling_window": 10,
            "include_histogram": True,
            "save_csv": False,
            "offline_html": False,
        },
    )
    tokens = shlex.split(cmd)
    assert tokens[0:2] == ["fgmg-survey", "timeseries-qc"]
    assert "--columns" in tokens and "Roll,Heave" in tokens
    assert "--layout" in tokens and "Overlay" in tokens
    assert "--no-1sigma" in tokens
    assert "--lower-limit" in tokens and "0.0" in tokens
    assert "--upper-limit" in tokens and "1.5" in tokens
    assert "--rolling-window" in tokens and "10" in tokens
    assert "--histogram" in tokens
    assert "--no-csv" in tokens
    assert "--cdn-html" in tokens


def test_gui_timeseries_qc_live_column_discovery(tmp_path: Path) -> None:
    _qapp()
    csv_path = _write_sample_qc_csv(tmp_path / "gui_data.csv")
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    win = MainWindow(settings=settings)
    win._tool_list.setCurrentRow(5)
    assert win.current_form.tool.tool_id == "timeseries_qc"

    # Setting input_path triggers live ASCII header inspection and populates column widgets
    win.current_form.set_values({"input_path": str(csv_path)})
    vals = win.current_form.get_values()
    assert vals["datetime_column"] == "Datetime"
    assert vals["data_columns"] == ["Roll", "Pitch", "Heave"]
    assert vals["lower_limit"] is None
    assert vals["upper_limit"] is None

    # User selects subset of columns + explicit 0.0 lower limit
    win.current_form.set_values(
        {
            "data_columns": ["Roll", "Heave"],
            "lower_limit": "0.0",
            "upper_limit": "0.25",
            "layout_mode": "Overlay",
        }
    )
    updated = win.current_form.get_values()
    assert updated["data_columns"] == ["Roll", "Heave"]
    assert updated["lower_limit"] == 0.0
    assert updated["upper_limit"] == 0.25
    assert updated["layout_mode"] == "Overlay"

    # Saving settings then clearing lower_limit must remove the stale key from QSettings
    win.current_form.save_settings()
    win.current_form.set_values({"lower_limit": ""})
    win.current_form.save_settings()
    win.close()

    settings2 = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    win2 = MainWindow(settings=settings2)
    win2._tool_list.setCurrentRow(5)
    restored = win2.current_form.get_values()
    assert restored["lower_limit"] is None
    assert restored["upper_limit"] == 0.25
    win2.close()


def test_read_multicol_timeseries_filters_tz_aware_csv_with_naive_bounds(
    tmp_path: Path,
) -> None:
    """UTC-Z and offset-bearing CSV timestamps normalize to naive UTC for window filtering."""
    utc_csv = tmp_path / "utc_z.csv"
    utc_csv.write_text(
        "Datetime,Roll\n"
        "2026-09-05T09:59:59Z,0.1\n"
        "2026-09-05T10:00:00Z,0.2\n"
        "2026-09-05T10:00:01Z,0.3\n"
        "2026-09-05T10:00:02Z,0.4\n",
        encoding="utf-8",
    )
    ds_utc = read_multicol_timeseries(
        utc_csv,
        start_time=datetime(2026, 9, 5, 10, 0, 0),
        end_time=datetime(2026, 9, 5, 10, 0, 1),
    )
    assert ds_utc.data["Datetime"].dt.tz is None
    assert list(ds_utc.data["Datetime"]) == [
        pd.Timestamp("2026-09-05 10:00:00"),
        pd.Timestamp("2026-09-05 10:00:01"),
    ]
    assert list(ds_utc.data["Roll"]) == [0.2, 0.3]

    offset_csv = tmp_path / "offset.csv"
    offset_csv.write_text(
        "Datetime,Roll\n"
        "2026-09-05T11:59:59+02:00,1.0\n"
        "2026-09-05T12:00:00+02:00,2.0\n"
        "2026-09-05T12:00:01+02:00,3.0\n"
        "2026-09-05T12:00:02+02:00,4.0\n",
        encoding="utf-8",
    )
    ds_off = read_multicol_timeseries(
        offset_csv,
        start_time=datetime(2026, 9, 5, 10, 0, 0),
        end_time=datetime(2026, 9, 5, 10, 0, 1),
    )
    assert ds_off.data["Datetime"].dt.tz is None
    assert list(ds_off.data["Datetime"]) == [
        pd.Timestamp("2026-09-05 10:00:00"),
        pd.Timestamp("2026-09-05 10:00:01"),
    ]
    assert list(ds_off.data["Roll"]) == [2.0, 3.0]

    mixed_csv = tmp_path / "mixed_offsets.csv"
    mixed_csv.write_text(
        "Datetime,Roll\n"
        "2026-03-29T00:59:59+01:00,10.0\n"
        "2026-03-29T02:00:00+02:00,20.0\n"
        "2026-03-29T00:00:01Z,30.0\n"
        "2026-03-29T02:00:02+02:00,40.0\n",
        encoding="utf-8",
    )
    ds_mixed = read_multicol_timeseries(
        mixed_csv,
        start_time=datetime(2026, 3, 29, 0, 0, 0),
        end_time=datetime(2026, 3, 29, 0, 0, 1),
    )
    assert ds_mixed.data["Datetime"].dt.tz is None
    assert list(ds_mixed.data["Datetime"]) == [
        pd.Timestamp("2026-03-29 00:00:00"),
        pd.Timestamp("2026-03-29 00:00:01"),
    ]
    assert list(ds_mixed.data["Roll"]) == [20.0, 30.0]


def test_read_multicol_timeseries_filters_with_tz_aware_bounds(
    tmp_path: Path,
) -> None:
    """Timezone-aware start_time/end_time bounds convert to naive UTC before filtering."""
    naive_csv = tmp_path / "naive.csv"
    naive_csv.write_text(
        "Datetime,Roll\n"
        "2026-09-05 09:59:59,0.1\n"
        "2026-09-05 10:00:00,0.2\n"
        "2026-09-05 10:00:01,0.3\n"
        "2026-09-05 10:00:02,0.4\n",
        encoding="utf-8",
    )
    tz_plus2 = timezone(timedelta(hours=2))
    ds = read_multicol_timeseries(
        naive_csv,
        start_time=datetime(2026, 9, 5, 12, 0, 0, tzinfo=tz_plus2),
        end_time=datetime(2026, 9, 5, 10, 0, 1, tzinfo=UTC),
    )
    assert ds.data["Datetime"].dt.tz is None
    assert list(ds.data["Datetime"]) == [
        pd.Timestamp("2026-09-05 10:00:00"),
        pd.Timestamp("2026-09-05 10:00:01"),
    ]
    assert list(ds.data["Roll"]) == [0.2, 0.3]


def test_read_multicol_timeseries_matches_numeric_header_name_before_index(
    tmp_path: Path,
) -> None:
    """Numeric string column headers (e.g. '0', '2') match by exact name before 1-based index."""
    zero_csv = tmp_path / "zero_header.csv"
    zero_csv.write_text(
        "0,Value\n2026-09-05 10:00:00,1.5\n2026-09-05 10:00:01,2.5\n",
        encoding="utf-8",
    )
    ds_zero = read_multicol_timeseries(zero_csv, datetime_col="0")
    assert ds_zero.datetime_label == "0"
    assert list(ds_zero.data["Value"]) == [1.5, 2.5]

    two_csv = tmp_path / "two_header.csv"
    two_csv.write_text(
        "2,Other\n2026-09-05 10:00:00,3.5\n2026-09-05 10:00:01,4.5\n",
        encoding="utf-8",
    )
    ds_two = read_multicol_timeseries(two_csv, datetime_col="2")
    assert ds_two.datetime_label == "2"
    assert list(ds_two.data["Other"]) == [3.5, 4.5]


def test_read_multicol_timeseries_falls_back_to_string_positional_index(
    tmp_path: Path,
) -> None:
    """A numeric datetime_col string still acts as a 1-based index when no header matches."""
    csv_path = tmp_path / "named_headers.csv"
    csv_path.write_text(
        "Timestamp,Roll\n2026-09-05 10:00:00,0.5\n2026-09-05 10:00:01,0.6\n",
        encoding="utf-8",
    )
    ds = read_multicol_timeseries(csv_path, datetime_col="1")
    assert ds.datetime_label == "Timestamp"
    assert list(ds.data["Roll"]) == [0.5, 0.6]

    with pytest.raises(ValueError, match="out of range"):
        read_multicol_timeseries(csv_path, datetime_col="0")


def test_timeseries_qc_decimated_series_preserves_segments_and_breaks_true_gaps(
    tmp_path: Path,
) -> None:
    """Decimated continuous series must not break every segment; true gaps still insert NaN breaks."""
    n = 1_300_000  # stride = ceil(1_300_000 / 250_000) = 6 > default gap_multiplier (5.0)
    t0 = np.datetime64("2026-09-05T00:00:00", "s")
    offsets = np.arange(n, dtype="timedelta64[s]")
    vals = np.linspace(0.0, 10.0, n, dtype=float)

    cfg = TimeSeriesQcConfig(
        input_path=tmp_path / "decimated.csv",
        output_folder=tmp_path / "out",
        data_columns=("Sensor",),
        layout_mode="Stacked",
        break_gaps=True,
        rolling_window=0,
        include_histogram=False,
        highlight_exceedances=False,
        save_csv=False,
        offline_html=False,
    )

    df_cont = pd.DataFrame({"Datetime": pd.Series(t0 + offsets), "Sensor": vals})
    freq_cont = FrequencyInfo(
        frequency_hz=1.0,
        sample_count=n,
        median_dt_s=1.0,
        large_gap_count=0,
        max_gap_s=0.0,
    )
    ds_cont = MultiColTimeSeries(
        source_path=cfg.input_path,
        datetime_label="Datetime",
        data_columns=["Sensor"],
        data=df_cont,
        frequency=freq_cont,
        total_rows_raw=n,
        dropped_invalid_dt_rows=0,
    )
    stats_cont = [compute_column_qc_stats(df_cont, "Sensor", freq_cont)]
    fig_cont = make_timeseries_qc_plotly_figure(ds_cont, stats_cont, cfg)
    trace_cont = next(t for t in fig_cont.data if t.type == "scattergl")
    y_cont = np.asarray(trace_cont.y, dtype=float)
    assert len(y_cont) > 0
    assert int(np.isnan(y_cont).sum()) == 0

    # Insert one narrow true gap (+10s) and one large true gap (+60s) into the decimated series
    offsets_gap = offsets.copy()
    offsets_gap[300_000:] += np.timedelta64(10, "s")
    offsets_gap[650_000:] += np.timedelta64(60, "s")
    df_gap = pd.DataFrame({"Datetime": pd.Series(t0 + offsets_gap), "Sensor": vals})
    freq_gap = FrequencyInfo(
        frequency_hz=1.0,
        sample_count=n,
        median_dt_s=1.0,
        large_gap_count=2,
        max_gap_s=61.0,
    )
    ds_gap = MultiColTimeSeries(
        source_path=cfg.input_path,
        datetime_label="Datetime",
        data_columns=["Sensor"],
        data=df_gap,
        frequency=freq_gap,
        total_rows_raw=n,
        dropped_invalid_dt_rows=0,
    )
    stats_gap = [compute_column_qc_stats(df_gap, "Sensor", freq_gap)]
    fig_gap = make_timeseries_qc_plotly_figure(ds_gap, stats_gap, cfg)
    trace_gap = next(t for t in fig_gap.data if t.type == "scattergl")
    y_gap = np.asarray(trace_gap.y, dtype=float)
    assert int(np.isnan(y_gap).sum()) == 2


def test_timeseries_qc_stacked_handles_many_columns_without_spacing_error(
    tmp_path: Path,
) -> None:
    """Stacked layout with >= 51 numeric columns must keep vertical_spacing below Plotly's limit."""
    n_cols = 52  # total_rows = 53 >= 52
    cols = [f"Ch_{i:02d}" for i in range(n_cols)]
    times = pd.date_range("2026-09-05 10:00:00", periods=5, freq="1s")
    data: dict[str, object] = {"Datetime": times}
    for i, col in enumerate(cols):
        data[col] = np.linspace(float(i), float(i) + 1.0, len(times))
    df = pd.DataFrame(data)
    freq = FrequencyInfo(
        frequency_hz=1.0,
        sample_count=len(times),
        median_dt_s=1.0,
        large_gap_count=0,
        max_gap_s=0.0,
    )
    ds = MultiColTimeSeries(
        source_path=tmp_path / "many_cols.csv",
        datetime_label="Datetime",
        data_columns=cols,
        data=df,
        frequency=freq,
        total_rows_raw=len(times),
        dropped_invalid_dt_rows=0,
    )
    stats_list = [compute_column_qc_stats(df, col, freq) for col in cols]
    cfg = TimeSeriesQcConfig(
        input_path=ds.source_path,
        output_folder=tmp_path / "out",
        data_columns=tuple(cols),
        layout_mode="Stacked",
        show_mean=False,
        show_1sigma=False,
        show_2sigma=False,
        include_histogram=False,
        highlight_exceedances=False,
        save_csv=False,
        offline_html=False,
    )

    fig = make_timeseries_qc_plotly_figure(ds, stats_list, cfg)
    assert isinstance(fig, go.Figure)
    assert len([t for t in fig.data if t.type == "scattergl"]) == n_cols


def test_timeseries_qc_stacked_escapes_html_in_subplot_titles(
    tmp_path: Path,
) -> None:
    """Stacked subplot titles must escape HTML metacharacters in column names (with and without histograms)."""
    col = "O2 <pct> & raw"
    times = pd.date_range("2026-09-05 10:00:00", periods=5, freq="1s")
    df = pd.DataFrame({"Datetime": times, col: [98.1, 98.3, 98.2, 98.4, 98.5]})
    freq = FrequencyInfo(
        frequency_hz=1.0,
        sample_count=len(times),
        median_dt_s=1.0,
        large_gap_count=0,
        max_gap_s=0.0,
    )
    ds = MultiColTimeSeries(
        source_path=tmp_path / "html_col.csv",
        datetime_label="Datetime",
        data_columns=[col],
        data=df,
        frequency=freq,
        total_rows_raw=len(times),
        dropped_invalid_dt_rows=0,
    )
    stats_list = [compute_column_qc_stats(df, col, freq)]

    for include_histogram in (False, True):
        cfg = TimeSeriesQcConfig(
            input_path=ds.source_path,
            output_folder=tmp_path / f"out_hist_{include_histogram}",
            data_columns=(col,),
            layout_mode="Stacked",
            include_histogram=include_histogram,
            save_csv=False,
            offline_html=False,
        )
        fig = make_timeseries_qc_plotly_figure(ds, stats_list, cfg)
        ann_texts = [a.text or "" for a in fig.layout.annotations]
        assert "O2 &lt;pct&gt; &amp; raw" in ann_texts
        if include_histogram:
            assert "O2 &lt;pct&gt; &amp; raw Distribution" in ann_texts
        assert all("<pct>" not in txt for txt in ann_texts)
        table_col_cells = list(fig.data[0].cells.values[0])
        assert "O2 &lt;pct&gt; &amp; raw" in table_col_cells
        assert all("<pct>" not in str(cell) for cell in table_col_cells)
        assert fig.layout.yaxis.title.text == "O2 &lt;pct&gt; &amp; raw"
