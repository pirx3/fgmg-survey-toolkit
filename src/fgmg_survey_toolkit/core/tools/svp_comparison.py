"""SVP comparison engine: dual-cast interpolation, residual stats, A4 PDF/PNG, CSV, and Plotly HTML."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from plotly.subplots import make_subplots

from fgmg_survey_toolkit.core.models import (
    VESSEL_LIST,
    LogCallback,
    ProgressCallback,
    SvpProfile,
    SvpStats,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.svp import decimal_degrees_to_ddm, read_svp_file
from fgmg_survey_toolkit.core.reporting import (
    A4_WIDTH_CM,
    COLOR_SAL,
    COLOR_SV,
    COLOR_TEMP,
    DPI_DEFAULT,
    FACECOLOR_DEFAULT,
    GRID_COLOR,
    add_optional_logos,
    build_pdf_metadata,
    build_report_suptitle,
    create_a4_figure,
    escape_plotly_hover,
    escape_plotly_html,
    make_timestamp_prefix,
    save_matplotlib_figure_outputs,
)

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


@dataclass(slots=True)
class SvpComparisonConfig:
    """Input configuration for comparing two SVP casts."""

    primary_path: Path
    secondary_path: Path
    output_folder: Path
    vessel: str = VESSEL_LIST[0]
    project_name: str = ""
    client_name: str = ""
    title: str = "Sound Velocity Profile Comparison"
    company_logo: Path | None = None
    client_logo: Path | None = None
    plot_residuals: bool = True
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    offline_html: bool = True
    remove_zero_depth: bool = True
    max_depth: float | None = None
    depth_step: float = 0.01


@dataclass(slots=True)
class SvpComparisonStats:
    """Summary statistics of SV residuals (Primary - Secondary) on the overlapping depth grid."""

    count_points: int
    overlap_min_depth: float
    overlap_max_depth: float
    mean_diff: float
    std_diff: float
    rms_diff: float
    min_diff: float
    max_diff: float
    p95_abs_diff: float


@dataclass(slots=True)
class SvpComparisonResult:
    """Outputs produced by an SVP comparison run."""

    output_folder: Path
    primary_profile: SvpProfile
    secondary_profile: SvpProfile
    comparison_df: pd.DataFrame
    stats: SvpComparisonStats
    pdf_file: Path
    png_file: Path | None = None
    csv_file: Path | None = None
    html_file: Path | None = None


def _prepare_sorted_depth_sv(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    if "Depth" not in df.columns or "SV" not in df.columns:
        raise ValueError("SVP DataFrame must contain 'Depth' and 'SV' columns.")
    depths = pd.to_numeric(df["Depth"], errors="coerce").to_numpy(dtype=float)
    svs = pd.to_numeric(df["SV"], errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(depths) & np.isfinite(svs)
    clean = pd.DataFrame({"Depth": depths[finite], "SV": svs[finite]})
    clean = clean.drop_duplicates(subset=["Depth"], keep="first").sort_values(
        "Depth", kind="mergesort"
    )
    return (
        clean["Depth"].to_numpy(dtype=float),
        clean["SV"].to_numpy(dtype=float),
    )


def compare_sv_profiles(
    df_primary: pd.DataFrame,
    df_secondary: pd.DataFrame,
    *,
    depth_step: float = 0.01,
) -> tuple[pd.DataFrame, SvpComparisonStats]:
    """Interpolate two casts onto a common depth grid and compute Primary - Secondary residuals."""
    if not np.isfinite(depth_step) or depth_step <= 0:
        raise ValueError("depth_step must be a finite positive number.")

    depth_p, sv_p = _prepare_sorted_depth_sv(df_primary)
    depth_s, sv_s = _prepare_sorted_depth_sv(df_secondary)

    if depth_p.size == 0 or depth_s.size == 0:
        raise ValueError(
            "Cannot compare SVP profiles: one or both profiles contain no finite Depth/SV samples."
        )

    min_depth = max(float(depth_p[0]), float(depth_s[0]))
    max_depth = min(float(depth_p[-1]), float(depth_s[-1]))
    if min_depth >= max_depth:
        raise ValueError(
            "No overlapping depth range between SVP profiles "
            f"([{depth_p[0]:.2f}, {depth_p[-1]:.2f}] m vs "
            f"[{depth_s[0]:.2f}, {depth_s[-1]:.2f}] m)."
        )

    common_depths = np.arange(min_depth, max_depth, depth_step, dtype=float)
    common_depths = common_depths[common_depths <= max_depth]
    if common_depths.size == 0 or common_depths[-1] < max_depth:
        common_depths = np.append(common_depths, max_depth)

    sv_p_interp = np.interp(common_depths, depth_p, sv_p)
    sv_s_interp = np.interp(common_depths, depth_s, sv_s)
    residual = sv_p_interp - sv_s_interp

    comparison_df = pd.DataFrame(
        {
            "Depth": common_depths,
            "SV_Primary": sv_p_interp,
            "SV_Secondary": sv_s_interp,
            "Residual_SV": residual,
        }
    )

    stats = SvpComparisonStats(
        count_points=int(residual.size),
        overlap_min_depth=min_depth,
        overlap_max_depth=max_depth,
        mean_diff=float(np.mean(residual)),
        std_diff=float(np.std(residual, ddof=1)) if residual.size > 1 else 0.0,
        rms_diff=float(np.sqrt(np.mean(residual**2))),
        min_diff=float(np.min(residual)),
        max_diff=float(np.max(residual)),
        p95_abs_diff=float(np.percentile(np.abs(residual), 95)),
    )
    return comparison_df, stats


def _cast_header_block(stats: SvpStats, *, include_vessel: bool) -> str:
    parts: list[str] = []
    if include_vessel and stats.vessel_name:
        parts.append(f"Vessel: {stats.vessel_name}\n")
    prof_label = (
        f"Profile No.: {stats.svp_number}"
        if stats.svp_number is not None
        else "Profile No.: Unknown"
    )
    parts.append(prof_label)
    if stats.probe_type:
        parts.append(f"Probe Type: {stats.probe_type}")
    if stats.date:
        parts.append(f"\nDate: {stats.date}")
    if stats.time:
        parts.append(f"Time: {stats.time} UTC")
    if stats.max_depth is not None:
        parts.append(f"\nMax Depth: {stats.max_depth:.1f} m")
    if stats.mean_sv is not None:
        parts.append(f"Mean SV: {stats.mean_sv:.1f} m/s")
    parts.append(f"\nLat: {decimal_degrees_to_ddm(stats.lat, is_lat=True)}")
    parts.append(f"Lon: {decimal_degrees_to_ddm(stats.lon, is_lat=False)}")
    return "\n".join(parts)


def _cast_legend_label(stats: SvpStats, role: str) -> str:
    if stats.svp_number is not None and stats.probe_type:
        return f"{role} (#{stats.svp_number} {stats.probe_type})"
    if stats.svp_number is not None:
        return f"{role} (Profile {stats.svp_number})"
    if stats.probe_type:
        return f"{role} ({stats.probe_type})"
    return f"{role} ({Path(stats.filename).stem})"


def _build_comparison_headers(
    p_stats: SvpStats,
    s_stats: SvpStats,
    comp_stats: SvpComparisonStats,
    title: str,
) -> tuple[str, str, str, str]:
    title_left = _cast_header_block(p_stats, include_vessel=True)
    title_right = _cast_header_block(s_stats, include_vessel=False)
    title_center = (
        f"Average residual: {comp_stats.mean_diff:+.2f} m/s\n"
        f"Residual std dev: ± {comp_stats.std_diff:.2f} m/s\n"
        f"RMS: {comp_stats.rms_diff:.2f} m/s  |  95%: {comp_stats.p95_abs_diff:.2f} m/s"
    )
    super_title = build_report_suptitle(
        title,
        project_name=p_stats.project_name or "",
        client_name=p_stats.client_name or "",
    )
    return super_title, title_left, title_right, title_center


def _add_residual_axis(
    ax_sv: Axes,
    pos: tuple[float, float, float, float],
    comparison_df: pd.DataFrame,
    comp_stats: SvpComparisonStats,
) -> Any:
    ax_res = ax_sv.twiny()
    ax_res.set_position(pos)
    (line_res,) = ax_res.plot(
        comparison_df["Residual_SV"].to_numpy(),
        comparison_df["Depth"].to_numpy(),
        color=COLOR_SAL,
        linewidth=1.8,
        linestyle="solid",
        alpha=0.85,
    )
    ax_res.axvline(0.0, color=COLOR_SAL, linestyle="dotted", linewidth=0.8, alpha=0.6)
    ax_res.set_xlabel(
        "Residual: Primary − Secondary (m/s)", fontsize=7, color=COLOR_SAL
    )
    ax_res.tick_params(axis="x", labelcolor=COLOR_SAL, labelsize=7)
    ax_res.set_xlim(comp_stats.min_diff - 0.5, comp_stats.max_diff + 0.5)
    ax_res.ticklabel_format(style="plain", axis="x")
    return line_res


def make_svp_comparison_figure(
    primary: SvpProfile,
    secondary: SvpProfile,
    comparison_df: pd.DataFrame,
    comp_stats: SvpComparisonStats,
    *,
    title: str = "Sound Velocity Profile Comparison",
    plot_residuals: bool = True,
    company_logo: Path | None = None,
    client_logo: Path | None = None,
    log: LogCallback | None = None,
) -> Figure:
    """Create a full A4 Matplotlib Figure comparing two SVP profiles and their residuals."""
    p_stats = primary.stats
    s_stats = secondary.stats

    super_title, title_left, title_right, title_center = _build_comparison_headers(
        p_stats, s_stats, comp_stats, title
    )

    fig, ax_sv = create_a4_figure()

    margin_cm = 2.0
    left = margin_cm / A4_WIDTH_CM
    right = 1.0 - margin_cm / A4_WIDTH_CM
    top = 0.67
    bottom = 0.15
    pos = (left, bottom, right - left, top - bottom)
    ax_sv.set_position(pos)

    ax_sv.set_title(title_left, loc="left", fontsize=8, pad=36)
    ax_sv.set_title(title_right, loc="right", fontsize=8, pad=36)
    ax_sv.set_title(title_center, loc="center", y=1.18, fontsize=8, pad=20)
    fig.suptitle(super_title, fontsize=10, weight="bold", y=0.96)

    legend_handles: list[Any] = []
    legend_labels: list[str] = []

    (line_prim,) = ax_sv.plot(
        primary.data["SV"].to_numpy(),
        primary.data["Depth"].to_numpy(),
        color=COLOR_SV,
        linewidth=2.0,
        linestyle="solid",
        alpha=0.85,
    )
    legend_handles.append(line_prim)
    legend_labels.append(_cast_legend_label(p_stats, "Primary"))

    (line_sec,) = ax_sv.plot(
        secondary.data["SV"].to_numpy(),
        secondary.data["Depth"].to_numpy(),
        color=COLOR_TEMP,
        linewidth=1.8,
        linestyle="solid",
        alpha=0.85,
    )
    legend_handles.append(line_sec)
    legend_labels.append(_cast_legend_label(s_stats, "Secondary"))

    ax_sv.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
    ax_sv.set_facecolor(FACECOLOR_DEFAULT)
    ax_sv.set_xlabel("Sound Velocity (m/s)", fontsize=7)
    ax_sv.set_ylabel("Depth (m)", fontsize=7)
    ax_sv.tick_params(labelcolor="black", labelsize=7)
    ax_sv.ticklabel_format(style="plain", axis="both")

    sv_vals = np.concatenate(
        [
            primary.data["SV"].to_numpy(dtype=float),
            secondary.data["SV"].to_numpy(dtype=float),
        ]
    )
    ax_sv.set_xlim(float(np.nanmin(sv_vals)) - 0.5, float(np.nanmax(sv_vals)) + 0.5)

    if plot_residuals:
        line_res = _add_residual_axis(ax_sv, pos, comparison_df, comp_stats)
        legend_handles.append(line_res)
        legend_labels.append("Residual (m/s)")

    depth_vals = np.concatenate(
        [
            primary.data["Depth"].to_numpy(dtype=float),
            secondary.data["Depth"].to_numpy(dtype=float),
        ]
    )
    max_depth = float(np.nanmax(depth_vals)) if depth_vals.size > 0 else 10.0
    ax_sv.set_ylim(max_depth + max_depth * 0.1, 0.0)

    ax_sv.annotate(
        f"Input Files:\nPrimary: {p_stats.filename}\nSecondary: {s_stats.filename}",
        xy=(1.0, -0.095),
        xycoords="axes fraction",
        ha="right",
        va="center",
        fontsize=6,
    )

    fig.legend(
        legend_handles,
        legend_labels,
        loc="lower left",
        bbox_to_anchor=(0.10, 0.06),
        frameon=False,
        fontsize=7,
    )

    add_optional_logos(
        ax_sv,
        company_logo=company_logo,
        client_logo=client_logo,
        log=log,
    )
    return fig


def make_svp_comparison_plotly_figure(
    primary: SvpProfile,
    secondary: SvpProfile,
    comparison_df: pd.DataFrame,
    comp_stats: SvpComparisonStats,
    *,
    title: str = "Sound Velocity Profile Comparison",
    plot_residuals: bool = True,
) -> go.Figure:
    """Build an interactive side-by-side Plotly HTML comparison figure with linked depth zoom."""
    p_label = _cast_legend_label(primary.stats, "Primary")
    s_label = _cast_legend_label(secondary.stats, "Secondary")
    subtitle = (
        f"Mean ΔSV: {comp_stats.mean_diff:+.3f} m/s | "
        f"SD: ±{comp_stats.std_diff:.3f} m/s | "
        f"RMS: {comp_stats.rms_diff:.3f} m/s | "
        f"95%: {comp_stats.p95_abs_diff:.3f} m/s | "
        f"Overlap: {comp_stats.overlap_min_depth:.1f}–{comp_stats.overlap_max_depth:.1f} m"
    )

    if plot_residuals:
        fig = make_subplots(
            rows=1,
            cols=2,
            shared_yaxes=True,
            horizontal_spacing=0.06,
            column_widths=[0.64, 0.36],
            subplot_titles=(
                "Sound Velocity Profiles",
                "Residual (Primary − Secondary)",
            ),
        )
    else:
        fig = make_subplots(
            rows=1,
            cols=1,
            subplot_titles=("Sound Velocity Profiles",),
        )

    fig.add_trace(
        go.Scatter(
            x=primary.data["SV"],
            y=primary.data["Depth"],
            mode="lines",
            name=p_label,
            line={"color": COLOR_SV, "width": 2.2},
            hovertemplate=(
                f"<b>{escape_plotly_hover(p_label)}</b><br>"
                "Depth: %{y:.2f} m<br>SV: %{x:.2f} m/s<extra></extra>"
            ),
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=secondary.data["SV"],
            y=secondary.data["Depth"],
            mode="lines",
            name=s_label,
            line={"color": COLOR_TEMP, "width": 2.0},
            hovertemplate=(
                f"<b>{escape_plotly_hover(s_label)}</b><br>"
                "Depth: %{y:.2f} m<br>SV: %{x:.2f} m/s<extra></extra>"
            ),
        ),
        row=1,
        col=1,
    )

    if plot_residuals:
        fig.add_trace(
            go.Scatter(
                x=comparison_df["Residual_SV"],
                y=comparison_df["Depth"],
                mode="lines",
                name="Residual (m/s)",
                line={"color": COLOR_SAL, "width": 2.0},
                hovertemplate=(
                    "<b>Residual</b><br>Depth: %{y:.2f} m<br>ΔSV: %{x:+.3f} m/s<extra></extra>"
                ),
            ),
            row=1,
            col=2,
        )
        fig.add_vline(
            x=0.0,
            line_dash="dash",
            line_color="grey",
            line_width=1.0,
            row=1,
            col=2,
        )
        fig.update_xaxes(title_text="Residual (m/s)", row=1, col=2)

    fig.update_xaxes(title_text="Sound Velocity (m/s)", row=1, col=1)
    fig.update_yaxes(title_text="Depth (m)", autorange="reversed", row=1, col=1)
    fig.update_layout(
        title={
            "text": (
                f"{escape_plotly_html(title)}"
                f"<br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            "x": 0.5,
            "y": 0.97,
            "yref": "container",
        },
        template="plotly_white",
        hovermode="closest",
        height=820,
        margin={"t": 120, "b": 75, "l": 75, "r": 45},
        legend={"orientation": "h", "y": -0.1, "x": 0.0},
    )
    return fig


def _read_cast(
    path: Path,
    config: SvpComparisonConfig,
    *,
    role_label: str,
    log: LogCallback | None = None,
) -> SvpProfile:
    emit_log(log, "info", f"Reading {role_label} cast: {path.name}")
    return read_svp_file(
        path,
        remove_zero_depth=config.remove_zero_depth,
        max_depth=config.max_depth,
        vessel_name=config.vessel,
        project_name=config.project_name,
        client_name=config.client_name,
        log=log,
    )


def run_svp_comparison(
    config: SvpComparisonConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SvpComparisonResult:
    """Run full SVP comparison between two casts and export PDF, PNG, CSV, and HTML."""
    check_cancelled(cancel_event)

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    primary = _read_cast(config.primary_path, config, role_label="primary", log=log)
    if progress:
        progress(25)

    check_cancelled(cancel_event)
    secondary = _read_cast(
        config.secondary_path, config, role_label="secondary", log=log
    )
    if progress:
        progress(50)

    check_cancelled(cancel_event)
    comparison_df, comp_stats = compare_sv_profiles(
        primary.data,
        secondary.data,
        depth_step=config.depth_step,
    )
    emit_log(
        log,
        "info",
        f"Overlap {comp_stats.overlap_min_depth:.2f}–{comp_stats.overlap_max_depth:.2f} m "
        f"({comp_stats.count_points} pts) | "
        f"Mean ΔSV: {comp_stats.mean_diff:+.3f} m/s | "
        f"SD: ±{comp_stats.std_diff:.3f} m/s | "
        f"RMS: {comp_stats.rms_diff:.3f} m/s | "
        f"Range: [{comp_stats.min_diff:+.3f}, {comp_stats.max_diff:+.3f}] m/s",
    )
    if progress:
        progress(70)

    now = datetime.now()
    timestamp = make_timestamp_prefix(now)
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title=config.title,
        created=now,
    )

    check_cancelled(cancel_event)
    pdf_path = out_dir / f"{timestamp}_SVP_Comparison_Report.pdf"
    png_path: Path | None = None
    fig = make_svp_comparison_figure(
        primary,
        secondary,
        comparison_df,
        comp_stats,
        title=config.title,
        plot_residuals=config.plot_residuals,
        company_logo=config.company_logo,
        client_logo=config.client_logo,
        log=log,
    )
    try:
        if config.save_png:
            png_path = (
                out_dir
                / f"{config.primary_path.stem}_vs_{config.secondary_path.stem}.png"
            )
            fig.savefig(png_path, format="png", dpi=DPI_DEFAULT, bbox_inches="tight")
            emit_log(log, "info", f"Saved PNG: {png_path.name}")

        save_matplotlib_figure_outputs(
            fig,
            pdf_path,
            pdf_metadata=pdf_metadata,
            save_png=False,
        )
    finally:
        plt.close(fig)
    emit_log(log, "success", f"Saved comparison PDF: {pdf_path}")

    if progress:
        progress(85)

    check_cancelled(cancel_event)
    csv_path: Path | None = None
    if config.save_csv:
        csv_path = out_dir / f"{timestamp}_SVP_Comparison.csv"
        comparison_df.to_csv(csv_path, index=False)
        emit_log(log, "success", f"Saved comparison CSV: {csv_path}")

    check_cancelled(cancel_event)
    html_path: Path | None = None
    if config.save_html:
        html_path = out_dir / f"{timestamp}_SVP_Comparison_Report.html"
        include_js: bool | str = True if config.offline_html else "cdn"
        html_fig = make_svp_comparison_plotly_figure(
            primary,
            secondary,
            comparison_df,
            comp_stats,
            title=config.title,
            plot_residuals=config.plot_residuals,
        )
        html_fig.write_html(str(html_path), include_plotlyjs=include_js)
        emit_log(log, "success", f"Saved interactive HTML: {html_path}")

    if progress:
        progress(100)

    return SvpComparisonResult(
        output_folder=out_dir,
        primary_profile=primary,
        secondary_profile=secondary,
        comparison_df=comparison_df,
        stats=comp_stats,
        pdf_file=pdf_path,
        png_file=png_path,
        csv_file=csv_path,
        html_file=html_path,
    )
