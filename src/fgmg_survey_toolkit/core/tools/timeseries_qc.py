"""Time-Series / Data QC engine: multi-column ASCII ingestion, statistics, limits, and WebGL Plotly HTML."""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from fgmg_survey_toolkit.core.models import (
    LogCallback,
    ProgressCallback,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.timeseries import (
    MultiColTimeSeries,
    read_multicol_timeseries,
)
from fgmg_survey_toolkit.core.reporting import (
    COLOR_SV,
    escape_plotly_hover,
    escape_plotly_html,
    make_timestamp_prefix,
)
from fgmg_survey_toolkit.core.timeseries import FrequencyInfo

LayoutMode = Literal["Stacked", "Overlay"]

_SERIES_COLORS: tuple[str, ...] = (
    COLOR_SV,
    "#0f766e",
    "#7c3aed",
    "#0284c7",
    "#16a34a",
    "#db2777",
    "#b45309",
    "#334155",
)
_COLOR_ROLLING = "#d97706"
_COLOR_LIMIT = "#dc2626"
_COLOR_SIGMA1 = "#2563eb"
_COLOR_SIGMA2 = "#64748b"
_MAX_PLOT_POINTS = 250_000
_MAX_EXCEEDANCE_MARKERS = 10_000


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip())
    return cleaned.strip("_") or "data"


@dataclass(slots=True)
class TimeSeriesQcConfig:
    """Input configuration for interactive ASCII/CSV Time-Series Data QC."""

    input_path: Path
    output_folder: Path
    datetime_column: str = ""
    data_columns: tuple[str, ...] = ()
    layout_mode: LayoutMode = "Stacked"
    show_mean: bool = True
    show_1sigma: bool = True
    show_2sigma: bool = True
    lower_limit: float | None = None
    upper_limit: float | None = None
    highlight_exceedances: bool = True
    break_gaps: bool = True
    rolling_window: int = 0
    include_histogram: bool = False
    save_csv: bool = True
    offline_html: bool = True
    header_row: int = 1
    value_start_row: int = 2
    separator: str = ""
    start_time: datetime | None = None
    end_time: datetime | None = None
    title: str = ""
    vessel: str = ""
    project_name: str = ""
    client_name: str = ""


@dataclass(slots=True)
class ColumnQcStats:
    """Summary statistics and limit compliance metrics for one numeric column."""

    column: str
    count: int
    missing_count: int
    frequency_hz: float
    gap_count: int
    max_gap_s: float
    mean: float
    median: float
    sd1: float
    sd2: float
    rms: float
    min_val: float
    max_val: float
    p2p: float
    limit_basis: str
    exceedance_count: int
    in_spec_pct: float | None

    def to_csv_row(self) -> dict[str, Any]:
        return {
            "Column": self.column,
            "Samples": self.count,
            "Missing": self.missing_count,
            "Frequency_Hz": round(self.frequency_hz, 4),
            "Large_Gaps": self.gap_count,
            "Max_Gap_s": round(self.max_gap_s, 3),
            "Mean": self.mean,
            "Median": self.median,
            "SD_1Sigma": self.sd1,
            "SD_2Sigma": self.sd2,
            "RMS": self.rms,
            "Min": self.min_val,
            "Max": self.max_val,
            "Peak_to_Peak": self.p2p,
            "Limit_Basis": self.limit_basis,
            "Exceedances": self.exceedance_count,
            "In_Spec_Pct": round(self.in_spec_pct, 3)
            if self.in_spec_pct is not None
            else None,
        }


@dataclass(slots=True)
class TimeSeriesQcResult:
    """Artifacts and statistics produced by `run_timeseries_qc`."""

    output_folder: Path
    html_file: Path
    csv_file: Path | None
    datetime_label: str
    row_count: int
    frequency: FrequencyInfo
    column_stats: list[ColumnQcStats] = field(default_factory=list)


def _compute_exceedance_mask(
    values: np.ndarray,
    *,
    mean: float,
    sd1: float,
    show_1sigma: bool,
    show_2sigma: bool,
    lower_limit: float | None,
    upper_limit: float | None,
) -> tuple[np.ndarray, str]:
    """Return boolean mask of out-of-limit samples and the active limit basis label."""
    finite = np.isfinite(values)
    mask = np.zeros(len(values), dtype=bool)

    if lower_limit is not None or upper_limit is not None:
        if lower_limit is not None:
            mask |= finite & (values < lower_limit)
        if upper_limit is not None:
            mask |= finite & (values > upper_limit)
        parts: list[str] = []
        if lower_limit is not None:
            parts.append(f"L={lower_limit:g}")
        if upper_limit is not None:
            parts.append(f"U={upper_limit:g}")
        return mask, f"User ({', '.join(parts)})"

    if show_2sigma and sd1 > 0:
        mask = finite & (np.abs(values - mean) > 2.0 * sd1)
        return mask, "±2σ"

    if show_1sigma and sd1 > 0:
        mask = finite & (np.abs(values - mean) > sd1)
        return mask, "±1σ"

    return mask, "None"


def compute_column_qc_stats(
    df: pd.DataFrame,
    column: str,
    frequency: FrequencyInfo,
    *,
    show_1sigma: bool = True,
    show_2sigma: bool = True,
    lower_limit: float | None = None,
    upper_limit: float | None = None,
) -> ColumnQcStats:
    """Compute basic QC statistics and limit compliance for one column."""
    raw = pd.to_numeric(df[column], errors="coerce").to_numpy(dtype=float)
    finite_mask = np.isfinite(raw)
    vals = raw[finite_mask]
    count = int(len(vals))
    missing = int(len(raw) - count)
    if count == 0:
        raise ValueError(f"Column '{column}' has zero finite numeric samples.")

    mean_v = float(np.mean(vals))
    median_v = float(np.median(vals))
    sd1_v = float(np.std(vals, ddof=1)) if count > 1 else 0.0
    sd2_v = 2.0 * sd1_v
    rms_v = float(np.sqrt(np.mean(vals**2)))
    min_v = float(np.min(vals))
    max_v = float(np.max(vals))
    p2p_v = max_v - min_v

    exc_mask, basis = _compute_exceedance_mask(
        vals,
        mean=mean_v,
        sd1=sd1_v,
        show_1sigma=show_1sigma,
        show_2sigma=show_2sigma,
        lower_limit=lower_limit,
        upper_limit=upper_limit,
    )
    exc_count = int(np.sum(exc_mask))
    in_spec_pct: float | None = (
        100.0 * (count - exc_count) / count if basis != "None" else None
    )

    return ColumnQcStats(
        column=column,
        count=count,
        missing_count=missing,
        frequency_hz=frequency.frequency_hz,
        gap_count=frequency.large_gap_count,
        max_gap_s=frequency.max_gap_s,
        mean=mean_v,
        median=median_v,
        sd1=sd1_v,
        sd2=sd2_v,
        rms=rms_v,
        min_val=min_v,
        max_val=max_v,
        p2p=p2p_v,
        limit_basis=basis,
        exceedance_count=exc_count,
        in_spec_pct=in_spec_pct,
    )


def _prepare_plot_arrays(
    times: pd.Series,
    values: np.ndarray,
    *,
    break_gaps: bool,
    median_dt_s: float,
    gap_multiplier: float = 5.0,
    max_points: int = _MAX_PLOT_POINTS,
) -> tuple[pd.Series, np.ndarray]:
    """Decimate huge series if needed and optionally insert NaN breaks across large time gaps."""
    n = len(times)
    if n == 0:
        return times, values

    if n > max_points:
        stride = max(1, math.ceil(n / max_points))
        idxs = list(range(0, n, stride))
        if idxs[-1] != n - 1:
            idxs.append(n - 1)
        t_work = times.iloc[idxs].reset_index(drop=True)
        v_work = values[idxs]
    else:
        t_work = times.reset_index(drop=True)
        v_work = values

    if not break_gaps or median_dt_s <= 0 or len(t_work) < 2:
        return t_work, v_work

    dt_sec = t_work.diff().dt.total_seconds().iloc[1:].to_numpy(dtype=float)
    gap_positions = np.where(dt_sec > gap_multiplier * median_dt_s)[0] + 1
    if len(gap_positions) == 0:
        return t_work, v_work

    # Insert one NaN midpoint at each detected gap so lines break cleanly
    t_list = t_work.tolist()
    v_list = v_work.tolist()
    out_t: list[Any] = []
    out_v: list[float] = []
    prev_i = 0
    for g_pos in gap_positions:
        g_idx = int(g_pos)
        out_t.extend(t_list[prev_i:g_idx])
        out_v.extend(v_list[prev_i:g_idx])
        mid_t = t_list[g_idx - 1] + (t_list[g_idx] - t_list[g_idx - 1]) / 2
        out_t.append(mid_t)
        out_v.append(float("nan"))
        prev_i = g_idx
    out_t.extend(t_list[prev_i:])
    out_v.extend(v_list[prev_i:])
    return pd.Series(out_t), np.asarray(out_v, dtype=float)


def _add_limit_lines(
    fig: go.Figure,
    stats: ColumnQcStats,
    config: TimeSeriesQcConfig,
    *,
    row: int,
    col: int,
    include_sigma: bool = True,
    annotate: bool = True,
) -> None:
    """Add Mean, ±1σ, ±2σ, and user-defined Lower/Upper limit lines to a subplot."""

    def _hline(
        y_val: float,
        *,
        line_dash: str,
        line_color: str,
        line_width: float,
        text: str | None = None,
        position: str = "top right",
        font_size: int = 9,
        xshift: int = -4,
    ) -> None:
        kwargs: dict[str, Any] = {
            "y": y_val,
            "line_dash": line_dash,
            "line_color": line_color,
            "line_width": line_width,
            "row": row,
            "col": col,
        }
        if annotate and text:
            kwargs["annotation_text"] = text
            kwargs["annotation_position"] = position
            kwargs["annotation_font"] = {"size": font_size, "color": line_color}
            kwargs["annotation_bgcolor"] = "rgba(255, 255, 255, 0.85)"
            kwargs["annotation_borderpad"] = 2
            kwargs["annotation_xshift"] = xshift
        fig.add_hline(**kwargs)

    if include_sigma and config.show_2sigma and stats.sd2 > 0:
        fig.add_hrect(
            y0=stats.mean - stats.sd2,
            y1=stats.mean + stats.sd2,
            fillcolor="rgba(1, 47, 102, 0.06)",
            line_width=0,
            row=row,
            col=col,
        )
        for sign, tag, pos in (
            (+1.0, "+2σ", "top right"),
            (-1.0, "−2σ", "bottom right"),
        ):
            y_val = stats.mean + sign * stats.sd2
            _hline(
                y_val,
                line_dash="dash",
                line_color=_COLOR_SIGMA2,
                line_width=1.0,
                text=f"{tag} ({y_val:.3g})",
                position=pos,
            )

    if include_sigma and config.show_1sigma and stats.sd1 > 0:
        fig.add_hrect(
            y0=stats.mean - stats.sd1,
            y1=stats.mean + stats.sd1,
            fillcolor="rgba(37, 99, 235, 0.09)",
            line_width=0,
            row=row,
            col=col,
        )
        for sign, tag, pos in (
            (+1.0, "+1σ", "top right"),
            (-1.0, "−1σ", "bottom right"),
        ):
            y_val = stats.mean + sign * stats.sd1
            _hline(
                y_val,
                line_dash="dot",
                line_color=_COLOR_SIGMA1,
                line_width=1.0,
                text=f"{tag} ({y_val:.3g})",
                position=pos,
            )

    if include_sigma and config.show_mean:
        _hline(
            stats.mean,
            line_dash="dot",
            line_color="#0f172a",
            line_width=1.1,
            text=f"Mean ({stats.mean:.3g})",
            position="top left",
            xshift=4,
        )

    if config.upper_limit is not None:
        _hline(
            config.upper_limit,
            line_dash="dash",
            line_color=_COLOR_LIMIT,
            line_width=1.6,
            text=f"Upper Limit ({config.upper_limit:g})",
            position="top right",
            font_size=10,
        )

    if config.lower_limit is not None:
        _hline(
            config.lower_limit,
            line_dash="dash",
            line_color=_COLOR_LIMIT,
            line_width=1.6,
            text=f"Lower Limit ({config.lower_limit:g})",
            position="bottom right",
            font_size=10,
        )


def _build_stats_table_trace(stats_list: list[ColumnQcStats]) -> go.Table:
    headers = [
        "Column",
        "Samples",
        "Missing",
        "Rate (Hz)",
        "Gaps",
        "Mean",
        "Median",
        "SD (1σ)",
        "±2σ (95%)",
        "RMS",
        "Min",
        "Max",
        "P2P",
        "Exceedances",
        "In-Spec (%)",
    ]
    in_spec_fills: list[str] = []
    for st in stats_list:
        if st.in_spec_pct is None:
            in_spec_fills.append("#f8fafc")
        elif st.in_spec_pct >= 99.0:
            in_spec_fills.append("#dcfce7")
        elif st.in_spec_pct >= 95.0:
            in_spec_fills.append("#fef3c7")
        else:
            in_spec_fills.append("#fee2e2")

    row_bg = ["#ffffff" if i % 2 == 0 else "#f8fafc" for i in range(len(stats_list))]
    cell_colors = [row_bg] * (len(headers) - 1) + [in_spec_fills]

    cells = [
        [st.column for st in stats_list],
        [f"{st.count:,}" for st in stats_list],
        [f"{st.missing_count:,}" for st in stats_list],
        [f"{st.frequency_hz:.2f}" if st.frequency_hz > 0 else "—" for st in stats_list],
        [
            f"{st.gap_count} (max {st.max_gap_s:.1f}s)" if st.gap_count > 0 else "0"
            for st in stats_list
        ],
        [f"{st.mean:.4g}" for st in stats_list],
        [f"{st.median:.4g}" for st in stats_list],
        [f"{st.sd1:.4g}" for st in stats_list],
        [f"±{st.sd2:.4g}" for st in stats_list],
        [f"{st.rms:.4g}" for st in stats_list],
        [f"{st.min_val:.4g}" for st in stats_list],
        [f"{st.max_val:.4g}" for st in stats_list],
        [f"{st.p2p:.4g}" for st in stats_list],
        [
            f"{st.exceedance_count:,} ({st.limit_basis})"
            if st.limit_basis != "None"
            else "—"
            for st in stats_list
        ],
        [
            f"{st.in_spec_pct:.2f}%" if st.in_spec_pct is not None else "—"
            for st in stats_list
        ],
    ]
    return go.Table(
        header={
            "values": headers,
            "fill_color": COLOR_SV,
            "font": {"color": "white", "size": 11},
            "align": "center",
            "height": 26,
        },
        cells={
            "values": cells,
            "fill_color": cell_colors,
            "font": {"size": 11, "color": "#0f172a"},
            "align": "center",
            "height": 23,
        },
    )


def make_timeseries_qc_plotly_figure(
    dataset: MultiColTimeSeries,
    stats_list: list[ColumnQcStats],
    config: TimeSeriesQcConfig,
) -> go.Figure:
    """Build an interactive WebGL Plotly HTML QC dashboard for ASCII/CSV time-series data."""
    if not stats_list:
        raise ValueError("Cannot build Time-Series QC figure with zero columns.")

    title = config.title.strip() or f"Time-Series Data QC — {dataset.source_path.name}"
    sub_parts: list[str] = []
    if config.vessel:
        sub_parts.append(f"Vessel: {config.vessel}")
    if config.project_name:
        sub_parts.append(f"Project: {config.project_name}")
    if config.client_name:
        sub_parts.append(f"Client: {config.client_name}")
    dt_start = pd.Timestamp(dataset.data["Datetime"].iloc[0]).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    dt_end = pd.Timestamp(dataset.data["Datetime"].iloc[-1]).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    sub_parts.append(f"{dt_start} → {dt_end}")
    sub_parts.append(
        f"{len(dataset.data):,} rows @ {dataset.frequency.frequency_hz:.2f} Hz"
    )
    if dataset.frequency.large_gap_count > 0:
        sub_parts.append(
            f"{dataset.frequency.large_gap_count} time gap(s) (max {dataset.frequency.max_gap_s:.1f}s)"
        )
    subtitle = " | ".join(sub_parts)

    df = dataset.data
    times_full = df["Datetime"]
    n_cols = len(stats_list)
    table_height_px = min(280, 95 + 26 * n_cols)

    rangeselector = {
        "y": 1.07,
        "yanchor": "bottom",
        "buttons": [
            {"count": 1, "label": "1m", "step": "minute", "stepmode": "backward"},
            {"count": 10, "label": "10m", "step": "minute", "stepmode": "backward"},
            {"count": 1, "label": "1h", "step": "hour", "stepmode": "backward"},
            {"count": 6, "label": "6h", "step": "hour", "stepmode": "backward"},
            {"step": "all", "label": "All"},
        ],
    }

    if config.layout_mode == "Stacked":
        total_rows = 1 + n_cols
        plot_row_px = 360 if n_cols <= 3 else 315
        v_gap_px = 78 if config.include_histogram else 64
        total_height = max(
            840,
            175 + table_height_px + plot_row_px * n_cols + v_gap_px * (total_rows - 1),
        )
        plot_area_px = max(400, total_height - 190)
        max_valid_v_spacing = max(0.02, (1.0 / total_rows) - 0.02)
        v_spacing = min(max_valid_v_spacing, max(0.04, v_gap_px / plot_area_px))
        tbl_frac = min(0.26, max(0.10, table_height_px / plot_area_px))
        rem_frac = (1.0 - tbl_frac) / n_cols
        row_heights = [tbl_frac] + [rem_frac] * n_cols

        if config.include_histogram:
            specs_hist: list[list[dict[str, Any] | None]] = [
                [{"type": "table", "colspan": 2}, None]
            ] + [[{"type": "xy"}, {"type": "xy"}] for _ in stats_list]
            subplot_titles: list[str] = ["Basic Data Statistics"]
            for st in stats_list:
                subplot_titles.extend([st.column, f"{st.column} Distribution"])
            fig = make_subplots(
                rows=total_rows,
                cols=2,
                column_widths=[0.79, 0.21],
                row_heights=row_heights,
                specs=specs_hist,
                vertical_spacing=v_spacing,
                horizontal_spacing=0.06,
                subplot_titles=tuple(subplot_titles),
            )
        else:
            specs_stack = [[{"type": "table"}]] + [[{"type": "xy"}] for _ in stats_list]
            subplot_titles = ["Basic Data Statistics"] + [
                st.column for st in stats_list
            ]
            fig = make_subplots(
                rows=total_rows,
                cols=1,
                shared_xaxes=True,
                row_heights=row_heights,
                specs=specs_stack,
                vertical_spacing=v_spacing,
                subplot_titles=tuple(subplot_titles),
            )

        fig.add_trace(_build_stats_table_trace(stats_list), row=1, col=1)

        for idx, st in enumerate(stats_list):
            row_idx = idx + 2
            color = _SERIES_COLORS[idx % len(_SERIES_COLORS)]
            raw_vals = df[st.column].to_numpy(dtype=float)
            safe_col_hover = escape_plotly_hover(st.column)

            plot_t, plot_v = _prepare_plot_arrays(
                times_full,
                raw_vals,
                break_gaps=config.break_gaps,
                median_dt_s=dataset.frequency.median_dt_s,
            )
            fig.add_trace(
                go.Scattergl(
                    x=plot_t,
                    y=plot_v,
                    mode="lines",
                    name=st.column,
                    legendgroup=st.column,
                    connectgaps=False,
                    line={"color": color, "width": 1.6},
                    hovertemplate=(
                        f"%{{x}}<br>{safe_col_hover}: %{{y:.4g}}<extra></extra>"
                    ),
                ),
                row=row_idx,
                col=1,
            )

            if config.rolling_window >= 2:
                roll_vals = (
                    pd.Series(raw_vals)
                    .rolling(window=config.rolling_window, min_periods=1, center=True)
                    .mean()
                    .to_numpy(dtype=float)
                )
                roll_t, roll_v = _prepare_plot_arrays(
                    times_full,
                    roll_vals,
                    break_gaps=config.break_gaps,
                    median_dt_s=dataset.frequency.median_dt_s,
                )
                fig.add_trace(
                    go.Scattergl(
                        x=roll_t,
                        y=roll_v,
                        mode="lines",
                        name=f"{st.column} Rolling ({config.rolling_window})",
                        legendgroup=st.column,
                        connectgaps=False,
                        line={"color": _COLOR_ROLLING, "width": 2.0},
                        hovertemplate=("%{x}<br>Rolling Mean: %{y:.4g}<extra></extra>"),
                    ),
                    row=row_idx,
                    col=1,
                )

            if config.highlight_exceedances and st.exceedance_count > 0:
                exc_mask, _ = _compute_exceedance_mask(
                    raw_vals,
                    mean=st.mean,
                    sd1=st.sd1,
                    show_1sigma=config.show_1sigma,
                    show_2sigma=config.show_2sigma,
                    lower_limit=config.lower_limit,
                    upper_limit=config.upper_limit,
                )
                exc_indices = np.where(exc_mask)[0]
                if len(exc_indices) > _MAX_EXCEEDANCE_MARKERS:
                    step = math.ceil(len(exc_indices) / _MAX_EXCEEDANCE_MARKERS)
                    exc_indices = exc_indices[::step]
                fig.add_trace(
                    go.Scattergl(
                        x=times_full.iloc[exc_indices],
                        y=raw_vals[exc_indices],
                        mode="markers",
                        name=f"{st.column} Out of Limit ({st.limit_basis})",
                        legendgroup=st.column,
                        marker={"color": _COLOR_LIMIT, "size": 5, "symbol": "circle"},
                        hovertemplate=(
                            f"%{{x}}<br>OUT OF LIMIT ({escape_plotly_hover(st.limit_basis)}): "
                            "%{y:.4g}<extra></extra>"
                        ),
                    ),
                    row=row_idx,
                    col=1,
                )

            _add_limit_lines(
                fig,
                st,
                config,
                row=row_idx,
                col=1,
                include_sigma=True,
                annotate=True,
            )

            fig.update_yaxes(
                title_text=st.column, title_standoff=10, row=row_idx, col=1
            )
            if config.include_histogram:
                if idx > 0:
                    # Synchronize x-axes across stacked time-series when 2-column histogram layout is used
                    fig.update_xaxes(matches="x", row=row_idx, col=1)
                fig.update_xaxes(
                    showticklabels=(row_idx == total_rows), row=row_idx, col=1
                )

            if config.include_histogram:
                finite_vals = raw_vals[np.isfinite(raw_vals)]
                fig.add_trace(
                    go.Histogram(
                        y=finite_vals,
                        orientation="h",
                        nbinsy=40,
                        name=f"{st.column} Hist",
                        legendgroup=st.column,
                        showlegend=False,
                        marker={"color": color, "opacity": 0.72},
                        hovertemplate="Value: %{y:.4g}<br>Count: %{x}<extra></extra>",
                    ),
                    row=row_idx,
                    col=2,
                )
                _add_limit_lines(
                    fig,
                    st,
                    config,
                    row=row_idx,
                    col=2,
                    include_sigma=True,
                    annotate=False,
                )
                # Link histogram y-axis to its corresponding time-series subplot y-axis
                ts_yaxis_name = f"y{2 * idx + 1}" if idx > 0 else "y"
                fig.update_yaxes(
                    matches=ts_yaxis_name, showticklabels=False, row=row_idx, col=2
                )
                if row_idx == total_rows:
                    fig.update_xaxes(
                        title_text="Count", title_standoff=6, row=row_idx, col=2
                    )

        fig.update_xaxes(rangeselector=rangeselector, row=2, col=1)
        fig.update_xaxes(
            title_text=f"Time ({dataset.datetime_label})",
            title_standoff=8,
            row=total_rows,
            col=1,
        )

    else:
        # Overlay mode: all selected columns on one shared time-series subplot
        total_rows = 3 if config.include_histogram else 2
        total_height = 1050 if config.include_histogram else 860
        tbl_frac = min(0.26, max(0.14, table_height_px / total_height))
        specs_ov: list[list[dict[str, Any] | None]]
        titles_ov: tuple[str, ...]
        if config.include_histogram:
            row_heights = [tbl_frac, (1.0 - tbl_frac) * 0.68, (1.0 - tbl_frac) * 0.32]
            specs_ov = [[{"type": "table"}], [{"type": "xy"}], [{"type": "xy"}]]
            titles_ov = (
                "Basic Data Statistics",
                "Time-Series Overlay",
                "Value Distribution",
            )
        else:
            row_heights = [tbl_frac, 1.0 - tbl_frac]
            specs_ov = [[{"type": "table"}], [{"type": "xy"}]]
            titles_ov = ("Basic Data Statistics", "Time-Series Overlay")

        fig = make_subplots(
            rows=total_rows,
            cols=1,
            row_heights=row_heights,
            specs=specs_ov,
            vertical_spacing=0.07,
            subplot_titles=titles_ov,
        )
        fig.add_trace(_build_stats_table_trace(stats_list), row=1, col=1)

        for idx, st in enumerate(stats_list):
            color = _SERIES_COLORS[idx % len(_SERIES_COLORS)]
            raw_vals = df[st.column].to_numpy(dtype=float)
            safe_col_hover = escape_plotly_hover(st.column)
            plot_t, plot_v = _prepare_plot_arrays(
                times_full,
                raw_vals,
                break_gaps=config.break_gaps,
                median_dt_s=dataset.frequency.median_dt_s,
            )
            fig.add_trace(
                go.Scattergl(
                    x=plot_t,
                    y=plot_v,
                    mode="lines",
                    name=st.column,
                    legendgroup=st.column,
                    connectgaps=False,
                    line={"color": color, "width": 1.6},
                    hovertemplate=(
                        f"%{{x}}<br>{safe_col_hover}: %{{y:.4g}}<extra></extra>"
                    ),
                ),
                row=2,
                col=1,
            )

            if config.rolling_window >= 2:
                roll_vals = (
                    pd.Series(raw_vals)
                    .rolling(window=config.rolling_window, min_periods=1, center=True)
                    .mean()
                    .to_numpy(dtype=float)
                )
                roll_t, roll_v = _prepare_plot_arrays(
                    times_full,
                    roll_vals,
                    break_gaps=config.break_gaps,
                    median_dt_s=dataset.frequency.median_dt_s,
                )
                fig.add_trace(
                    go.Scattergl(
                        x=roll_t,
                        y=roll_v,
                        mode="lines",
                        name=f"{st.column} Rolling ({config.rolling_window})",
                        legendgroup=st.column,
                        connectgaps=False,
                        line={"color": color, "width": 2.0, "dash": "dash"},
                        hovertemplate=(
                            f"%{{x}}<br>{safe_col_hover} Rolling: %{{y:.4g}}<extra></extra>"
                        ),
                    ),
                    row=2,
                    col=1,
                )

            if config.highlight_exceedances and st.exceedance_count > 0:
                exc_mask, _ = _compute_exceedance_mask(
                    raw_vals,
                    mean=st.mean,
                    sd1=st.sd1,
                    show_1sigma=config.show_1sigma,
                    show_2sigma=config.show_2sigma,
                    lower_limit=config.lower_limit,
                    upper_limit=config.upper_limit,
                )
                exc_indices = np.where(exc_mask)[0]
                if len(exc_indices) > _MAX_EXCEEDANCE_MARKERS:
                    step = math.ceil(len(exc_indices) / _MAX_EXCEEDANCE_MARKERS)
                    exc_indices = exc_indices[::step]
                fig.add_trace(
                    go.Scattergl(
                        x=times_full.iloc[exc_indices],
                        y=raw_vals[exc_indices],
                        mode="markers",
                        name=f"{st.column} Out of Limit",
                        legendgroup=st.column,
                        marker={"color": _COLOR_LIMIT, "size": 5},
                        hovertemplate=(
                            f"%{{x}}<br>{safe_col_hover} OUT OF LIMIT: "
                            "%{y:.4g}<extra></extra>"
                        ),
                    ),
                    row=2,
                    col=1,
                )

            if config.include_histogram:
                finite_vals = raw_vals[np.isfinite(raw_vals)]
                fig.add_trace(
                    go.Histogram(
                        x=finite_vals,
                        nbinsx=45,
                        name=st.column,
                        legendgroup=st.column,
                        showlegend=False,
                        marker={"color": color},
                        opacity=0.55 if n_cols > 1 else 0.78,
                    ),
                    row=3,
                    col=1,
                )

        # In Overlay mode, show σ/mean lines only when unambiguous (single series)
        # while always drawing user-defined specification limits.
        _add_limit_lines(
            fig,
            stats_list[0],
            config,
            row=2,
            col=1,
            include_sigma=(n_cols == 1),
            annotate=True,
        )
        fig.update_xaxes(
            title_text=f"Time ({dataset.datetime_label})",
            rangeselector=rangeselector,
            row=2,
            col=1,
        )
        fig.update_yaxes(
            title_text=stats_list[0].column if n_cols == 1 else "Value",
            row=2,
            col=1,
        )
        if config.include_histogram:
            fig.update_layout(barmode="overlay")
            fig.update_xaxes(title_text="Value", row=3, col=1)
            fig.update_yaxes(title_text="Count", row=3, col=1)

    fig.update_layout(
        title={
            "text": (
                f"<b>{escape_plotly_html(title)}</b>"
                f"<br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            "x": 0.5,
            "y": 0.985,
            "yref": "container",
        },
        template="plotly_white",
        hovermode="x unified",
        height=total_height,
        margin={"t": 125, "b": 65, "l": 85, "r": 45},
        legend={"orientation": "h", "y": -0.04, "x": 0.0},
    )
    return fig


def run_timeseries_qc(
    config: TimeSeriesQcConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> TimeSeriesQcResult:
    """Run ASCII/CSV Time-Series Data QC, exporting an interactive HTML plot and optional CSV."""
    check_cancelled(cancel_event)
    if (
        config.lower_limit is not None
        and config.upper_limit is not None
        and config.lower_limit > config.upper_limit
    ):
        raise ValueError(
            f"Lower limit ({config.lower_limit}) cannot be greater than upper limit ({config.upper_limit})."
        )

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    if progress:
        progress(10)

    dataset = read_multicol_timeseries(
        config.input_path,
        datetime_col=config.datetime_column or None,
        data_cols=list(config.data_columns) if config.data_columns else None,
        header_row=config.header_row,
        value_start_row=config.value_start_row,
        separator=config.separator or None,
        start_time=config.start_time,
        end_time=config.end_time,
        log=log,
    )
    check_cancelled(cancel_event)
    if progress:
        progress(40)

    stats_list: list[ColumnQcStats] = []
    for col in dataset.data_columns:
        st = compute_column_qc_stats(
            dataset.data,
            col,
            dataset.frequency,
            show_1sigma=config.show_1sigma,
            show_2sigma=config.show_2sigma,
            lower_limit=config.lower_limit,
            upper_limit=config.upper_limit,
        )
        stats_list.append(st)
        spec_note = (
            f", {st.in_spec_pct:.1f}% in-spec ({st.exceedance_count} exceedances vs {st.limit_basis})"
            if st.in_spec_pct is not None
            else ""
        )
        emit_log(
            log,
            "info",
            f"QC [{col}]: n={st.count:,}, mean={st.mean:.4g}, sd={st.sd1:.4g}, "
            f"range=[{st.min_val:.4g}, {st.max_val:.4g}]{spec_note}",
        )

    check_cancelled(cancel_event)
    if progress:
        progress(65)

    timestamp = make_timestamp_prefix(datetime.now())
    stem_slug = _slug(dataset.source_path.stem)

    html_path = out_dir / f"{timestamp}_{stem_slug}_Data_QC.html"
    fig = make_timeseries_qc_plotly_figure(dataset, stats_list, config)
    include_js: bool | str = True if config.offline_html else "cdn"
    fig.write_html(str(html_path), include_plotlyjs=include_js)
    emit_log(log, "success", f"Saved interactive Data QC HTML: {html_path}")

    csv_path: Path | None = None
    if config.save_csv:
        csv_path = out_dir / f"{timestamp}_{stem_slug}_QC_Statistics.csv"
        pd.DataFrame([st.to_csv_row() for st in stats_list]).to_csv(
            csv_path, index=False
        )
        emit_log(log, "success", f"Saved QC statistics CSV: {csv_path}")

    if progress:
        progress(100)

    return TimeSeriesQcResult(
        output_folder=out_dir,
        html_file=html_path,
        csv_file=csv_path,
        datetime_label=dataset.datetime_label,
        row_count=len(dataset.data),
        frequency=dataset.frequency,
        column_stats=stats_list,
    )
