"""SVP report engine: A4 PDF/PNG (Matplotlib), CSV stats, and interactive HTML (Plotly)."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

from fgmg_survey_toolkit.core.mapping import write_svp_map_html
from fgmg_survey_toolkit.core.models import (
    LogCallback,
    OperationCancelledError,
    ProgressCallback,
    SvpProfile,
    SvpReportConfig,
    SvpReportResult,
    SvpStats,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.svp import (
    decimal_degrees_to_ddm,
    discover_svp_files,
    read_svp_file,
)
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
    create_a4_figure,
    escape_plotly_hover,
    escape_plotly_html,
    make_timestamp_prefix,
)

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


def _has_nonzero_series(df: pd.DataFrame, column: str) -> bool:
    if column not in df.columns or df.empty:
        return False
    series = df[column].dropna()
    return not series.empty and bool((series != 0).any())


def _build_header_blocks(stats: SvpStats, title: str) -> tuple[str, str, str]:
    """Build super-title, left metadata block, and right statistics block (legacy layout)."""
    left_parts: list[str] = []
    if stats.vessel_name:
        left_parts.append(f"\nVessel: {stats.vessel_name}")
    if stats.svp_number is not None:
        left_parts.append(f"\n\nProfile No.: {stats.svp_number}")
    if stats.probe_type:
        left_parts.append(f"\nProbe Type: {stats.probe_type}")
    if stats.date:
        left_parts.append(f"\n\nDate: {stats.date}")
    if stats.time:
        left_parts.append(f"\nTime: {stats.time} UTC")
    left_parts.append(f"\n\nLat: {decimal_degrees_to_ddm(stats.lat, is_lat=True)}")
    left_parts.append(f"\nLon: {decimal_degrees_to_ddm(stats.lon, is_lat=False)}")
    left_parts.append(f"\n\nNumber of Samples: {stats.count_samples}")
    if stats.max_depth is not None:
        left_parts.append(f"\nMax Depth: {stats.max_depth:.1f} m \n")

    right_parts: list[str] = []
    if stats.mean_sv is not None:
        right_parts.append(f"Mean SV: {stats.mean_sv:.1f} m/s")
    if stats.surface_sv is not None:
        right_parts.append(f"\nSV at min Depth: {stats.surface_sv:.1f} m/s")
    if stats.bottom_sv is not None:
        right_parts.append(f"\nSV at max Depth: {stats.bottom_sv:.1f} m/s")

    if (
        stats.min_temp is not None
        and stats.max_temp is not None
        and stats.mean_temp is not None
        and any(v != 0 for v in (stats.min_temp, stats.max_temp, stats.mean_temp))
    ):
        right_parts.append(
            f"\n\nMin Temp: {stats.min_temp:.1f} °C\n"
            f"Max Temp: {stats.max_temp:.1f} °C\n"
            f"Mean Temp: {stats.mean_temp:.1f} °C"
        )

    if (
        stats.min_sal is not None
        and stats.max_sal is not None
        and stats.mean_sal is not None
        and any(v != 0 for v in (stats.min_sal, stats.max_sal, stats.mean_sal))
    ):
        right_parts.append(
            f"\n\nMin Salinity: {stats.min_sal:.1f} psu\n"
            f"Max Salinity: {stats.max_sal:.1f} psu\n"
            f"Mean Salinity: {stats.mean_sal:.1f} psu"
        )

    sup_parts = [title]
    if stats.project_name:
        sup_parts.append(stats.project_name)
    if stats.client_name:
        sup_parts.append(stats.client_name)

    return "\n\n".join(sup_parts), "".join(left_parts), "".join(right_parts)


def make_svp_figure(
    profile: SvpProfile,
    *,
    title: str = "Sound Velocity Profile Report",
    company_logo: Path | None = None,
    client_logo: Path | None = None,
    log: LogCallback | None = None,
) -> Figure:
    """Create a full A4 Matplotlib Figure for a single SVP cast (caller must close it)."""
    df = profile.data
    stats = profile.stats

    super_title, title_left, title_right = _build_header_blocks(stats, title)
    fig, ax_sv = create_a4_figure()

    margin_cm = 2.0
    left = margin_cm / A4_WIDTH_CM
    right = 1.0 - margin_cm / A4_WIDTH_CM
    top = 0.67
    bottom = 0.15
    pos = (left, bottom, right - left, top - bottom)
    ax_sv.set_position(pos)

    ax_sv.set_title(title_left, loc="left", fontsize=8)
    ax_sv.set_title(title_right, loc="right", fontsize=8)
    fig.suptitle(super_title, fontsize=10, weight="bold", y=0.96)

    depth = df["Depth"].to_numpy()
    legend_handles: list[Any] = []
    legend_labels: list[str] = []

    has_sv = _has_nonzero_series(df, "SV")
    if has_sv:
        sv_vals = df["SV"].to_numpy()
        (line_sv,) = ax_sv.plot(
            sv_vals,
            depth,
            color=COLOR_SV,
            linewidth=2.0,
            linestyle="solid",
            alpha=0.8,
        )
        ax_sv.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax_sv.set_xlabel("Sound Velocity (m/s)", fontsize=7)
        min_sv = float(np.nanmin(sv_vals))
        max_sv = float(np.nanmax(sv_vals))
        ax_sv.set_xlim(min_sv - 1.0, max_sv + 1.0)
        legend_handles.append(line_sv)
        legend_labels.append("Sound Velocity (m/s)")

    ax_sv.set_facecolor(FACECOLOR_DEFAULT)
    ax_sv.set_ylabel("Depth (m)", fontsize=7)
    ax_sv.tick_params(labelcolor="black", labelsize=7)
    ax_sv.ticklabel_format(style="plain", axis="both")

    has_temp = _has_nonzero_series(df, "Temp")
    if has_temp:
        temp_vals = df["Temp"].to_numpy()
        ax_temp = ax_sv.twiny()
        ax_temp.set_position(pos)
        (line_temp,) = ax_temp.plot(
            temp_vals,
            depth,
            color=COLOR_TEMP,
            linewidth=2.0,
            linestyle="solid",
            alpha=0.8,
        )
        if not has_sv:
            ax_temp.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax_temp.set_xlabel("Temperature (°C)", fontsize=7)
        ax_temp.tick_params(axis="x", labelcolor="black", labelsize=7)
        ax_temp.set_xlim(
            float(np.nanmin(temp_vals)) - 2.0, float(np.nanmax(temp_vals)) + 2.0
        )
        ax_temp.ticklabel_format(style="plain", axis="x")
        legend_handles.append(line_temp)
        legend_labels.append("Temperature (°C)")

    has_sal = _has_nonzero_series(df, "Salinity")
    if has_sal:
        sal_vals = df["Salinity"].to_numpy()
        ax_sal = ax_sv.twiny()
        ax_sal.set_position(pos)
        (line_sal,) = ax_sal.plot(
            sal_vals,
            depth,
            color=COLOR_SAL,
            linewidth=2.0,
            linestyle="solid",
            alpha=0.8,
        )
        if not has_sv and not has_temp:
            ax_sal.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
        ax_sal.spines["top"].set_position(("outward", 30 if has_temp else 0))
        ax_sal.set_xlabel("Salinity (psu)", fontsize=7)
        ax_sal.tick_params(axis="x", labelcolor=COLOR_SAL, labelsize=7)
        ax_sal.set_xlim(
            float(np.nanmin(sal_vals)) - 2.0, float(np.nanmax(sal_vals)) + 3.0
        )
        ax_sal.ticklabel_format(style="plain", axis="x")
        legend_handles.append(line_sal)
        legend_labels.append("Salinity (psu)")

    max_depth = float(np.nanmax(depth)) if len(depth) > 0 else 10.0
    ax_sv.set_ylim(max_depth + max_depth * 0.1, 0.0)

    ax_sv.annotate(
        f"Input File: {stats.filename}",
        xy=(1.0, -0.09),
        xycoords="axes fraction",
        ha="right",
        va="center",
        fontsize=6,
    )

    if legend_handles:
        fig.legend(
            legend_handles,
            legend_labels,
            loc="lower left",
            bbox_to_anchor=(0.100, 0.070),
            frameon=False,
            fontsize=7,
            framealpha=0.5,
            facecolor=FACECOLOR_DEFAULT,
        )

    add_optional_logos(
        ax_sv,
        company_logo=company_logo,
        client_logo=client_logo,
        log=log,
    )
    return fig


def make_svp_plotly_figure(
    profiles: list[SvpProfile],
    *,
    title: str = "Sound Velocity Profile Report",
) -> go.Figure:
    """Build an interactive Plotly figure with cleanly spaced multi-axis top labels."""
    if not profiles:
        raise ValueError("Cannot build interactive plot with zero profiles")

    fig = go.Figure()

    if len(profiles) == 1:
        profile = profiles[0]
        has_temp = _has_nonzero_series(profile.data, "Temp")
        has_sal = _has_nonzero_series(profile.data, "Salinity")
        _add_single_cast_traces(fig, profile, visible=True)

        y_top = (
            0.84
            if (has_temp and has_sal)
            else (0.92 if (has_temp or has_sal) else 0.98)
        )
        subtitle = _plotly_subtitle(profile.stats)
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
            hovermode="y unified",
            height=820,
            margin={"t": 150, "b": 75, "l": 80, "r": 60},
            yaxis={
                "title": "Depth (m)",
                "autorange": "reversed",
                "domain": [0.0, y_top],
            },
            xaxis={
                "title": "Sound Velocity (m/s)",
                "color": COLOR_SV,
                "anchor": "y",
                "showline": True,
                "linecolor": COLOR_SV,
            },
            xaxis2={
                "title": {"text": "Temperature (°C)", "standoff": 8},
                "overlaying": "x",
                "side": "top",
                "anchor": "y",
                "color": COLOR_TEMP,
                "showgrid": False,
                "showline": True,
                "linecolor": COLOR_TEMP,
                "visible": has_temp,
            },
            xaxis3={
                "title": {"text": "Salinity (psu)", "standoff": 8},
                "overlaying": "x",
                "side": "top",
                "anchor": "free",
                "position": 0.96 if has_temp else y_top,
                "color": COLOR_SAL,
                "showgrid": False,
                "showline": True,
                "linecolor": COLOR_SAL,
                "visible": has_sal,
            },
            legend={"orientation": "h", "y": -0.1, "x": 0.0},
        )
        return fig

    # Multi-cast interactive figure: "All Casts (SV Overlay)" + per-cast dropdown
    trace_groups: list[tuple[str, str, list[int], bool, bool]] = []

    overlay_indices: list[int] = []
    for profile in profiles:
        idx = len(fig.data)
        label = profile.source_path.stem
        safe_label = escape_plotly_hover(label)
        fig.add_trace(
            go.Scatter(
                x=profile.data["SV"],
                y=profile.data["Depth"],
                mode="lines",
                name=label,
                visible=True,
                hovertemplate=(
                    f"<b>{safe_label}</b><br>"
                    "Depth: %{y:.2f} m<br>"
                    "SV: %{x:.2f} m/s<extra></extra>"
                ),
            )
        )
        overlay_indices.append(idx)
    safe_title = escape_plotly_html(title)
    trace_groups.append(
        (
            f"All Casts — SV Overlay ({len(profiles)})",
            f"{safe_title} — All Casts Overlay ({len(profiles)} profiles)",
            overlay_indices,
            False,
            False,
        )
    )

    for profile in profiles:
        start_idx = len(fig.data)
        _add_single_cast_traces(fig, profile, visible=False)
        end_idx = len(fig.data)
        cast_indices = list(range(start_idx, end_idx))
        subtitle = _plotly_subtitle(profile.stats)
        has_temp = _has_nonzero_series(profile.data, "Temp")
        has_sal = _has_nonzero_series(profile.data, "Salinity")
        trace_groups.append(
            (
                profile.source_path.stem,
                f"{safe_title}<br><sup>{escape_plotly_html(subtitle)}</sup>",
                cast_indices,
                has_temp,
                has_sal,
            )
        )

    total_traces = len(fig.data)
    buttons: list[dict[str, Any]] = []
    for label, view_title, indices, show_temp, show_sal in trace_groups:
        mask = [i in indices for i in range(total_traces)]
        y_top = (
            0.82
            if (show_temp and show_sal)
            else (0.90 if (show_temp or show_sal) else 0.96)
        )
        buttons.append(
            {
                "label": label,
                "method": "update",
                "args": [
                    {"visible": mask},
                    {
                        "title": {
                            "text": view_title,
                            "x": 0.5,
                            "y": 0.97,
                            "yref": "container",
                        },
                        "yaxis.domain": [0.0, y_top],
                        "xaxis2.visible": show_temp,
                        "xaxis3.visible": show_sal,
                        "xaxis3.position": 0.95 if show_temp else y_top,
                    },
                ],
            }
        )

    fig.update_layout(
        title={
            "text": f"{safe_title} — All Casts Overlay ({len(profiles)} profiles)",
            "x": 0.5,
            "y": 0.97,
            "yref": "container",
        },
        template="plotly_white",
        hovermode="closest",
        height=860,
        margin={"t": 175, "b": 80, "l": 80, "r": 60},
        yaxis={"title": "Depth (m)", "autorange": "reversed", "domain": [0.0, 0.96]},
        xaxis={
            "title": "Sound Velocity (m/s)",
            "color": COLOR_SV,
            "anchor": "y",
            "showline": True,
            "linecolor": COLOR_SV,
        },
        xaxis2={
            "title": {"text": "Temperature (°C)", "standoff": 8},
            "overlaying": "x",
            "side": "top",
            "anchor": "y",
            "color": COLOR_TEMP,
            "showgrid": False,
            "showline": True,
            "linecolor": COLOR_TEMP,
            "visible": False,
        },
        xaxis3={
            "title": {"text": "Salinity (psu)", "standoff": 8},
            "overlaying": "x",
            "side": "top",
            "anchor": "free",
            "position": 0.95,
            "color": COLOR_SAL,
            "showgrid": False,
            "showline": True,
            "linecolor": COLOR_SAL,
            "visible": False,
        },
        updatemenus=[
            {
                "buttons": buttons,
                "direction": "down",
                "showactive": True,
                "x": 0.0,
                "xanchor": "left",
                "y": 1.15,
                "yanchor": "top",
            }
        ],
        legend={"orientation": "h", "y": -0.11, "x": 0.0},
    )
    return fig


def _add_single_cast_traces(
    fig: go.Figure, profile: SvpProfile, *, visible: bool
) -> None:
    df = profile.data
    if _has_nonzero_series(df, "SV"):
        fig.add_trace(
            go.Scatter(
                x=df["SV"],
                y=df["Depth"],
                mode="lines",
                name="Sound Velocity (m/s)",
                line={"color": COLOR_SV, "width": 2.2},
                xaxis="x",
                visible=visible,
                hovertemplate="Depth: %{y:.2f} m<br>SV: %{x:.2f} m/s<extra></extra>",
            )
        )
    if _has_nonzero_series(df, "Temp"):
        fig.add_trace(
            go.Scatter(
                x=df["Temp"],
                y=df["Depth"],
                mode="lines",
                name="Temperature (°C)",
                line={"color": COLOR_TEMP, "width": 2.0},
                xaxis="x2",
                visible=visible,
                hovertemplate="Depth: %{y:.2f} m<br>Temp: %{x:.2f} °C<extra></extra>",
            )
        )
    if _has_nonzero_series(df, "Salinity"):
        fig.add_trace(
            go.Scatter(
                x=df["Salinity"],
                y=df["Depth"],
                mode="lines",
                name="Salinity (psu)",
                line={"color": COLOR_SAL, "width": 2.0},
                xaxis="x3",
                visible=visible,
                hovertemplate="Depth: %{y:.2f} m<br>Salinity: %{x:.2f} psu<extra></extra>",
            )
        )


def _plotly_subtitle(stats: SvpStats) -> str:
    parts = [stats.filename]
    if stats.vessel_name:
        parts.append(f"Vessel: {stats.vessel_name}")
    if stats.date:
        parts.append(f"{stats.date} {stats.time or ''} UTC".strip())
    if stats.max_depth is not None:
        parts.append(f"Max Depth: {stats.max_depth:.1f} m")
    if stats.mean_sv is not None:
        parts.append(f"Mean SV: {stats.mean_sv:.1f} m/s")
    return " | ".join(parts)


def run_svp_report(
    config: SvpReportConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> SvpReportResult:
    """Run SVP report generation on a single file or a folder of supported SVP files."""
    files = discover_svp_files(config.input_path)
    if not files:
        raise FileNotFoundError(
            f"No supported SVP files (.unb, .asvp, .s01, .m1) found in: {config.input_path}"
        )

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    timestamp = make_timestamp_prefix(now)
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title=config.title,
        created=now,
    )

    result = SvpReportResult(output_folder=out_dir)
    combined_pdf_path = out_dir / f"{timestamp}_SVP_Report.pdf"
    combined_pdf = PdfPages(combined_pdf_path, metadata=pdf_metadata)
    individual_pdf_files: list[Path] = []
    individual_pdf_by_stem: dict[str, Path] = {}
    individual_png_by_stem: dict[str, Path] = {}
    individual_html_by_stem: dict[str, Path] = {}

    emit_log(log, "info", f"Found {len(files)} SVP file(s) in {config.input_path}")

    cancelled = False
    try:
        total = len(files)
        for idx, svp_path in enumerate(files, start=1):
            check_cancelled(cancel_event)

            if svp_path.stat().st_size == 0:
                emit_log(log, "warning", f"Skipping empty file: {svp_path.name}")
                result.skipped_files.append(svp_path)
                if progress:
                    progress(int((idx / total) * 100))
                continue

            emit_log(log, "info", f"[{idx}/{total}] Processing {svp_path.name}")
            try:
                profile = read_svp_file(
                    svp_path,
                    remove_zero_depth=config.remove_zero_depth,
                    max_depth=config.max_depth,
                    vessel_name=config.vessel,
                    project_name=config.project_name,
                    client_name=config.client_name,
                    log=log,
                )
            except Exception as exc:
                emit_log(log, "error", f"Failed to read {svp_path.name}: {exc}")
                result.skipped_files.append(svp_path)
                if progress:
                    progress(int((idx / total) * 100))
                continue

            result.profiles.append(profile)
            result.processed_count += 1

            fig = make_svp_figure(
                profile,
                title=config.title,
                company_logo=config.company_logo,
                client_logo=config.client_logo,
                log=log,
            )
            try:
                if config.save_png:
                    png_path = out_dir / f"{svp_path.stem}.png"
                    fig.savefig(
                        png_path,
                        format="png",
                        dpi=DPI_DEFAULT,
                        bbox_inches="tight",
                    )
                    result.png_files.append(png_path)
                    individual_png_by_stem[svp_path.stem] = png_path
                    emit_log(log, "info", f"Saved PNG: {png_path.name}")

                combined_pdf.savefig(fig, dpi=DPI_DEFAULT)

                if config.individual_pdfs:
                    ind_pdf_path = out_dir / f"{svp_path.stem}.pdf"
                    with PdfPages(ind_pdf_path, metadata=pdf_metadata) as single_pdf:
                        single_pdf.savefig(fig, dpi=DPI_DEFAULT)
                    individual_pdf_files.append(ind_pdf_path)
                    individual_pdf_by_stem[svp_path.stem] = ind_pdf_path
                    emit_log(log, "info", f"Saved individual PDF: {ind_pdf_path.name}")
            finally:
                plt.close(fig)

            if progress:
                progress(int((idx / total) * 90))
    except OperationCancelledError:
        cancelled = True
        raise
    finally:
        combined_pdf.close()
        if cancelled and combined_pdf_path.exists():
            combined_pdf_path.unlink(missing_ok=True)

    if result.processed_count > 0:
        result.pdf_files.append(combined_pdf_path)
        result.pdf_files.extend(individual_pdf_files)
        emit_log(log, "success", f"Saved combined PDF: {combined_pdf_path}")
    elif combined_pdf_path.exists():
        combined_pdf_path.unlink()

    if result.processed_count == 0:
        raise RuntimeError("No SVP files were successfully processed.")

    check_cancelled(cancel_event)
    if config.save_csv:
        csv_path = out_dir / f"{timestamp}_SVP_Statistics.csv"
        df_stats = pd.DataFrame([p.stats.to_csv_row() for p in result.profiles])
        df_stats.to_csv(csv_path, index=False)
        result.csv_file = csv_path
        emit_log(log, "success", f"Saved CSV statistics: {csv_path}")

    check_cancelled(cancel_event)
    if config.save_html:
        include_js: bool | str = True if config.offline_html else "cdn"
        combined_html_path = out_dir / f"{timestamp}_SVP_Report.html"
        combined_html_fig = make_svp_plotly_figure(result.profiles, title=config.title)
        combined_html_fig.write_html(
            str(combined_html_path), include_plotlyjs=include_js
        )
        result.html_files.append(combined_html_path)
        emit_log(
            log, "success", f"Saved combined interactive HTML: {combined_html_path}"
        )

        if config.individual_pdfs:
            for profile in result.profiles:
                check_cancelled(cancel_event)
                html_path = out_dir / f"{profile.source_path.stem}.html"
                html_fig = make_svp_plotly_figure([profile], title=config.title)
                html_fig.write_html(str(html_path), include_plotlyjs=include_js)
                result.html_files.append(html_path)
                individual_html_by_stem[profile.source_path.stem] = html_path
            emit_log(
                log,
                "info",
                f"Saved {len(result.profiles)} individual interactive HTML file(s)",
            )

    check_cancelled(cancel_event)
    if config.save_map:
        map_html_path = out_dir / f"{timestamp}_SVP_Map.html"
        written_map = write_svp_map_html(
            result.profiles,
            map_html_path,
            title=f"{config.title} — Cast Locations",
            vessel=config.vessel,
            project_name=config.project_name,
            client_name=config.client_name,
            individual_html_by_stem=individual_html_by_stem,
            individual_pdf_by_stem=individual_pdf_by_stem,
            individual_png_by_stem=individual_png_by_stem,
            log=log,
        )
        if written_map is not None:
            result.map_html_file = written_map
            emit_log(log, "success", f"Saved SVP location map HTML: {written_map}")

    if progress:
        progress(100)

    emit_log(
        log,
        "success",
        f"Done: {result.processed_count} processed, {len(result.skipped_files)} skipped.",
    )
    return result
