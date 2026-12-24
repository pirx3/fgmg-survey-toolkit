"""Heading Verification engine: dual-antenna GNSS PPP baseline heading vs observed gyro/heading."""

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
from fgmg_survey_toolkit.core.readers.gnss import (
    read_gnss_position_file,
    read_heading_file,
)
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

_HDG_COMPANY_LOGO_LOC: tuple[float, float] = (0.05, 1.66)
_HDG_CLIENT_LOGO_LOC: tuple[float, float] = (0.91, 1.66)


@dataclass(slots=True)
class HeadingVerificationConfig:
    """Input configuration for dual-antenna GNSS PPP Heading Verification."""

    position_antenna_path: Path
    vector_antenna_path: Path
    observed_heading_path: Path
    output_folder: Path
    gnss_system_name: str = "Trimble-Along GNSS"
    hdg_system_name: str = "Observed Gyro"
    heading_adjustment_deg: float = 0.0
    reference_time_system: str = "GPS"
    observed_hdg_time_system: str = "UTC"
    vessel: str = VESSEL_LIST[0]
    location: str = ""
    project_name: str = ""
    client_name: str = ""
    title: str = "Heading Verification Report"
    company_logo: Path | None = None
    client_logo: Path | None = None
    dynamic: bool = False
    leap_seconds: int = 18
    start_time: str | datetime | None = None
    end_time: str | datetime | None = None
    remove_outliers: bool = False
    yaxis_autoscale_abs: bool = True
    yaxis_min_abs: float | None = None
    yaxis_max_abs: float | None = None
    yaxis_autoscale_delta: bool = False
    yaxis_min_delta: float = -0.5
    yaxis_max_delta: float = 0.5
    kmall_heading_sensor: str = "Primary (Active)"
    kmall_resample_1hz: bool = True
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    offline_html: bool = True


@dataclass(slots=True)
class HeadingStats:
    """Circular and C−O summary statistics for Heading Verification."""

    observations_count: int
    frequency_hz: float
    time_system_label: str
    start_time: pd.Timestamp
    end_time: pd.Timestamp
    mean_convergence_deg: float
    heading_adjustment_deg: float
    true_mean_deg: float
    true_sd2_deg: float
    obs_mean_deg: float
    obs_sd2_deg: float
    co_mean_deg: float
    co_sd2_deg: float
    co_min_deg: float
    co_max_deg: float
    outliers_removed: int = 0


@dataclass(slots=True)
class HeadingVerificationResult:
    """Outputs produced by a Heading Verification run."""

    output_folder: Path
    merged_df: pd.DataFrame
    stats: HeadingStats
    pdf_file: Path
    png_file: Path | None = None
    csv_file: Path | None = None
    html_file: Path | None = None


def calculate_grid_bearing(
    easting_from: np.ndarray,
    northing_from: np.ndarray,
    easting_to: np.ndarray,
    northing_to: np.ndarray,
) -> np.ndarray:
    """Compute clockwise-from-North grid bearing in [0, 360) degrees."""
    de = np.asarray(easting_to, dtype=float) - np.asarray(easting_from, dtype=float)
    dn = np.asarray(northing_to, dtype=float) - np.asarray(northing_from, dtype=float)
    return np.degrees(np.arctan2(de, dn)) % 360.0


def circular_diff_deg(calculated: np.ndarray, observed: np.ndarray) -> np.ndarray:
    """Return signed circular difference (calculated - observed) wrapped to (-180, 180]."""
    diff = (
        (
            np.asarray(calculated, dtype=float)
            - np.asarray(observed, dtype=float)
            + 180.0
        )
        % 360.0
    ) - 180.0
    return np.where(diff == -180.0, 180.0, diff)


def circular_mean_and_2sigma(angles_deg: np.ndarray) -> tuple[float, float]:
    """Compute circular mean in [0, 360) and 2σ (ddof=0) spread around the circular mean."""
    arr = np.asarray(angles_deg, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return float("nan"), float("nan")
    radians = np.deg2rad(arr)
    mean_rad = np.arctan2(np.mean(np.sin(radians)), np.mean(np.cos(radians)))
    circ_mean = float(np.rad2deg(mean_rad) % 360.0)
    if circ_mean >= 360.0 - 1e-12:
        circ_mean = 0.0
    residuals = ((arr - circ_mean + 180.0) % 360.0) - 180.0
    two_sigma = float(np.std(residuals, ddof=0) * 2.0)
    return circ_mean, two_sigma


def compute_heading_stats(
    merged_df: pd.DataFrame,
    *,
    time_system_label: str,
    heading_adjustment_deg: float,
    outliers_removed: int = 0,
    log: LogCallback | None = None,
) -> HeadingStats:
    """Compute circular and C−O verification statistics."""
    freq = calculate_sampling_frequency(
        merged_df["Datetime"], log=log, source_label="merged dataset"
    )
    true_mean, true_sd2 = circular_mean_and_2sigma(merged_df["AZIMUTH"].to_numpy())
    obs_mean, obs_sd2 = circular_mean_and_2sigma(
        merged_df["HEADING_Observed"].to_numpy()
    )
    co_vals = merged_df["C-O"].to_numpy(dtype=float)

    return HeadingStats(
        observations_count=int(len(merged_df)),
        frequency_hz=freq.frequency_hz,
        time_system_label=time_system_label,
        start_time=pd.Timestamp(merged_df["Datetime"].min()),
        end_time=pd.Timestamp(merged_df["Datetime"].max()),
        mean_convergence_deg=float(
            merged_df["MERIDIAN_CONVERGENCE_Position_Antenna"].mean()
        ),
        heading_adjustment_deg=heading_adjustment_deg,
        true_mean_deg=true_mean,
        true_sd2_deg=true_sd2,
        obs_mean_deg=obs_mean,
        obs_sd2_deg=obs_sd2,
        co_mean_deg=float(np.mean(co_vals)),
        co_sd2_deg=float(np.std(co_vals, ddof=0) * 2.0),
        co_min_deg=float(np.min(co_vals)),
        co_max_deg=float(np.max(co_vals)),
        outliers_removed=outliers_removed,
    )


def _report_title(config: HeadingVerificationConfig) -> str:
    return f"Dynamic {config.title}" if config.dynamic else config.title


def _plot_absolute_heading_panel(
    ax_abs: Axes,
    times: np.ndarray,
    merged_df: pd.DataFrame,
    stats: HeadingStats,
    config: HeadingVerificationConfig,
) -> None:
    ax_abs.set_title(
        f"True Heading ({config.gnss_system_name}) and Observed Heading ({config.hdg_system_name})",
        fontsize=7,
        pad=10,
    )
    ax_abs.plot(
        times,
        merged_df["AZIMUTH"].to_numpy(),
        color=COLOR_SV,
        linewidth=1.5,
        alpha=0.85,
        label="True Heading",
    )
    ax_abs.plot(
        times,
        merged_df["HEADING_Observed"].to_numpy(),
        color=COLOR_TEMP,
        linewidth=1.3,
        alpha=0.85,
        label="Observed Heading",
    )
    ax_abs.set_ylabel("Heading (°)", fontsize=7)
    ax_abs.legend(fontsize=7, loc="upper left")
    if (
        not config.yaxis_autoscale_abs
        and config.yaxis_min_abs is not None
        and config.yaxis_max_abs is not None
        and config.yaxis_min_abs < config.yaxis_max_abs
    ):
        ax_abs.set_ylim(config.yaxis_min_abs, config.yaxis_max_abs)

    tbl_cols = ("Description", "Mean (°)", "SD (±2σ 95%) (°)")
    if config.dynamic:
        abs_rows = [
            [f"Calculated True Heading ({config.gnss_system_name})", "N/A", "N/A"],
            [f"Observed Heading ({config.hdg_system_name})", "N/A", "N/A"],
        ]
    else:
        abs_rows = [
            [
                f"Calculated True Heading ({config.gnss_system_name})",
                f"{stats.true_mean_deg:.2f}",
                f"{stats.true_sd2_deg:.2f}",
            ],
            [
                f"Observed Heading ({config.hdg_system_name})",
                f"{stats.obs_mean_deg:.2f}",
                f"{stats.obs_sd2_deg:.2f}",
            ],
        ]
    add_styled_mpl_table(
        ax_abs,
        cell_text=abs_rows,
        col_labels=tbl_cols,
        col_widths=[0.50, 0.25, 0.25],
        bbox=(0.0, -0.41, 1.0, 0.27),
        row_loc="left",
        font_size=7,
    )


def _plot_co_difference_panel(
    ax_delta: Axes,
    times: np.ndarray,
    merged_df: pd.DataFrame,
    stats: HeadingStats,
    config: HeadingVerificationConfig,
) -> None:
    ax_delta.plot(
        times,
        merged_df["C-O"].to_numpy(),
        color=COLOR_TEMP,
        linewidth=1.4,
        alpha=0.85,
        label="C-O",
    )
    ax_delta.axhline(0.0, color=GRID_COLOR, linestyle="dotted", linewidth=0.8)
    ax_delta.set_ylabel("Difference (°)", fontsize=7)
    ax_delta.legend(fontsize=7, loc="upper left")
    ax_delta.set_title(
        f"Difference (C−O): Calculated True Heading ({config.gnss_system_name}) − "
        f"Observed Heading ({config.hdg_system_name})",
        fontsize=7,
        pad=10,
    )
    if (
        not config.yaxis_autoscale_delta
        and config.yaxis_min_delta < config.yaxis_max_delta
    ):
        ax_delta.set_ylim(config.yaxis_min_delta, config.yaxis_max_delta)

    tbl_cols = ("Description", "Mean (°)", "SD (±2σ 95%) (°)")
    delta_row = [
        [
            "C−O (Calculated − Observed)",
            f"{stats.co_mean_deg:+.2f}",
            f"{stats.co_sd2_deg:.2f}",
        ]
    ]
    add_styled_mpl_table(
        ax_delta,
        cell_text=delta_row,
        col_labels=tbl_cols,
        col_widths=[0.50, 0.25, 0.25],
        bbox=(0.0, -0.34, 1.0, 0.19),
        row_loc="left",
        font_size=7,
    )


def make_heading_figure(
    merged_df: pd.DataFrame,
    stats: HeadingStats,
    config: HeadingVerificationConfig,
    *,
    log: LogCallback | None = None,
) -> Figure:
    """Create a full A4 Matplotlib Figure for Heading Verification (True vs Observed & C−O)."""
    report_title = _report_title(config)

    left_lines = [f"Vessel: {config.vessel}"]
    if config.location.strip():
        left_lines.append(f"Location: {config.location.strip()}")
    left_lines.append(f"\nTrue Heading System: {config.gnss_system_name}")
    left_lines.append(f"Observed Heading System: {config.hdg_system_name}")
    left_lines.append(
        f"\nGNSS Antenna Heading Adjustment: {stats.heading_adjustment_deg:+.3f}°"
    )
    title_left = "\n".join(left_lines)

    title_right = (
        f"Start Logging: {stats.start_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n"
        f"End Logging: {stats.end_time.strftime('%Y-%m-%d %H:%M:%S')} {stats.time_system_label}\n\n"
        f"Total Observations: {stats.observations_count} at {stats.frequency_hz:.1f} Hz\n\n"
        f"Meridian Convergence: {stats.mean_convergence_deg:.3f}°"
    )

    super_title = build_report_suptitle(
        report_title,
        project_name=config.project_name,
        client_name=config.client_name,
    )

    fig, (ax_abs, ax_delta) = plt.subplots(
        2, 1, figsize=A4_INCHES, constrained_layout=False
    )
    fig.subplots_adjust(left=0.10, right=0.90, top=0.76, bottom=0.15, hspace=0.62)
    fig.suptitle(super_title, fontsize=10, weight="bold", y=0.97)

    for ax in (ax_abs, ax_delta):
        ax.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax.set_facecolor(FACECOLOR_DEFAULT)
        ax.tick_params(labelcolor="black", labelsize=7)
        ax.set_xlabel(f"Time ({stats.time_system_label})", fontsize=7)
        ax.xaxis.set_major_formatter(DateFormatter("%H:%M"))

    ax_abs.set_title(title_left, loc="left", fontsize=8, y=1.14, pad=0)
    ax_abs.set_title(title_right, loc="right", fontsize=8, y=1.14, pad=0)

    times = merged_df["Datetime"].to_numpy()
    _plot_absolute_heading_panel(ax_abs, times, merged_df, stats, config)
    _plot_co_difference_panel(ax_delta, times, merged_df, stats, config)

    ax_delta.annotate(
        f"Position antenna file: {config.position_antenna_path.name}\n"
        f"Vector antenna file: {config.vector_antenna_path.name}\n"
        f"Observed heading file: {config.observed_heading_path.name}",
        xy=(1.0, -0.50),
        xycoords="axes fraction",
        ha="right",
        va="center",
        fontsize=6,
    )

    add_optional_logos(
        ax_abs,
        company_logo=config.company_logo,
        client_logo=config.client_logo,
        company_loc=_HDG_COMPANY_LOGO_LOC,
        client_loc=_HDG_CLIENT_LOGO_LOC,
        log=log,
    )
    return fig


def _add_heading_summary_table(
    fig: go.Figure,
    merged_df: pd.DataFrame,
    stats: HeadingStats,
    config: HeadingVerificationConfig,
) -> None:
    headers = [
        "Description",
        "Mean (°)",
        "SD ±2σ 95% (°)",
        "Min (°)",
        "Max (°)",
    ]
    cells = [
        [
            f"True Heading ({escape_plotly_html(config.gnss_system_name)})",
            f"Observed Heading ({escape_plotly_html(config.hdg_system_name)})",
            "C−O (Calculated − Observed)",
        ],
        [
            "N/A" if config.dynamic else f"{stats.true_mean_deg:.3f}",
            "N/A" if config.dynamic else f"{stats.obs_mean_deg:.3f}",
            f"{stats.co_mean_deg:+.3f}",
        ],
        [
            "N/A" if config.dynamic else f"±{stats.true_sd2_deg:.3f}",
            "N/A" if config.dynamic else f"±{stats.obs_sd2_deg:.3f}",
            f"±{stats.co_sd2_deg:.3f}",
        ],
        [
            f"{float(merged_df['AZIMUTH'].min()):.3f}",
            f"{float(merged_df['HEADING_Observed'].min()):.3f}",
            f"{stats.co_min_deg:+.3f}",
        ],
        [
            f"{float(merged_df['AZIMUTH'].max()):.3f}",
            f"{float(merged_df['HEADING_Observed'].max()):.3f}",
            f"{stats.co_max_deg:+.3f}",
        ],
    ]
    fig.add_trace(
        build_styled_plotly_table(headers, cells),
        row=1,
        col=1,
    )


def make_heading_plotly_figure(
    merged_df: pd.DataFrame,
    stats: HeadingStats,
    config: HeadingVerificationConfig,
) -> go.Figure:
    """Build a WebGL-accelerated interactive Plotly HTML report for Heading Verification."""
    report_title = _report_title(config)
    subtitle = (
        f"True: {config.gnss_system_name} vs. Observed: {config.hdg_system_name} | "
        f"Vessel: {config.vessel} | "
        f"Adj: {stats.heading_adjustment_deg:+.3f}° | "
        f"Conv: {stats.mean_convergence_deg:.3f}° | "
        f"C−O Mean: {stats.co_mean_deg:+.3f}° (±{stats.co_sd2_deg:.3f}° 2σ)"
    )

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
            "Verification Summary",
            f"True Heading ({escape_plotly_html(config.gnss_system_name)}) vs. "
            f"Observed Heading ({escape_plotly_html(config.hdg_system_name)})",
            "C−O Difference (Calculated True − Observed)",
        ),
    )

    _add_heading_summary_table(fig, merged_df, stats, config)

    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["AZIMUTH"],
            mode="lines",
            name="True Heading (GNSS PPP)",
            line={"color": COLOR_SV, "width": 1.6},
            hovertemplate="%{x}<br>True HDG: %{y:.3f}°<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["HEADING_Observed"],
            mode="lines",
            name="Observed Heading",
            line={"color": COLOR_TEMP, "width": 1.4},
            hovertemplate="%{x}<br>Obs HDG: %{y:.3f}°<extra></extra>",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scattergl(
            x=merged_df["Datetime"],
            y=merged_df["C-O"],
            mode="lines",
            name="C−O (°)",
            line={"color": COLOR_TEMP, "width": 1.5},
            hovertemplate="%{x}<br>C−O: %{y:+.3f}°<extra></extra>",
        ),
        row=3,
        col=1,
    )
    fig.add_hline(y=0.0, line_dash="dot", line_color="grey", row=3, col=1)

    fig.update_yaxes(title_text="Heading (°)", row=2, col=1)
    fig.update_yaxes(title_text="C−O (°)", row=3, col=1)
    fig.update_xaxes(title_text=f"Time ({stats.time_system_label})", row=3, col=1)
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
        height=1050,
        margin={"t": 110, "b": 60, "l": 70, "r": 40},
        legend={"orientation": "h", "y": -0.05, "x": 0.0},
    )
    return fig


def _load_gnss_baseline(
    config: HeadingVerificationConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    df_pos = read_gnss_position_file(
        config.position_antenna_path,
        role="Position_Antenna",
        include_geo=True,
        log=log,
    )
    if progress:
        progress(20)

    check_cancelled(cancel_event)
    df_vec = read_gnss_position_file(
        config.vector_antenna_path,
        role="Vector_Antenna",
        include_geo=True,
        log=log,
    )
    if progress:
        progress(35)

    check_cancelled(cancel_event)
    df_hdg = read_heading_file(
        config.observed_heading_path,
        role="Observed",
        kmall_sensor=config.kmall_heading_sensor,
        kmall_resample_1hz=config.kmall_resample_1hz,
        log=log,
    )
    if progress:
        progress(50)

    gnss_merged = merge_aligned_timestamps(
        df_pos,
        df_vec,
        left_label=config.position_antenna_path.name,
        right_label=config.vector_antenna_path.name,
        empty_message=(
            "Position Antenna and Vector Antenna input files have no overlapping timestamps."
        ),
        log=log,
    )

    if (
        "UTMZONE_Position_Antenna" in gnss_merged.columns
        and "UTMZONE_Vector_Antenna" in gnss_merged.columns
    ):
        pos_zones = set(gnss_merged["UTMZONE_Position_Antenna"].dropna().astype(int))
        vec_zones = set(gnss_merged["UTMZONE_Vector_Antenna"].dropna().astype(int))
        if pos_zones and vec_zones and pos_zones != vec_zones:
            raise ValueError(
                f"Position Antenna UTM zone(s) {sorted(pos_zones)} do not match "
                f"Vector Antenna UTM zone(s) {sorted(vec_zones)}."
            )

    if "MERIDIAN_CONVERGENCE_Position_Antenna" not in gnss_merged.columns:
        raise ValueError(
            "Position Antenna file must include geographic coordinates (Lat/Lon) "
            "to compute meridian convergence (use NRCAN .pos, Inertial Explorer, or POS MV)."
        )
    return gnss_merged, df_hdg


def _compute_heading_comparison_df(
    gnss_merged: pd.DataFrame,
    df_hdg: pd.DataFrame,
    config: HeadingVerificationConfig,
    *,
    log: LogCallback | None = None,
) -> tuple[pd.DataFrame, str, int]:
    df_hdg_aligned, gnss_aligned, ts_label = align_time_systems(
        df_hdg,
        config.observed_hdg_time_system,
        gnss_merged,
        config.reference_time_system,
        leap_seconds=config.leap_seconds,
        log=log,
    )

    gnss_aligned = filter_time_window(
        gnss_aligned,
        start_time=config.start_time,
        end_time=config.end_time,
    )
    if gnss_aligned.empty:
        raise ValueError(
            "No GNSS observations remain within the specified time window."
        )

    merged = merge_aligned_timestamps(
        gnss_aligned,
        df_hdg_aligned,
        left_label="GNSS baseline",
        right_label=config.observed_heading_path.name,
        empty_message=(
            "GNSS baseline and Observed Heading files have no overlapping timestamps. "
            "Check the configured time systems (UTC vs GPS) and leap seconds."
        ),
        log=log,
    )

    outliers_removed = 0
    if config.remove_outliers:
        if config.dynamic:
            emit_log(
                log,
                "warning",
                "Skipping absolute UTM position outlier removal in Dynamic Verification mode.",
            )
        else:
            merged, outliers_removed = remove_outliers_sigma(
                merged,
                columns=[
                    "UTM_EASTING_Position_Antenna",
                    "UTM_NORTHING_Position_Antenna",
                    "UTM_EASTING_Vector_Antenna",
                    "UTM_NORTHING_Vector_Antenna",
                ],
                sigma=2.0,
                log=log,
            )
            if merged.empty:
                raise ValueError(
                    "All GNSS observations were removed by outlier filtering."
                )

    grid_bearing = calculate_grid_bearing(
        merged["UTM_EASTING_Position_Antenna"].to_numpy(),
        merged["UTM_NORTHING_Position_Antenna"].to_numpy(),
        merged["UTM_EASTING_Vector_Antenna"].to_numpy(),
        merged["UTM_NORTHING_Vector_Antenna"].to_numpy(),
    )
    convergence = merged["MERIDIAN_CONVERGENCE_Position_Antenna"].to_numpy(dtype=float)
    azimuth = (
        grid_bearing + convergence + float(config.heading_adjustment_deg)
    ) % 360.0
    co_diff = circular_diff_deg(
        azimuth, merged["HEADING_Observed"].to_numpy(dtype=float)
    )

    merged["GRID_BEARING"] = grid_bearing
    merged["HEADING_ADJUSTMENT"] = float(config.heading_adjustment_deg)
    merged["AZIMUTH"] = azimuth
    merged["C-O"] = co_diff
    return merged, ts_label, outliers_removed


def run_heading_verification(
    config: HeadingVerificationConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> HeadingVerificationResult:
    """Execute dual-antenna GNSS Heading Verification and export PDF, PNG, CSV, and HTML."""
    check_cancelled(cancel_event)

    if config.heading_adjustment_deg == 0.0:
        emit_log(
            log,
            "warning",
            "Antenna Heading adjustment is 0.000° — verify baseline setup!",
        )

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    gnss_merged, df_hdg = _load_gnss_baseline(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    merged, ts_label, outliers_removed = _compute_heading_comparison_df(
        gnss_merged,
        df_hdg,
        config,
        log=log,
    )

    if progress:
        progress(65)

    check_cancelled(cancel_event)
    stats = compute_heading_stats(
        merged,
        time_system_label=ts_label,
        heading_adjustment_deg=float(config.heading_adjustment_deg),
        outliers_removed=outliers_removed,
        log=log,
    )
    emit_log(
        log,
        "info",
        f"Matched {stats.observations_count} epochs ({stats.frequency_hz:.2f} Hz, {ts_label}) | "
        f"C−O Mean: {stats.co_mean_deg:+.3f}° (±{stats.co_sd2_deg:.3f}° 2σ) | "
        f"Range: [{stats.co_min_deg:+.3f}°, {stats.co_max_deg:+.3f}°]",
    )

    now = datetime.now()
    timestamp = make_timestamp_prefix(now)
    report_title = _report_title(config)
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title=report_title,
        created=now,
    )

    pdf_path = out_dir / f"{timestamp}_Heading_Verification_Report.pdf"

    fig = make_heading_figure(merged, stats, config, log=log)
    png_path = save_matplotlib_figure_outputs(
        fig,
        pdf_path,
        pdf_metadata=pdf_metadata,
        save_png=config.save_png,
    )
    if png_path is not None:
        emit_log(log, "info", f"Saved PNG: {png_path.name}")
    emit_log(log, "success", f"Saved Heading PDF: {pdf_path}")

    if progress:
        progress(80)

    check_cancelled(cancel_event)
    csv_path: Path | None = None
    if config.save_csv:
        csv_path = pdf_path.with_suffix(".csv")
        merged.to_csv(csv_path, index=False, float_format="%.8f")
        emit_log(log, "success", f"Saved Heading CSV: {csv_path}")

    check_cancelled(cancel_event)
    html_path: Path | None = None
    if config.save_html:
        html_path = pdf_path.with_suffix(".html")
        include_js: bool | str = True if config.offline_html else "cdn"
        html_fig = make_heading_plotly_figure(merged, stats, config)
        html_fig.write_html(str(html_path), include_plotlyjs=include_js)
        emit_log(log, "success", f"Saved interactive HTML: {html_path}")

    if progress:
        progress(100)

    return HeadingVerificationResult(
        output_folder=out_dir,
        merged_df=merged,
        stats=stats,
        pdf_file=pdf_path,
        png_file=png_path,
        csv_file=csv_path,
        html_file=html_path,
    )
