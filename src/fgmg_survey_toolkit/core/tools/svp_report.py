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
from matplotlib.axes import Axes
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
    SUPPORTED_SVP_EXTENSIONS,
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
    build_report_suptitle,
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


def _format_stat_triplet(
    label: str,
    unit: str,
    min_val: float | None,
    max_val: float | None,
    mean_val: float | None,
) -> str | None:
    if (
        min_val is not None
        and max_val is not None
        and mean_val is not None
        and any(v != 0 for v in (min_val, max_val, mean_val))
    ):
        return (
            f"\n\nMin {label}: {min_val:.1f} {unit}\n"
            f"Max {label}: {max_val:.1f} {unit}\n"
            f"Mean {label}: {mean_val:.1f} {unit}"
        )
    return None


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

    temp_block = _format_stat_triplet(
        "Temp", "°C", stats.min_temp, stats.max_temp, stats.mean_temp
    )
    if temp_block is not None:
        right_parts.append(temp_block)

    sal_block = _format_stat_triplet(
        "Salinity", "psu", stats.min_sal, stats.max_sal, stats.mean_sal
    )
    if sal_block is not None:
        right_parts.append(sal_block)

    super_title = build_report_suptitle(
        title,
        project_name=stats.project_name or "",
        client_name=stats.client_name or "",
    )
    return super_title, "".join(left_parts), "".join(right_parts)


def _add_secondary_profile_axis(
    ax_primary: Axes,
    pos: tuple[float, float, float, float],
    vals: np.ndarray,
    depth: np.ndarray,
    *,
    color: str,
    xlabel: str,
    tick_labelcolor: str,
    xlim_pad: tuple[float, float],
    show_grid: bool,
    spine_outward: float | None = None,
) -> Any:
    ax_sec = ax_primary.twiny()
    ax_sec.set_position(pos)
    (line,) = ax_sec.plot(
        vals,
        depth,
        color=color,
        linewidth=2.0,
        linestyle="solid",
        alpha=0.8,
    )
    if show_grid:
        ax_sec.grid(color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.7)
    if spine_outward is not None:
        ax_sec.spines["top"].set_position(("outward", spine_outward))
    ax_sec.set_xlabel(xlabel, fontsize=7)
    ax_sec.tick_params(axis="x", labelcolor=tick_labelcolor, labelsize=7)
    ax_sec.set_xlim(
        float(np.nanmin(vals)) - xlim_pad[0],
        float(np.nanmax(vals)) + xlim_pad[1],
    )
    ax_sec.ticklabel_format(style="plain", axis="x")
    return line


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
        line_temp = _add_secondary_profile_axis(
            ax_sv,
            pos,
            df["Temp"].to_numpy(),
            depth,
            color=COLOR_TEMP,
            xlabel="Temperature (°C)",
            tick_labelcolor="black",
            xlim_pad=(2.0, 2.0),
            show_grid=not has_sv,
        )
        legend_handles.append(line_temp)
        legend_labels.append("Temperature (°C)")

    has_sal = _has_nonzero_series(df, "Salinity")
    if has_sal:
        line_sal = _add_secondary_profile_axis(
            ax_sv,
            pos,
            df["Salinity"].to_numpy(),
            depth,
            color=COLOR_SAL,
            xlabel="Salinity (psu)",
            tick_labelcolor=COLOR_SAL,
            xlim_pad=(2.0, 3.0),
            show_grid=not has_sv and not has_temp,
            spine_outward=30 if has_temp else 0,
        )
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


def _build_svp_plotly_layout(
    *,
    title_text: str,
    hovermode: str,
    height: int,
    margin: dict[str, int],
    y_top: float,
    has_temp: bool,
    has_sal: bool,
    xaxis3_position: float,
    legend_y: float,
    updatemenus: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    layout: dict[str, Any] = {
        "title": {
            "text": title_text,
            "x": 0.5,
            "y": 0.97,
            "yref": "container",
        },
        "template": "plotly_white",
        "hovermode": hovermode,
        "height": height,
        "margin": margin,
        "yaxis": {
            "title": "Depth (m)",
            "autorange": "reversed",
            "domain": [0.0, y_top],
        },
        "xaxis": {
            "title": "Sound Velocity (m/s)",
            "color": COLOR_SV,
            "anchor": "y",
            "showline": True,
            "linecolor": COLOR_SV,
        },
        "xaxis2": {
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
        "xaxis3": {
            "title": {"text": "Salinity (psu)", "standoff": 8},
            "overlaying": "x",
            "side": "top",
            "anchor": "free",
            "position": xaxis3_position,
            "color": COLOR_SAL,
            "showgrid": False,
            "showline": True,
            "linecolor": COLOR_SAL,
            "visible": has_sal,
        },
        "legend": {"orientation": "h", "y": legend_y, "x": 0.0},
    }
    if updatemenus is not None:
        layout["updatemenus"] = updatemenus
    return layout


def _make_single_cast_plotly_figure(profile: SvpProfile, *, title: str) -> go.Figure:
    fig = go.Figure()
    has_temp = _has_nonzero_series(profile.data, "Temp")
    has_sal = _has_nonzero_series(profile.data, "Salinity")
    _add_single_cast_traces(fig, profile, visible=True)

    y_top = (
        0.84 if (has_temp and has_sal) else (0.92 if (has_temp or has_sal) else 0.98)
    )
    subtitle = _plotly_subtitle(profile.stats)
    fig.update_layout(
        **_build_svp_plotly_layout(
            title_text=(
                f"{escape_plotly_html(title)}"
                f"<br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            hovermode="y unified",
            height=820,
            margin={"t": 150, "b": 75, "l": 80, "r": 60},
            y_top=y_top,
            has_temp=has_temp,
            has_sal=has_sal,
            xaxis3_position=0.96 if has_temp else y_top,
            legend_y=-0.1,
        )
    )
    return fig


def _make_multi_cast_plotly_figure(
    profiles: list[SvpProfile], *, title: str
) -> go.Figure:
    fig = go.Figure()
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
    overlay_title = f"{safe_title} — All Casts Overlay ({len(profiles)} profiles)"
    trace_groups.append(
        (
            f"All Casts — SV Overlay ({len(profiles)})",
            overlay_title,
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
        **_build_svp_plotly_layout(
            title_text=overlay_title,
            hovermode="closest",
            height=860,
            margin={"t": 175, "b": 80, "l": 80, "r": 60},
            y_top=0.96,
            has_temp=False,
            has_sal=False,
            xaxis3_position=0.95,
            legend_y=-0.11,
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
        )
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

    if len(profiles) == 1:
        return _make_single_cast_plotly_figure(profiles[0], title=title)
    return _make_multi_cast_plotly_figure(profiles, title=title)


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
        time_str = (stats.time or "").strip()
        parts.append(f"{stats.date} {time_str} UTC" if time_str else stats.date)
    if stats.max_depth is not None:
        parts.append(f"Max Depth: {stats.max_depth:.1f} m")
    if stats.mean_sv is not None:
        parts.append(f"Mean SV: {stats.mean_sv:.1f} m/s")
    return " | ".join(parts)


def _build_output_stems(files: list[Path]) -> dict[Path, str]:
    """Return unique output filename stems for discovered SVP files."""
    stem_counts: dict[str, int] = {}
    for path in files:
        key = path.stem.lower()
        stem_counts[key] = stem_counts.get(key, 0) + 1

    stems: dict[Path, str] = {}
    used: set[str] = set()
    for path in files:
        if stem_counts[path.stem.lower()] == 1:
            stems[path] = path.stem
            used.add(path.stem.lower())

    for path in files:
        if path in stems:
            continue
        ext = path.suffix.lstrip(".").lower()
        base = f"{path.stem}_{ext}" if ext else path.stem
        candidate = base
        suffix_num = 2
        while candidate.lower() in used:
            candidate = f"{base}_{suffix_num}"
            suffix_num += 1
        stems[path] = candidate
        used.add(candidate.lower())
    return stems


def _export_cast_figures(
    profile: SvpProfile,
    svp_path: Path,
    output_stem: str,
    config: SvpReportConfig,
    *,
    out_dir: Path,
    combined_pdf: PdfPages,
    pdf_metadata: dict[str, Any],
    result: SvpReportResult,
    individual_pdf_files: list[Path],
    individual_pdf_by_stem: dict[str, Path],
    individual_png_by_stem: dict[str, Path],
    log: LogCallback | None = None,
) -> None:
    fig = make_svp_figure(
        profile,
        title=config.title,
        company_logo=config.company_logo,
        client_logo=config.client_logo,
        log=log,
    )
    source_key = str(svp_path)
    try:
        if config.save_png:
            png_path = out_dir / f"{output_stem}.png"
            fig.savefig(
                png_path,
                format="png",
                dpi=DPI_DEFAULT,
                bbox_inches="tight",
            )
            result.png_files.append(png_path)
            individual_png_by_stem[source_key] = png_path
            emit_log(log, "info", f"Saved PNG: {png_path.name}")

        combined_pdf.savefig(fig, dpi=DPI_DEFAULT)

        if config.individual_pdfs:
            ind_pdf_path = out_dir / f"{output_stem}.pdf"
            with PdfPages(ind_pdf_path, metadata=pdf_metadata) as single_pdf:
                single_pdf.savefig(fig, dpi=DPI_DEFAULT)
            individual_pdf_files.append(ind_pdf_path)
            individual_pdf_by_stem[source_key] = ind_pdf_path
            emit_log(log, "info", f"Saved individual PDF: {ind_pdf_path.name}")
    finally:
        plt.close(fig)


def _write_svp_html_outputs(
    config: SvpReportConfig,
    *,
    out_dir: Path,
    timestamp: str,
    result: SvpReportResult,
    output_stems: dict[Path, str],
    individual_html_by_stem: dict[str, Path],
    log: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    include_js: bool | str = True if config.offline_html else "cdn"
    combined_html_path = out_dir / f"{timestamp}_SVP_Report.html"
    combined_html_fig = make_svp_plotly_figure(result.profiles, title=config.title)
    combined_html_fig.write_html(str(combined_html_path), include_plotlyjs=include_js)
    result.html_files.append(combined_html_path)
    emit_log(log, "success", f"Saved combined interactive HTML: {combined_html_path}")

    if config.individual_pdfs:
        for profile in result.profiles:
            check_cancelled(cancel_event)
            output_stem = output_stems.get(
                profile.source_path, profile.source_path.stem
            )
            html_path = out_dir / f"{output_stem}.html"
            html_fig = make_svp_plotly_figure([profile], title=config.title)
            html_fig.write_html(str(html_path), include_plotlyjs=include_js)
            result.html_files.append(html_path)
            individual_html_by_stem[str(profile.source_path)] = html_path
        emit_log(
            log,
            "info",
            f"Saved {len(result.profiles)} individual interactive HTML file(s)",
        )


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
        exts = ", ".join(sorted(SUPPORTED_SVP_EXTENSIONS))
        raise FileNotFoundError(
            f"No supported SVP files ({exts}) found in: {config.input_path}"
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
    output_stems = _build_output_stems(files)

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
                    progress(int((idx / total) * 90))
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
                    progress(int((idx / total) * 90))
                continue

            result.profiles.append(profile)
            result.processed_count += 1

            _export_cast_figures(
                profile,
                svp_path,
                output_stems[svp_path],
                config,
                out_dir=out_dir,
                combined_pdf=combined_pdf,
                pdf_metadata=pdf_metadata,
                result=result,
                individual_pdf_files=individual_pdf_files,
                individual_pdf_by_stem=individual_pdf_by_stem,
                individual_png_by_stem=individual_png_by_stem,
                log=log,
            )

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
        _write_svp_html_outputs(
            config,
            out_dir=out_dir,
            timestamp=timestamp,
            result=result,
            output_stems=output_stems,
            individual_html_by_stem=individual_html_by_stem,
            log=log,
            cancel_event=cancel_event,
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
