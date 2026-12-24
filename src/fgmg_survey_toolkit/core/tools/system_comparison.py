"""Generic two-system ASCII time-series comparison engine (A4 PDF/PNG, CSV, WebGL Plotly HTML)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from matplotlib.axes import Axes
from matplotlib.dates import DateFormatter
from matplotlib.figure import Figure
from plotly.subplots import make_subplots

from fgmg_survey_toolkit.core.models import (
    VESSEL_LIST,
    LogCallback,
    ProgressCallback,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.timeseries import read_generic_timeseries
from fgmg_survey_toolkit.core.reporting import (
    A4_INCHES,
    COLOR_SV,
    COLOR_TEMP,
    FACECOLOR_DEFAULT,
    GRID_COLOR,
    add_optional_logos,
    add_styled_mpl_table,
    build_pdf_metadata,
    build_report_suptitle,
    build_styled_plotly_table,
    escape_plotly_html,
    make_timestamp_prefix,
    save_matplotlib_figure_outputs,
)
from fgmg_survey_toolkit.core.timeseries import (
    align_time_systems,
    calculate_sampling_frequency,
    filter_time_window,
    merge_aligned_timestamps,
    remove_outliers_sigma,
)

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

_SYS_COMPANY_LOGO_LOC: tuple[float, float] = (0.05, 1.62)
_SYS_CLIENT_LOGO_LOC: tuple[float, float] = (0.91, 1.62)
_TABLE_HEADER_COLOR = "#6788b1"
_OUTLIER_SIGMA = 2.0


@dataclass(slots=True)
class SystemComparisonConfig:
    """Input configuration for comparing two generic ASCII/CSV time-series files."""

    main_path: Path
    reference_path: Path
    output_folder: Path
    main_name: str = "Main System"
    reference_name: str = "Reference System"
    main_adjustment: float = 0.0
    reference_adjustment: float = 0.0
    main_time_system: str = "UTC"
    reference_time_system: str = "UTC"
    main_header_row: int = 1
    main_value_row: int = 2
    main_datetime_col: int = 1
    main_value_col: int = 2
    reference_header_row: int = 1
    reference_value_row: int = 2
    reference_datetime_col: int = 1
    reference_value_col: int = 2
    vessel: str = VESSEL_LIST[0]
    location: str = ""
    project_name: str = ""
    client_name: str = ""
    title: str = "System Comparison Report"
    company_logo: Path | None = None
    client_logo: Path | None = None
    leap_seconds: int = 18
    start_time: str | datetime | None = None
    end_time: str | datetime | None = None
    remove_outliers: bool = False
    yaxis_autoscale_abs: bool = True
    yaxis_min_abs: float | None = None
    yaxis_max_abs: float | None = None
    yaxis_autoscale_delta: bool = True
    yaxis_min_delta: float = -0.5
    yaxis_max_delta: float = 0.5
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    offline_html: bool = True


@dataclass(slots=True)
class SystemComparisonStats:
    """Summary statistics for two compared time-series and their delta (Main − Reference)."""

    observations_count: int
    frequency_hz: float
    time_system_label: str
    start_time: pd.Timestamp
    end_time: pd.Timestamp
    value_label: str
    main_mean: float
    main_sd2: float
    main_min: float
    main_max: float
    ref_mean: float
    ref_sd2: float
    ref_min: float
    ref_max: float
    delta_mean: float
    delta_sd2: float
    delta_rms: float
    delta_min: float
    delta_max: float
    outliers_removed: int = 0


@dataclass(slots=True)
class SystemComparisonResult:
    """Outputs produced by a System Comparison run."""

    output_folder: Path
    merged_df: pd.DataFrame
    stats: SystemComparisonStats
    pdf_file: Path
    png_file: Path | None = None
    csv_file: Path | None = None
    html_file: Path | None = None


def _basic_series_stats(vals: np.ndarray) -> tuple[float, float, float, float]:
    return (
        float(np.mean(vals)),
        float(np.std(vals, ddof=0) * 2.0),
        float(np.min(vals)),
        float(np.max(vals)),
    )


def compute_system_comparison_stats(
    merged_df: pd.DataFrame,
    *,
    time_system_label: str,
    value_label: str,
    outliers_removed: int = 0,
    log: LogCallback | None = None,
) -> SystemComparisonStats:
    """Compute Mean, ±2σ (95%, ddof=0), RMS, Min, and Max for Main, Reference, and Delta."""
    freq = calculate_sampling_frequency(
        merged_df["Datetime"], log=log, source_label="merged dataset"
    )
    main_vals = merged_df["Value_Main"].to_numpy(dtype=float)
    ref_vals = merged_df["Value_Reference"].to_numpy(dtype=float)
    delta_vals = merged_df["Delta"].to_numpy(dtype=float)

    main_mean, main_sd2, main_min, main_max = _basic_series_stats(main_vals)
    ref_mean, ref_sd2, ref_min, ref_max = _basic_series_stats(ref_vals)
    delta_mean, delta_sd2, delta_min, delta_max = _basic_series_stats(delta_vals)

    return SystemComparisonStats(
        observations_count=int(len(merged_df)),
        frequency_hz=freq.frequency_hz,
        time_system_label=time_system_label,
        start_time=pd.Timestamp(merged_df["Datetime"].min()),
        end_time=pd.Timestamp(merged_df["Datetime"].max()),
        value_label=value_label,
        main_mean=main_mean,
        main_sd2=main_sd2,
        main_min=main_min,
        main_max=main_max,
        ref_mean=ref_mean,
        ref_sd2=ref_sd2,
        ref_min=ref_min,
        ref_max=ref_max,
        delta_mean=delta_mean,
        delta_sd2=delta_sd2,
        delta_rms=float(np.sqrt(np.mean(delta_vals**2))),
        delta_min=delta_min,
        delta_max=delta_max,
        outliers_removed=outliers_removed,
    )


def _build_comparison_titles(
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
) -> tuple[str, str, str]:
    left_lines = [f"Vessel: {config.vessel}"]
    if config.location.strip():
        left_lines.append(f"Location: {config.location.strip()}")
    left_lines.append(f"\nMain System: {config.main_name}")
    left_lines.append(f"Reference System: {config.reference_name}")
    if config.main_adjustment != 0.0 or config.reference_adjustment != 0.0:
        left_lines.append(
            f"\nAdjustments: Main {config.main_adjustment:+.3f} | "
            f"Ref {config.reference_adjustment:+.3f}"
        )
    title_left = "\n".join(left_lines)

    title_right = (
        f"Start Logging: {stats.start_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n"
        f"End Logging: {stats.end_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n\n"
        f"Total Observations: {stats.observations_count} at {stats.frequency_hz:.1f} Hz"
    )

    super_title = build_report_suptitle(
        config.title or "System Comparison Report",
        project_name=config.project_name,
        client_name=config.client_name,
    )
    return super_title, title_left, title_right


def _add_comparison_table(
    ax: Axes,
    *,
    cell_text: list[list[str]],
    col_labels: tuple[str, ...],
    col_widths: list[float],
    bbox: tuple[float, float, float, float],
) -> None:
    add_styled_mpl_table(
        ax,
        cell_text=cell_text,
        col_labels=col_labels,
        col_widths=col_widths,
        bbox=bbox,
        header_color=_TABLE_HEADER_COLOR,
        row_loc="left",
        font_size=7,
    )


def _plot_absolute_panel(
    ax_abs: Axes,
    times: np.ndarray,
    merged_df: pd.DataFrame,
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
) -> None:
    ax_abs.set_title(
        f"{config.main_name} vs. {config.reference_name}",
        fontsize=8,
        pad=10,
    )
    ax_abs.plot(
        times,
        merged_df["Value_Main"].to_numpy(),
        color=COLOR_SV,
        linewidth=1.4,
        alpha=0.85,
        label=config.main_name,
    )
    ax_abs.plot(
        times,
        merged_df["Value_Reference"].to_numpy(),
        color=COLOR_TEMP,
        linewidth=1.3,
        alpha=0.85,
        label=config.reference_name,
    )
    ax_abs.set_ylabel(stats.value_label, fontsize=7)
    ax_abs.legend(fontsize=7, loc="upper left")
    if (
        not config.yaxis_autoscale_abs
        and config.yaxis_min_abs is not None
        and config.yaxis_max_abs is not None
        and config.yaxis_min_abs < config.yaxis_max_abs
    ):
        ax_abs.set_ylim(config.yaxis_min_abs, config.yaxis_max_abs)

    tbl_cols = ("Description", "Mean", "SD (±2σ 95%)", "Min", "Max")
    abs_rows = [
        [
            config.main_name,
            f"{stats.main_mean:.3f}",
            f"±{stats.main_sd2:.3f}",
            f"{stats.main_min:.3f}",
            f"{stats.main_max:.3f}",
        ],
        [
            config.reference_name,
            f"{stats.ref_mean:.3f}",
            f"±{stats.ref_sd2:.3f}",
            f"{stats.ref_min:.3f}",
            f"{stats.ref_max:.3f}",
        ],
    ]
    _add_comparison_table(
        ax_abs,
        cell_text=abs_rows,
        col_labels=tbl_cols,
        col_widths=[0.36, 0.16, 0.16, 0.16, 0.16],
        bbox=(0.0, -0.41, 1.0, 0.27),
    )


def _plot_delta_panel(
    ax_delta: Axes,
    times: np.ndarray,
    merged_df: pd.DataFrame,
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
) -> None:
    ax_delta.plot(
        times,
        merged_df["Delta"].to_numpy(),
        color=COLOR_SV,
        linewidth=1.4,
        alpha=0.85,
        label="Delta (Main − Reference)",
    )
    ax_delta.axhline(0.0, color=GRID_COLOR, linestyle="dotted", linewidth=0.8)
    ax_delta.set_ylabel("Delta", fontsize=7)
    ax_delta.legend(fontsize=7, loc="upper left")
    ax_delta.set_title(
        f"Difference: {config.main_name} − {config.reference_name}",
        fontsize=8,
        pad=10,
    )
    if (
        not config.yaxis_autoscale_delta
        and config.yaxis_min_delta < config.yaxis_max_delta
    ):
        ax_delta.set_ylim(config.yaxis_min_delta, config.yaxis_max_delta)

    delta_cols = ("Description", "Mean", "SD (±2σ 95%)", "RMS", "Range")
    delta_row = [
        [
            "Delta (Main − Ref)",
            f"{stats.delta_mean:+.3f}",
            f"±{stats.delta_sd2:.3f}",
            f"{stats.delta_rms:.3f}",
            f"[{stats.delta_min:+.3f}, {stats.delta_max:+.3f}]",
        ]
    ]
    _add_comparison_table(
        ax_delta,
        cell_text=delta_row,
        col_labels=delta_cols,
        col_widths=[0.30, 0.15, 0.17, 0.14, 0.24],
        bbox=(0.0, -0.34, 1.0, 0.19),
    )


def make_system_comparison_figure(
    merged_df: pd.DataFrame,
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
    *,
    log: LogCallback | None = None,
) -> Figure:
    """Create a full A4 Matplotlib Figure for two-system comparison (Absolute + Delta)."""
    super_title, title_left, title_right = _build_comparison_titles(stats, config)

    fig, (ax_abs, ax_delta) = plt.subplots(
        2, 1, figsize=A4_INCHES, constrained_layout=False
    )
    fig.subplots_adjust(left=0.11, right=0.90, top=0.77, bottom=0.15, hspace=0.62)
    fig.suptitle(super_title, fontsize=10, weight="bold", y=0.97)

    for ax in (ax_abs, ax_delta):
        ax.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax.set_facecolor(FACECOLOR_DEFAULT)
        ax.tick_params(labelcolor="black", labelsize=7)
        ax.set_xlabel(f"Time ({stats.time_system_label})", fontsize=7)
        ax.xaxis.set_major_formatter(DateFormatter("%H:%M"))

    ax_abs.set_title(title_left, loc="left", fontsize=8, y=1.13, pad=0)
    ax_abs.set_title(title_right, loc="right", fontsize=8, y=1.13, pad=0)

    times = merged_df["Datetime"].to_numpy()
    _plot_absolute_panel(ax_abs, times, merged_df, stats, config)
    _plot_delta_panel(ax_delta, times, merged_df, stats, config)

    ax_delta.annotate(
        f"Main file: {config.main_path.name}\nReference file: {config.reference_path.name}",
        xy=(1.0, -0.49),
        xycoords="axes fraction",
        ha="right",
        va="center",
        fontsize=6,
    )

    add_optional_logos(
        ax_abs,
        company_logo=config.company_logo,
        client_logo=config.client_logo,
        company_loc=_SYS_COMPANY_LOGO_LOC,
        client_loc=_SYS_CLIENT_LOGO_LOC,
        log=log,
    )
    return fig


def _build_comparison_plotly_table(
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
) -> go.Table:
    headers = ["Series", "Mean", "SD ±2σ (95%)", "Min", "Max"]
    cells = [
        [
            escape_plotly_html(config.main_name),
            escape_plotly_html(config.reference_name),
            "Delta (Main − Ref)",
        ],
        [
            f"{stats.main_mean:.4f}",
            f"{stats.ref_mean:.4f}",
            f"{stats.delta_mean:+.4f}",
        ],
        [
            f"±{stats.main_sd2:.4f}",
            f"±{stats.ref_sd2:.4f}",
            f"±{stats.delta_sd2:.4f}",
        ],
        [
            f"{stats.main_min:.4f}",
            f"{stats.ref_min:.4f}",
            f"{stats.delta_min:+.4f}",
        ],
        [
            f"{stats.main_max:.4f}",
            f"{stats.ref_max:.4f}",
            f"{stats.delta_max:+.4f}",
        ],
    ]
    return build_styled_plotly_table(headers, cells)


def make_system_comparison_plotly_figure(
    merged_df: pd.DataFrame,
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
) -> go.Figure:
    """Build a WebGL-accelerated interactive Plotly HTML report for System Comparison."""
    title = config.title or "System Comparison Report"
    subtitle = (
        f"{config.main_name} vs. {config.reference_name} | "
        f"Vessel: {config.vessel} | "
        f"{stats.observations_count} epochs @ {stats.frequency_hz:.1f} Hz ({stats.time_system_label}) | "
        f"Mean Δ: {stats.delta_mean:+.3f} (±{stats.delta_sd2:.3f} 2σ, RMS {stats.delta_rms:.3f})"
    )

    safe_main = escape_plotly_html(config.main_name)
    safe_ref = escape_plotly_html(config.reference_name)

    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        specs=[
            [{"type": "table"}],
            [{"type": "xy"}],
            [{"type": "xy"}],
        ],
        row_heights=[0.18, 0.41, 0.41],
        vertical_spacing=0.08,
        subplot_titles=(
            "Comparison Summary",
            f"{safe_main} vs. {safe_ref}",
            f"Delta ({safe_main} − {safe_ref})",
        ),
    )

    fig.add_trace(_build_comparison_plotly_table(stats, config), row=1, col=1)

    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["Value_Main"],
            mode="lines",
            name=config.main_name,
            line={"color": COLOR_SV, "width": 1.6},
            hovertemplate="%{x}<br>Main: %{y:.4f}<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["Value_Reference"],
            mode="lines",
            name=config.reference_name,
            line={"color": COLOR_TEMP, "width": 1.4},
            hovertemplate="%{x}<br>Ref: %{y:.4f}<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["Delta"],
            mode="lines",
            name="Delta (Main − Ref)",
            line={"color": COLOR_SV, "width": 1.5},
            hovertemplate="%{x}<br>Δ: %{y:+.4f}<extra></extra>",
        ),
        row=3,
        col=1,
    )
    fig.add_hline(y=0.0, line_dash="dot", line_color="grey", row=3, col=1)

    fig.update_yaxes(title_text=escape_plotly_html(stats.value_label), row=2, col=1)
    if (
        not config.yaxis_autoscale_abs
        and config.yaxis_min_abs is not None
        and config.yaxis_max_abs is not None
        and config.yaxis_min_abs < config.yaxis_max_abs
    ):
        fig.update_yaxes(
            range=[config.yaxis_min_abs, config.yaxis_max_abs],
            row=2,
            col=1,
        )
    fig.update_yaxes(title_text="Delta", row=3, col=1)
    if (
        not config.yaxis_autoscale_delta
        and config.yaxis_min_delta < config.yaxis_max_delta
    ):
        fig.update_yaxes(
            range=[config.yaxis_min_delta, config.yaxis_max_delta],
            row=3,
            col=1,
        )
    fig.update_xaxes(title_text=f"Time ({stats.time_system_label})", row=3, col=1)
    fig.update_layout(
        title={
            "text": (
                f"<b>{escape_plotly_html(title)}</b>"
                f"<br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            "x": 0.5,
            "y": 0.98,
            "yref": "container",
        },
        template="plotly_white",
        height=1050,
        margin={"t": 110, "b": 60, "l": 70, "r": 40},
        legend={"orientation": "h", "y": -0.05, "x": 0.0},
    )
    return fig


def _load_and_merge_systems(
    config: SystemComparisonConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[pd.DataFrame, str, str, int]:
    main_series = read_generic_timeseries(
        config.main_path,
        role="Main",
        header_row=config.main_header_row,
        value_start_row=config.main_value_row,
        datetime_col=config.main_datetime_col,
        value_col=config.main_value_col,
        log=log,
    )
    if progress:
        progress(20)

    check_cancelled(cancel_event)
    ref_series = read_generic_timeseries(
        config.reference_path,
        role="Reference",
        header_row=config.reference_header_row,
        value_start_row=config.reference_value_row,
        datetime_col=config.reference_datetime_col,
        value_col=config.reference_value_col,
        log=log,
    )
    if progress:
        progress(40)

    check_cancelled(cancel_event)
    df_main, df_ref, ts_label = align_time_systems(
        main_series.data,
        config.main_time_system,
        ref_series.data,
        config.reference_time_system,
        leap_seconds=config.leap_seconds,
        log=log,
    )

    df_main["Value_Main"] = df_main["Value_Main"] + float(config.main_adjustment)
    df_ref["Value_Reference"] = df_ref["Value_Reference"] + float(
        config.reference_adjustment
    )
    merged = merge_aligned_timestamps(
        df_main,
        df_ref,
        left_label=config.main_path.name,
        right_label=config.reference_path.name,
        empty_message=(
            "Main and Reference files have no overlapping timestamps. "
            "Check time systems (UTC vs GPS) and leap seconds."
        ),
        log=log,
    )

    merged = filter_time_window(
        merged,
        start_time=config.start_time,
        end_time=config.end_time,
    )
    if merged.empty:
        raise ValueError(
            "No overlapping epochs remain within the specified time window."
        )

    merged["Delta"] = merged["Value_Main"] - merged["Value_Reference"]

    outliers_removed = 0
    if config.remove_outliers:
        merged, outliers_removed = remove_outliers_sigma(
            merged,
            columns=["Value_Main", "Value_Reference", "Delta"],
            sigma=_OUTLIER_SIGMA,
            log=log,
        )
        if merged.empty:
            raise ValueError("All observations were removed by outlier filtering.")

    if progress:
        progress(60)
    return merged, ts_label, main_series.value_label, outliers_removed


def _export_comparison_outputs(
    merged: pd.DataFrame,
    stats: SystemComparisonStats,
    config: SystemComparisonConfig,
    out_dir: Path,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[Path, Path | None, Path | None, Path | None]:
    now = datetime.now()
    timestamp = make_timestamp_prefix(now)
    report_title = config.title or "System Comparison Report"
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title=report_title,
        created=now,
    )

    pdf_path = out_dir / f"{timestamp}_System_Comparison_Report.pdf"
    fig = make_system_comparison_figure(merged, stats, config, log=log)
    png_path = save_matplotlib_figure_outputs(
        fig,
        pdf_path,
        pdf_metadata=pdf_metadata,
        save_png=config.save_png,
    )
    if png_path is not None:
        emit_log(log, "info", f"Saved PNG: {png_path.name}")
    emit_log(log, "success", f"Saved System Comparison PDF: {pdf_path}")

    if progress:
        progress(80)

    check_cancelled(cancel_event)
    csv_path: Path | None = None
    if config.save_csv:
        csv_path = pdf_path.with_suffix(".csv")
        merged.to_csv(csv_path, index=False, float_format="%.8f")
        emit_log(log, "success", f"Saved System Comparison CSV: {csv_path}")

    check_cancelled(cancel_event)
    html_path: Path | None = None
    if config.save_html:
        html_path = pdf_path.with_suffix(".html")
        include_js: bool | str = True if config.offline_html else "cdn"
        html_fig = make_system_comparison_plotly_figure(merged, stats, config)
        html_fig.write_html(str(html_path), include_plotlyjs=include_js)
        emit_log(log, "success", f"Saved interactive HTML: {html_path}")

    if progress:
        progress(100)
    return pdf_path, png_path, csv_path, html_path


def run_system_comparison(
    config: SystemComparisonConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SystemComparisonResult:
    """Compare two generic ASCII/CSV time-series files and export PDF, PNG, CSV, and HTML."""
    check_cancelled(cancel_event)

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    merged, ts_label, value_label, outliers_removed = _load_and_merge_systems(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )

    check_cancelled(cancel_event)
    stats = compute_system_comparison_stats(
        merged,
        time_system_label=ts_label,
        value_label=value_label,
        outliers_removed=outliers_removed,
        log=log,
    )
    emit_log(
        log,
        "info",
        f"Matched {stats.observations_count} epochs ({stats.frequency_hz:.2f} Hz, {ts_label}) | "
        f"Mean Δ: {stats.delta_mean:+.3f} (±{stats.delta_sd2:.3f} 2σ) | RMS: {stats.delta_rms:.3f}",
    )

    pdf_path, png_path, csv_path, html_path = _export_comparison_outputs(
        merged,
        stats,
        config,
        out_dir,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )

    return SystemComparisonResult(
        output_folder=out_dir,
        merged_df=merged,
        stats=stats,
        pdf_file=pdf_path,
        png_file=png_path,
        csv_file=csv_path,
        html_file=html_path,
    )
