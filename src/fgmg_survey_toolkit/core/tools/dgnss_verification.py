"""Unified DGNSS Verification engine (static/dynamic, optional histograms, PDF/PNG/CSV/Plotly HTML)."""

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
from matplotlib.figure import Figure
from matplotlib.ticker import FormatStrFormatter
from plotly.subplots import make_subplots

from fgmg_survey_toolkit.core.models import (
    VESSEL_LIST,
    LogCallback,
    ProgressCallback,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.gnss import read_gnss_position_file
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

_DGNSS_COMPANY_LOGO_LOC: tuple[float, float] = (0.05, 1.59)
_DGNSS_CLIENT_LOGO_LOC: tuple[float, float] = (0.91, 1.59)
_HIST_AXES_WIDTH = 0.62
_HIST_TABLE_SCALE = 0.75 / _HIST_AXES_WIDTH
_TABLE_HEADER_COLOR = "#6788b1"


@dataclass(slots=True)
class DgnssVerificationConfig:
    """Input configuration for DGNSS position verification (static or dynamic)."""

    observed_path: Path
    reference_path: Path
    output_folder: Path
    observed_name: str = "Observed GNSS"
    reference_name: str = "Reference GNSS PPP"
    observed_time_system: str = "UTC"
    reference_time_system: str = "GPS"
    vessel: str = VESSEL_LIST[0]
    location: str = ""
    project_name: str = ""
    client_name: str = ""
    title: str = "GNSS Verification Report"
    company_logo: Path | None = None
    client_logo: Path | None = None
    dynamic: bool = False
    include_histogram: bool = False
    plot_margin: float = 0.1
    leap_seconds: int = 18
    start_time: str | datetime | None = None
    end_time: str | datetime | None = None
    remove_outliers: bool = False
    kmall_position_sensor: str = "Primary (Active)"
    kmall_resample_1hz: bool = True
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    offline_html: bool = True


@dataclass(slots=True)
class DgnssStats:
    """Summary statistics for merged DGNSS verification epochs."""

    observations_count: int
    frequency_hz: float
    time_system_label: str
    start_time: pd.Timestamp
    end_time: pd.Timestamp
    obs_mean_e: float
    obs_mean_n: float
    obs_sd2_e: float
    obs_sd2_n: float
    ref_mean_e: float
    ref_mean_n: float
    ref_sd2_e: float
    ref_sd2_n: float
    delta_mean_e: float
    delta_mean_n: float
    delta_sd2_e: float
    delta_sd2_n: float
    drms_2d: float
    drms2_2d: float
    p95_radial: float
    outliers_removed: int = 0


@dataclass(slots=True)
class DgnssVerificationResult:
    """Outputs produced by a DGNSS verification run."""

    output_folder: Path
    merged_df: pd.DataFrame
    stats: DgnssStats
    pdf_file: Path
    png_file: Path | None = None
    csv_file: Path | None = None
    html_file: Path | None = None


def compute_dgnss_stats(
    merged_df: pd.DataFrame,
    *,
    time_system_label: str,
    outliers_removed: int = 0,
    log: LogCallback | None = None,
) -> DgnssStats:
    """Compute Fugro 2σ (ddof=0) and 2D radial verification statistics."""
    freq = calculate_sampling_frequency(
        merged_df["Datetime"], log=log, source_label="merged dataset"
    )
    de = merged_df["Delta Easting"].to_numpy(dtype=float)
    dn = merged_df["Delta Northing"].to_numpy(dtype=float)
    radial = np.hypot(de, dn)
    drms = float(np.sqrt(np.mean(de**2 + dn**2)))

    return DgnssStats(
        observations_count=int(len(merged_df)),
        frequency_hz=freq.frequency_hz,
        time_system_label=time_system_label,
        start_time=pd.Timestamp(merged_df["Datetime"].min()),
        end_time=pd.Timestamp(merged_df["Datetime"].max()),
        obs_mean_e=float(merged_df["UTM_EASTING_Observed"].mean()),
        obs_mean_n=float(merged_df["UTM_NORTHING_Observed"].mean()),
        obs_sd2_e=float(merged_df["UTM_EASTING_Observed"].std(ddof=0) * 2.0),
        obs_sd2_n=float(merged_df["UTM_NORTHING_Observed"].std(ddof=0) * 2.0),
        ref_mean_e=float(merged_df["UTM_EASTING_Reference"].mean()),
        ref_mean_n=float(merged_df["UTM_NORTHING_Reference"].mean()),
        ref_sd2_e=float(merged_df["UTM_EASTING_Reference"].std(ddof=0) * 2.0),
        ref_sd2_n=float(merged_df["UTM_NORTHING_Reference"].std(ddof=0) * 2.0),
        delta_mean_e=float(np.mean(de)),
        delta_mean_n=float(np.mean(dn)),
        delta_sd2_e=float(np.std(de, ddof=0) * 2.0),
        delta_sd2_n=float(np.std(dn, ddof=0) * 2.0),
        drms_2d=drms,
        drms2_2d=2.0 * drms,
        p95_radial=float(np.percentile(radial, 95)),
        outliers_removed=outliers_removed,
    )


def _draw_marginal_histograms(
    x: np.ndarray,
    y: np.ndarray,
    ax_histx: Axes,
    ax_histy: Axes,
) -> None:
    """Plot marginal histograms with NaN filtering and capped bin counts."""
    ax_histx.tick_params(axis="x", labelbottom=False, labelsize=6)
    ax_histx.tick_params(axis="y", labelsize=6)
    ax_histy.tick_params(axis="y", labelleft=False, labelsize=6)
    ax_histy.tick_params(axis="x", labelsize=6)

    finite = np.isfinite(x) & np.isfinite(y)
    xf = x[finite]
    yf = y[finite]
    if xf.size == 0:
        return

    binwidth = 0.01
    xymax = float(max(np.max(np.abs(xf)), np.max(np.abs(yf))))
    lim = (int(xymax / binwidth) + 1) * binwidth
    if lim / binwidth > 200:
        bins = [float(v) for v in np.linspace(-lim, lim, 101)]
    else:
        bins = [float(v) for v in np.arange(-lim, lim + binwidth, binwidth)]

    ax_histx.hist(xf, bins=bins, color=COLOR_SV, alpha=0.75)
    ax_histy.hist(yf, bins=bins, orientation="horizontal", color=COLOR_SV, alpha=0.75)
    ax_histx.set_facecolor(FACECOLOR_DEFAULT)
    ax_histy.set_facecolor(FACECOLOR_DEFAULT)


def _report_title(config: DgnssVerificationConfig) -> str:
    return f"Dynamic {config.title}" if config.dynamic else config.title


def _plot_positions_panel(
    ax_pos: Axes,
    merged_df: pd.DataFrame,
    stats: DgnssStats,
    config: DgnssVerificationConfig,
) -> None:
    ax_pos.scatter(
        merged_df["UTM_EASTING_Observed"],
        merged_df["UTM_NORTHING_Observed"],
        color=COLOR_SV,
        alpha=0.8,
        s=3,
        label=config.observed_name,
    )
    ax_pos.scatter(
        merged_df["UTM_EASTING_Reference"],
        merged_df["UTM_NORTHING_Reference"],
        color="darkcyan",
        alpha=0.8,
        s=3,
        label=config.reference_name,
    )
    ax_pos.set_xlabel("Easting (m)", fontsize=7)
    ax_pos.set_ylabel("Northing (m)", fontsize=7)
    ax_pos.legend(fontsize=7, loc="upper left")
    ax_pos.xaxis.set_major_formatter(FormatStrFormatter("%.2f"))
    ax_pos.yaxis.set_major_formatter(FormatStrFormatter("%.2f"))
    ax_pos.axis("equal")
    ax_pos.set_title(
        f"Easting and Northing {config.observed_name} vs. {config.reference_name}",
        fontsize=8,
        pad=10,
    )
    ax_pos.margins(config.plot_margin)

    pos_cols = (
        "Description",
        "Mean Easting\n(m)",
        "Mean Northing\n(m)",
        "SD (±2σ 95%)\nEasting (m)",
        "SD (±2σ 95%)\nNorthing (m)",
    )
    if config.dynamic:
        pos_rows = [
            [config.observed_name, "N/A", "N/A", "N/A", "N/A"],
            [config.reference_name, "N/A", "N/A", "N/A", "N/A"],
        ]
    else:
        pos_rows = [
            [
                config.observed_name,
                f"{stats.obs_mean_e:.2f}",
                f"{stats.obs_mean_n:.2f}",
                f"{stats.obs_sd2_e:.2f}",
                f"{stats.obs_sd2_n:.2f}",
            ],
            [
                config.reference_name,
                f"{stats.ref_mean_e:.2f}",
                f"{stats.ref_mean_n:.2f}",
                f"{stats.ref_sd2_e:.2f}",
                f"{stats.ref_sd2_n:.2f}",
            ],
        ]
    add_styled_mpl_table(
        ax_pos,
        cell_text=pos_rows,
        col_labels=pos_cols,
        col_widths=[0.35, 0.15, 0.15, 0.15, 0.15],
        bbox=(0.0, -0.41, 1.0, 0.27),
        header_color=_TABLE_HEADER_COLOR,
        row_loc="right",
        font_size=7,
    )


def _plot_deltas_panel(
    fig: Figure,
    ax_delta: Axes,
    merged_df: pd.DataFrame,
    stats: DgnssStats,
    config: DgnssVerificationConfig,
) -> None:
    if config.include_histogram:
        ax_delta.set_position((0.15, 0.15, _HIST_AXES_WIDTH, 0.20))

    de_arr = merged_df["Delta Easting"].to_numpy(dtype=float)
    dn_arr = merged_df["Delta Northing"].to_numpy(dtype=float)
    ax_delta.scatter(
        de_arr,
        dn_arr,
        color=COLOR_SV,
        linewidth=2.0,
        linestyle="solid",
        alpha=0.8,
        s=3,
        label="dE, dN",
    )
    ax_delta.set_xlabel("delta Easting (m)", fontsize=7)
    ax_delta.set_ylabel("delta Northing (m)", fontsize=7)
    ax_delta.legend(["dE, dN"], fontsize=7, loc="upper left")
    ax_delta.xaxis.set_major_formatter(FormatStrFormatter("%.2f"))
    ax_delta.yaxis.set_major_formatter(FormatStrFormatter("%.2f"))
    ax_delta.axis("equal")
    ax_delta.margins(config.plot_margin)

    if config.include_histogram:
        fig.canvas.draw()
        dx_lim = ax_delta.get_xlim()
        dy_lim = ax_delta.get_ylim()
        ax_histx = ax_delta.inset_axes((0.0, 1.05, 1.0, 0.25))
        ax_histy = ax_delta.inset_axes((1.03, 0.0, 0.18, 1.0))
        _draw_marginal_histograms(de_arr, dn_arr, ax_histx, ax_histy)
        ax_histx.set_xlim(dx_lim)
        ax_histy.set_ylim(dy_lim)
        ax_histx.set_title(
            f"Delta Easting and Delta Northing {config.observed_name} vs. {config.reference_name}",
            fontsize=8,
            pad=6,
        )
    else:
        ax_delta.set_title(
            f"Delta Easting and Delta Northing {config.observed_name} vs. {config.reference_name}",
            fontsize=8,
            pad=10,
        )

    delta_cols = (
        "Description",
        "Mean dE\n(m)",
        "Mean dN\n(m)",
        "SD (±2σ 95%)\ndE (m)",
        "SD (±2σ 95%)\ndN (m)",
    )
    delta_row = [
        f"{config.observed_name} vs \n{config.reference_name}",
        f"{stats.delta_mean_e:.2f}",
        f"{stats.delta_mean_n:.2f}",
        f"{stats.delta_sd2_e:.2f}",
        f"{stats.delta_sd2_n:.2f}",
    ]
    delta_table_bbox = (
        (0.0, -0.43, _HIST_TABLE_SCALE, 0.24)
        if config.include_histogram
        else (0.0, -0.34, 1.0, 0.19)
    )
    add_styled_mpl_table(
        ax_delta,
        cell_text=[delta_row],
        col_labels=delta_cols,
        col_widths=[0.35, 0.15, 0.15, 0.15, 0.15],
        bbox=delta_table_bbox,
        header_color=_TABLE_HEADER_COLOR,
        row_loc="right",
        font_size=7,
    )


def make_dgnss_figure(
    merged_df: pd.DataFrame,
    stats: DgnssStats,
    config: DgnssVerificationConfig,
    *,
    log: LogCallback | None = None,
) -> Figure:
    """Create a full A4 Matplotlib Figure with positions, deltas, optional histograms, and tables."""
    report_title = _report_title(config)

    left_lines = [f"Vessel: {config.vessel}"]
    if config.location.strip():
        left_lines.append(f"Location: {config.location.strip()}")
    left_lines.append(f"\nObserved GNSS: {config.observed_name}")
    left_lines.append(f"Reference GNSS: {config.reference_name}")
    title_left = "\n".join(left_lines)

    title_right = (
        f"Start Logging: {stats.start_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n"
        f"End Logging: {stats.end_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n\n"
        f"Total Observations: {stats.observations_count} at {stats.frequency_hz:.1f} Hz"
    )

    super_title = build_report_suptitle(
        report_title,
        project_name=config.project_name,
        client_name=config.client_name,
    )

    fig, (ax_pos, ax_delta) = plt.subplots(
        2, 1, figsize=A4_INCHES, constrained_layout=False
    )
    fig.subplots_adjust(
        left=0.15,
        right=0.90,
        top=0.80,
        bottom=0.15,
        hspace=0.60,
    )
    fig.suptitle(super_title, fontsize=10, weight="bold", y=0.97)

    for ax in (ax_pos, ax_delta):
        ax.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax.set_facecolor(FACECOLOR_DEFAULT)
        ax.tick_params(labelcolor="black", labelsize=7)
        ax.ticklabel_format(useOffset=False, style="plain")

    ax_pos.set_title(title_left, loc="left", fontsize=8, y=1.12, pad=0)
    ax_pos.set_title(title_right, loc="right", fontsize=8, y=1.12, pad=0)

    _plot_positions_panel(ax_pos, merged_df, stats, config)
    _plot_deltas_panel(fig, ax_delta, merged_df, stats, config)

    footer_xy = (_HIST_TABLE_SCALE, -0.60) if config.include_histogram else (1.0, -0.50)
    ax_delta.annotate(
        f"Observed GNSS file: {config.observed_path.name}\n"
        f"Reference GNSS file: {config.reference_path.name}",
        xy=footer_xy,
        xycoords="axes fraction",
        ha="right",
        va="center",
        fontsize=7,
    )

    add_optional_logos(
        ax_pos,
        company_logo=config.company_logo,
        client_logo=config.client_logo,
        company_loc=_DGNSS_COMPANY_LOGO_LOC,
        client_loc=_DGNSS_CLIENT_LOGO_LOC,
        log=log,
    )
    return fig


def _add_dgnss_summary_table(
    fig: go.Figure,
    stats: DgnssStats,
    config: DgnssVerificationConfig,
) -> None:
    summary_headers = [
        "Metric",
        "Mean dE (m)",
        "Mean dN (m)",
        "SD ±2σ dE (m)",
        "SD ±2σ dN (m)",
        "DRMS (m)",
        "2DRMS (m)",
        "95% Radial (m)",
    ]
    summary_cells = [
        [
            f"{escape_plotly_html(config.observed_name)} vs "
            f"{escape_plotly_html(config.reference_name)}"
        ],
        [f"{stats.delta_mean_e:+.4f}"],
        [f"{stats.delta_mean_n:+.4f}"],
        [f"±{stats.delta_sd2_e:.4f}"],
        [f"±{stats.delta_sd2_n:.4f}"],
        [f"{stats.drms_2d:.4f}"],
        [f"{stats.drms2_2d:.4f}"],
        [f"{stats.p95_radial:.4f}"],
    ]
    fig.add_trace(
        build_styled_plotly_table(summary_headers, summary_cells),
        row=1,
        col=1,
    )


def _add_dgnss_traces(
    fig: go.Figure,
    merged_df: pd.DataFrame,
    config: DgnssVerificationConfig,
) -> None:
    # Row 2 Col 1: Positions Scattergl
    fig.add_trace(
        go.Scattergl(
            x=merged_df["UTM_EASTING_Observed"],
            y=merged_df["UTM_NORTHING_Observed"],
            mode="markers",
            name=config.observed_name,
            marker={"color": COLOR_SV, "size": 4, "opacity": 0.75},
            hovertemplate="Obs E: %{x:.3f} m<br>Obs N: %{y:.3f} m<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["UTM_EASTING_Reference"],
            y=merged_df["UTM_NORTHING_Reference"],
            mode="markers",
            name=config.reference_name,
            marker={"color": "darkcyan", "size": 4, "opacity": 0.75},
            hovertemplate="Ref E: %{x:.3f} m<br>Ref N: %{y:.3f} m<extra></extra>",
        ),
        row=2,
        col=1,
    )

    # Row 2 Col 2: Delta E vs Delta N Scattergl
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Delta Easting"],
            y=merged_df["Delta Northing"],
            mode="markers",
            name="Delta (dE, dN)",
            marker={"color": COLOR_SV, "size": 4, "opacity": 0.75},
            hovertemplate="dE: %{x:+.4f} m<br>dN: %{y:+.4f} m<extra></extra>",
        ),
        row=2,
        col=2,
    )
    fig.add_hline(y=0.0, line_dash="dot", line_color="grey", row=2, col=2)
    fig.add_vline(x=0.0, line_dash="dot", line_color="grey", row=2, col=2)

    # Row 3: Delta Time-Series Scattergl
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["Delta Easting"],
            mode="lines",
            name="Delta Easting (m)",
            line={"color": COLOR_SV, "width": 1.4},
            hovertemplate="%{x}<br>dE: %{y:+.4f} m<extra></extra>",
        ),
        row=3,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["Delta Northing"],
            mode="lines",
            name="Delta Northing (m)",
            line={"color": COLOR_TEMP, "width": 1.4},
            hovertemplate="%{x}<br>dN: %{y:+.4f} m<extra></extra>",
        ),
        row=3,
        col=1,
    )


def make_dgnss_plotly_figure(
    merged_df: pd.DataFrame,
    stats: DgnssStats,
    config: DgnssVerificationConfig,
) -> go.Figure:
    """Build a WebGL-accelerated interactive Plotly HTML report for DGNSS verification."""
    report_title = _report_title(config)
    subtitle = (
        f"{config.observed_name} vs. {config.reference_name} | "
        f"Vessel: {config.vessel} | "
        f"{stats.observations_count} epochs @ {stats.frequency_hz:.1f} Hz ({stats.time_system_label}) | "
        f"Mean dE/dN: {stats.delta_mean_e:+.3f} / {stats.delta_mean_n:+.3f} m | "
        f"2DRMS: {stats.drms2_2d:.3f} m"
    )

    fig = make_subplots(
        rows=3,
        cols=2,
        specs=[
            [{"type": "table", "colspan": 2}, None],
            [{"type": "xy"}, {"type": "xy"}],
            [{"type": "xy", "colspan": 2}, None],
        ],
        row_heights=[0.16, 0.44, 0.40],
        vertical_spacing=0.09,
        horizontal_spacing=0.08,
        subplot_titles=(
            "Verification Summary",
            (
                f"Positions: {escape_plotly_html(config.observed_name)} "
                f"vs. {escape_plotly_html(config.reference_name)}"
            ),
            "Delta Easting vs. Delta Northing (Ref − Obs)",
            f"Delta Easting & Northing Time-Series ({stats.time_system_label})",
        ),
    )

    _add_dgnss_summary_table(fig, stats, config)
    _add_dgnss_traces(fig, merged_df, config)

    fig.update_xaxes(title_text="Easting (m)", row=2, col=1)
    fig.update_yaxes(
        title_text="Northing (m)", scaleanchor="x", scaleratio=1, row=2, col=1
    )
    fig.update_xaxes(title_text="Delta Easting (m)", row=2, col=2)
    fig.update_yaxes(
        title_text="Delta Northing (m)", scaleanchor="x2", scaleratio=1, row=2, col=2
    )
    fig.update_xaxes(title_text=f"Time ({stats.time_system_label})", row=3, col=1)
    fig.update_yaxes(title_text="Delta (m)", row=3, col=1)

    fig.update_layout(
        title={
            "text": (
                f"<b>{escape_plotly_html(report_title)}</b>"
                f"<br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            "x": 0.5,
            "y": 0.98,
            "yref": "container",
        },
        template="plotly_white",
        height=1150,
        margin={"t": 110, "b": 60, "l": 70, "r": 40},
        legend={"orientation": "h", "y": -0.04, "x": 0.0},
    )
    return fig


def _load_and_prepare_dgnss_data(
    config: DgnssVerificationConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[pd.DataFrame, str, int]:
    df_obs = read_gnss_position_file(
        config.observed_path,
        role="Observed",
        kmall_sensor=config.kmall_position_sensor,
        kmall_resample_1hz=config.kmall_resample_1hz,
        log=log,
    )
    if progress:
        progress(20)

    check_cancelled(cancel_event)
    df_ref = read_gnss_position_file(
        config.reference_path,
        role="Reference",
        kmall_sensor=config.kmall_position_sensor,
        kmall_resample_1hz=config.kmall_resample_1hz,
        log=log,
    )
    if progress:
        progress(40)

    check_cancelled(cancel_event)
    df_obs_aligned, df_ref_aligned, ts_label = align_time_systems(
        df_obs,
        config.observed_time_system,
        df_ref,
        config.reference_time_system,
        leap_seconds=config.leap_seconds,
        log=log,
    )
    merged = merge_aligned_timestamps(
        df_ref_aligned,
        df_obs_aligned,
        left_label=config.reference_path.name,
        right_label=config.observed_path.name,
        empty_message=(
            "Observed and Reference GNSS files have no overlapping timestamps. "
            "Check the configured time systems (UTC vs GPS) and leap seconds."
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
            "No overlapping GNSS epochs remain within the selected time window."
        )

    merged["Delta Easting"] = (
        merged["UTM_EASTING_Reference"] - merged["UTM_EASTING_Observed"]
    )
    merged["Delta Northing"] = (
        merged["UTM_NORTHING_Reference"] - merged["UTM_NORTHING_Observed"]
    )

    outliers_removed = 0
    if config.remove_outliers:
        filter_cols = (
            ["Delta Easting", "Delta Northing"]
            if config.dynamic
            else [
                "UTM_EASTING_Reference",
                "UTM_NORTHING_Reference",
                "UTM_EASTING_Observed",
                "UTM_NORTHING_Observed",
                "Delta Easting",
                "Delta Northing",
            ]
        )
        merged, outliers_removed = remove_outliers_sigma(
            merged, columns=filter_cols, sigma=2.0, log=log
        )
        if merged.empty:
            raise ValueError("All observations were removed by outlier filtering.")

    if progress:
        progress(60)
    return merged, ts_label, outliers_removed


def run_dgnss_verification(
    config: DgnssVerificationConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> DgnssVerificationResult:
    """Execute unified DGNSS position verification and write PDF, PNG, CSV, and Plotly HTML."""
    check_cancelled(cancel_event)

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    merged, ts_label, outliers_removed = _load_and_prepare_dgnss_data(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )

    check_cancelled(cancel_event)
    stats = compute_dgnss_stats(
        merged,
        time_system_label=ts_label,
        outliers_removed=outliers_removed,
        log=log,
    )
    emit_log(
        log,
        "info",
        f"Matched {stats.observations_count} epochs ({stats.frequency_hz:.2f} Hz, {ts_label}) | "
        f"Mean dE: {stats.delta_mean_e:+.3f} m (±{stats.delta_sd2_e:.3f} m 2σ) | "
        f"Mean dN: {stats.delta_mean_n:+.3f} m (±{stats.delta_sd2_n:.3f} m 2σ) | "
        f"2DRMS: {stats.drms2_2d:.3f} m",
    )

    now = datetime.now()
    timestamp = make_timestamp_prefix(now)
    report_title = _report_title(config)
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title=report_title,
        created=now,
    )

    suffix = "_Hist" if config.include_histogram else ""
    pdf_path = out_dir / f"{timestamp}_DGNSS_Verification{suffix}_Report.pdf"

    fig = make_dgnss_figure(merged, stats, config, log=log)
    png_path = save_matplotlib_figure_outputs(
        fig,
        pdf_path,
        pdf_metadata=pdf_metadata,
        save_png=config.save_png,
    )
    if png_path is not None:
        emit_log(log, "info", f"Saved PNG: {png_path.name}")
    emit_log(log, "success", f"Saved DGNSS PDF: {pdf_path}")

    if progress:
        progress(80)

    check_cancelled(cancel_event)
    csv_path: Path | None = None
    if config.save_csv:
        csv_path = pdf_path.with_suffix(".csv")
        merged.to_csv(csv_path, index=False, float_format="%.8f")
        emit_log(log, "success", f"Saved DGNSS CSV: {csv_path}")

    check_cancelled(cancel_event)
    html_path: Path | None = None
    if config.save_html:
        html_path = pdf_path.with_suffix(".html")
        include_js: bool | str = True if config.offline_html else "cdn"
        html_fig = make_dgnss_plotly_figure(merged, stats, config)
        html_fig.write_html(str(html_path), include_plotlyjs=include_js)
        emit_log(log, "success", f"Saved interactive HTML: {html_path}")

    if progress:
        progress(100)

    return DgnssVerificationResult(
        output_folder=out_dir,
        merged_df=merged,
        stats=stats,
        pdf_file=pdf_path,
        png_file=png_path,
        csv_file=csv_path,
        html_file=html_path,
    )
