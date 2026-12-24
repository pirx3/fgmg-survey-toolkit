"""Weather Plots engine: corrected wind roses, wind force shares, sea state, temp/pressure, and wind speed."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

import matplotlib
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from matplotlib.artist import Artist
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.dates import DateFormatter, DayLocator
from matplotlib.figure import Figure
from matplotlib.projections.polar import PolarAxes
from plotly.subplots import make_subplots

from fgmg_survey_toolkit.core.models import (
    VESSEL_LIST,
    LogCallback,
    ProgressCallback,
    check_cancelled,
    emit_log,
)
from fgmg_survey_toolkit.core.readers.weather import (
    COMPASS_16_DEGREES,
    COMPASS_16_LABELS,
    COMPASS_LABEL_TO_DEG,
    read_bol_weather_excel,
)
from fgmg_survey_toolkit.core.reporting import (
    COLOR_SV,
    COLOR_TEMP,
    DPI_DEFAULT,
    FACECOLOR_DEFAULT,
    GRID_COLOR,
    build_pdf_metadata,
    escape_plotly_html,
    make_timestamp_prefix,
)

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

_BEAUFORT_BINS: tuple[float, ...] = (
    -1.0,
    0.0,
    2.0,
    4.0,
    6.0,
    8.0,
    10.0,
    12.0,
    float("inf"),
)
_HOURS_PER_DAY = 24.0
_COMPASS_SECTOR_COUNT = len(COMPASS_16_DEGREES)
_AXIS_PADDING_DEFAULT = 5.0


@dataclass(slots=True)
class WeatherPlotsConfig:
    """Input configuration for generating BOL-Weather metocean plots."""

    excel_path: Path
    output_folder: Path
    sheet_name: str = "BOL-Weather"
    recording_interval_hours: float = 6.0
    segment: str = ""
    start_date: str | datetime | None = None
    end_date: str | datetime | None = None
    vessel: str = VESSEL_LIST[0]
    project_name: str = ""
    client_name: str = ""
    units: str = "Bft"
    date_format: str = "%d %b %Y"
    palette: str = "inferno"
    bar_color: str = "#6788b1"
    rose_color: str = "#d62728"
    dpi: int = DPI_DEFAULT
    save_pdf: bool = True
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    offline_html: bool = True


@dataclass(slots=True)
class WeatherSummaryStats:
    """High-level summary statistics of a parsed BOL-Weather dataset."""

    total_records: int
    directional_wind_records: int
    calm_records: int
    var_records: int
    total_days: float
    date_min: pd.Timestamp
    date_max: pd.Timestamp
    max_wind_bft: float | None
    max_wind_kn: float | None
    mean_temp_c: float | None
    mean_pressure_hpa: float | None


@dataclass(slots=True)
class WeatherPlotsResult:
    """Outputs produced by a Weather Plots run."""

    output_folder: Path
    stats: WeatherSummaryStats
    wind_force_table: pd.DataFrame
    pdf_file: Path | None = None
    png_files: list[Path] = field(default_factory=list)
    csv_file: Path | None = None
    html_file: Path | None = None


def make_beaufort_labels(units: str = "Bft") -> list[str]:
    """Return numerically ordered Beaufort bin labels starting with 'calm'."""
    labels: list[str] = []
    for left, right in zip(_BEAUFORT_BINS[:-1], _BEAUFORT_BINS[1:], strict=True):
        if left == _BEAUFORT_BINS[0]:
            labels.append("calm")
        elif np.isinf(right):
            labels.append(f">{int(left)} {units}")
        else:
            labels.append(f"{int(left)} - {int(right)} {units}")
    return labels


def compute_wind_force_shares(
    df_weather: pd.DataFrame,
    *,
    recording_interval_hours: float = 6.0,
    units: str = "Bft",
) -> pd.DataFrame:
    """Compute Wind Force Shares in days across all 16 compass sectors in numerical bin order.

    Fixes legacy bugs:
    - Uses exact 16 directions (0..337.5°), never 17 (which wrapped 360° onto 0° N).
    - Distributes ALL calm observations (`speed == 0`, including blank/'CALM'/'VAR' directions)
      evenly across all 16 sectors (`calm_days / 16`) without double-counting them in directional bins.
    - Preserves numerical Beaufort column ordering (calm -> 0-2 -> 2-4 -> ... -> >12).
    """
    if recording_interval_hours <= 0:
        raise ValueError("recording_interval_hours must be positive.")

    records_per_day = _HOURS_PER_DAY / recording_interval_hours
    ordered_labels = make_beaufort_labels(units)
    non_calm_bins = list(_BEAUFORT_BINS[1:])  # [0, 2, 4, 6, 8, 10, 12, inf]
    non_calm_labels = ordered_labels[1:]

    # Count all calm observations (speed == 0) regardless of directionStr
    valid_speed = df_weather["speed"].dropna()
    calm_count = int((valid_speed == 0).sum())
    calm_days_per_sector = (calm_count / records_per_day) / float(_COMPASS_SECTOR_COUNT)

    # Directional non-calm observations (speed > 0 and valid 16-point compass label)
    directional = df_weather[
        df_weather["directionStr"].isin(COMPASS_LABEL_TO_DEG)
        & (df_weather["speed"] > 0)
    ].copy()

    result = pd.DataFrame(
        0.0,
        index=pd.Index(COMPASS_16_DEGREES, name="direction"),
        columns=ordered_labels,
    )
    result["calm"] = calm_days_per_sector

    if not directional.empty:
        directional["direction"] = directional["directionStr"].map(COMPASS_LABEL_TO_DEG)
        directional["bin"] = pd.cut(
            directional["speed"],
            bins=non_calm_bins,
            labels=non_calm_labels,
            right=True,
        )
        counts = (
            directional.groupby(["direction", "bin"], observed=False)
            .size()
            .unstack(fill_value=0)
        )
        for col in non_calm_labels:
            if col in counts.columns:
                aligned = counts[col].reindex(COMPASS_16_DEGREES, fill_value=0)
                result[col] = aligned.to_numpy(dtype=float) / records_per_day

    # Drop trailing >12 Bft column if empty to keep legend clean
    if result[ordered_labels[-1]].sum() == 0.0:
        result = result.drop(columns=[ordered_labels[-1]])

    return result


def _format_date_span(
    start: pd.Timestamp,
    end: pd.Timestamp,
    date_format: str,
) -> str:
    return f"{start.strftime(date_format)} – {end.strftime(date_format)}"


def _compute_seastate_durations(
    df_weather: pd.DataFrame,
    records_per_day: float,
) -> pd.DataFrame:
    df_ss = df_weather[["date", "seaState"]].dropna()
    if df_ss.empty:
        return pd.DataFrame(columns=["seaState", "date", "Duration"])
    grouped = df_ss.groupby("seaState")["date"].count().reset_index()
    grouped["Duration"] = grouped["date"] / records_per_day
    return grouped


def _configure_compass_polar_axes(
    ax: PolarAxes,
    *,
    title: str,
    subtitle: str,
) -> None:
    ax.set_theta_direction(-1)
    ax.set_theta_zero_location("N")
    ax.set_xticks(
        np.linspace(0.0, 2.0 * np.pi, num=_COMPASS_SECTOR_COUNT, endpoint=False)
    )
    ax.set_xticklabels(list(COMPASS_16_LABELS), fontsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax.grid(
        visible=True, color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.8
    )
    ax.set_facecolor(FACECOLOR_DEFAULT)
    ax.set_rlabel_position(ax.get_rlabel_position() + 10)
    ax.set_title(f"{title}\n{subtitle}\n", fontsize=12, weight="bold")


def _make_polar_bar_figure(
    directions_deg: np.ndarray,
    values: np.ndarray,
    *,
    title: str,
    subtitle: str,
    color: str,
) -> Figure:
    fig, ax_raw = plt.subplots(figsize=(8.0, 8.0), subplot_kw={"polar": True})
    ax = cast(PolarAxes, ax_raw)

    theta = np.deg2rad(directions_deg)
    bar_width = (2.0 * np.pi / float(_COMPASS_SECTOR_COUNT)) * 0.78
    ax.bar(theta, values, width=bar_width, bottom=0.0, alpha=0.72, color=color)

    _configure_compass_polar_axes(ax, title=title, subtitle=subtitle)
    fig.tight_layout()
    return fig


def _make_wind_force_shares_figure(
    wind_force_df: pd.DataFrame,
    *,
    title: str,
    subtitle: str,
    palette_name: str,
) -> Figure:
    cmap = matplotlib.colormaps.get_cmap(palette_name)
    n_cols = len(wind_force_df.columns)
    colors = cmap(np.linspace(0.1, 0.92, max(1, n_cols)))

    theta = np.deg2rad(wind_force_df.index.to_numpy(dtype=float))
    bar_width = 2.0 * np.pi / float(_COMPASS_SECTOR_COUNT)

    fig, ax_raw = plt.subplots(figsize=(8.5, 8.0), subplot_kw={"polar": True})
    ax = cast(PolarAxes, ax_raw)

    bottom = np.zeros(len(wind_force_df), dtype=float)
    for idx, col in enumerate(wind_force_df.columns):
        vals = wind_force_df[col].to_numpy(dtype=float)
        ax.bar(
            theta,
            vals,
            width=bar_width,
            bottom=bottom,
            color=colors[idx],
            edgecolor="white",
            linewidth=0.4,
            alpha=0.85,
            label=str(col),
        )
        bottom = bottom + vals

    _configure_compass_polar_axes(ax, title=title, subtitle=subtitle)
    max_total = float(bottom.max()) if bottom.size > 0 else 1.0
    ax.set_ylim(0.0, max(0.1, max_total * 1.12))
    ax.legend(loc="upper right", bbox_to_anchor=(1.22, 1.08), fontsize=8, frameon=True)
    fig.tight_layout()
    return fig


def _make_seastate_figure(
    df_weather: pd.DataFrame,
    *,
    records_per_day: float,
    date_format: str,
    bar_color: str,
) -> Figure | None:
    df_ss = df_weather[["date", "seaState"]].dropna()
    if df_ss.empty:
        return None

    grouped = _compute_seastate_durations(df_ss, records_per_day)
    date_span = _format_date_span(df_ss["date"].min(), df_ss["date"].max(), date_format)

    fig, ax = plt.subplots(figsize=(8.5, 5.5))
    bars = ax.bar(
        grouped["seaState"].astype(str),
        grouped["Duration"].to_numpy(dtype=float),
        color=bar_color,
        alpha=0.9,
    )
    ax.grid(
        visible=True,
        axis="y",
        color=GRID_COLOR,
        linestyle="dashed",
        linewidth=0.5,
        alpha=0.8,
    )
    ax.set_facecolor(FACECOLOR_DEFAULT)
    ax.margins(y=0.2)
    for bar in bars:
        height = bar.get_height()
        ax.annotate(
            f"{height:.1f}",
            (bar.get_x() + bar.get_width() / 2.0, height),
            ha="center",
            va="bottom",
            fontsize=8,
            xytext=(0, 4),
            textcoords="offset points",
        )
    ax.set_xlabel("Sea State (Douglas)", fontsize=9)
    ax.set_ylabel("Duration (Days)", fontsize=9)
    ax.set_title(f"Sea State Distribution\n{date_span}", fontsize=12, weight="bold")
    fig.tight_layout()
    return fig


def _make_temp_pressure_figure(
    df_weather: pd.DataFrame,
    *,
    date_format: str,
) -> Figure | None:
    df_temp = df_weather[["date", "temperature"]].dropna().set_index("date")
    df_pres = df_weather[["date", "airPressure"]].dropna().set_index("date")
    if df_temp.empty and df_pres.empty:
        return None

    fig, ax = plt.subplots(figsize=(10.0, 5.2))
    handles: list[Artist] = []
    labels: list[str] = []

    if not df_temp.empty:
        daily = pd.DataFrame(
            {
                "min": df_temp["temperature"].resample("D").min(),
                "mean": df_temp["temperature"].resample("D").mean(),
                "max": df_temp["temperature"].resample("D").max(),
            }
        ).dropna(how="all")
        (l1,) = ax.plot(
            daily.index, daily["min"], color="#2563eb", lw=1.4, label="Min Temp (°C)"
        )
        (l2,) = ax.plot(
            daily.index, daily["mean"], color="#16a34a", lw=1.6, label="Mean Temp (°C)"
        )
        (l3,) = ax.plot(
            daily.index, daily["max"], color="#dc2626", lw=1.4, label="Max Temp (°C)"
        )
        handles.extend([l1, l2, l3])
        labels.extend(["Min Temp (°C)", "Mean Temp (°C)", "Max Temp (°C)"])
        t_min = float(df_temp["temperature"].min())
        t_max = float(df_temp["temperature"].max())
        ax.set_ylim(t_min - _AXIS_PADDING_DEFAULT, t_max + _AXIS_PADDING_DEFAULT)
        ax.set_ylabel("Air Temperature (°C)", fontsize=9)
        date_span = _format_date_span(
            df_temp.index.min(), df_temp.index.max(), date_format
        )
    else:
        date_span = _format_date_span(
            df_pres.index.min(), df_pres.index.max(), date_format
        )

    if not df_pres.empty:
        pres_12h = df_pres["airPressure"].resample("12h").mean().dropna()
        ax2 = ax.twinx() if not df_temp.empty else ax
        (lp,) = ax2.plot(
            pres_12h.index,
            pres_12h.to_numpy(dtype=float),
            color="#7e22ce",
            lw=1.5,
            label="Air Pressure (hPa)",
        )
        handles.append(lp)
        labels.append("Air Pressure (hPa)")
        ax2.set_ylabel("Air Pressure (hPa)", fontsize=9, color="#7e22ce")
        p_min = float(pres_12h.min())
        p_max = float(pres_12h.max())
        ax2.set_ylim(p_min - _AXIS_PADDING_DEFAULT, p_max + _AXIS_PADDING_DEFAULT)

    ax.set_xlabel("Date", fontsize=9)
    ax.xaxis.set_major_formatter(DateFormatter("%d-%m"))
    ax.xaxis.set_minor_locator(DayLocator(interval=1))
    ax.grid(
        visible=True, color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.8
    )
    ax.set_facecolor(FACECOLOR_DEFAULT)
    ax.legend(
        handles, labels, loc="upper center", ncol=len(labels), fontsize=8, frameon=True
    )
    ax.set_title(
        f"Air Temperature and Pressure\n{date_span}", fontsize=12, weight="bold"
    )
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def _make_wind_speed_kn_figure(
    df_weather: pd.DataFrame,
    *,
    date_format: str,
) -> Figure | None:
    df_kn = df_weather[["date", "speed_kn"]].dropna()
    if df_kn.empty:
        return None

    fig, ax = plt.subplots(figsize=(10.0, 5.0))
    ax.plot(
        df_kn["date"],
        df_kn["speed_kn"].to_numpy(dtype=float),
        color=COLOR_SV,
        lw=1.5,
        label="Wind Speed (kn)",
    )
    ax.set_xlabel("Date", fontsize=9)
    ax.set_ylabel("Wind Speed (kn)", fontsize=9)
    max_kn = float(df_kn["speed_kn"].max())
    # Clamp lower limit at 0.0 (never negative wind speed)
    ax.set_ylim(0.0, max(5.0, max_kn * 1.15))
    ax.xaxis.set_major_formatter(DateFormatter("%d-%m"))
    ax.xaxis.set_minor_locator(DayLocator(interval=1))
    ax.grid(
        visible=True, color=GRID_COLOR, linestyle="dashed", linewidth=0.5, alpha=0.8
    )
    ax.set_facecolor(FACECOLOR_DEFAULT)
    ax.legend(loc="upper right", fontsize=8)
    date_span = _format_date_span(df_kn["date"].min(), df_kn["date"].max(), date_format)
    ax.set_title(f"Wind Speed (kn)\n{date_span}", fontsize=12, weight="bold")
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def _add_weather_plotly_traces(
    fig: go.Figure,
    df_weather: pd.DataFrame,
    wind_force_df: pd.DataFrame,
    config: WeatherPlotsConfig,
) -> None:
    # 1. Stacked polar wind force shares
    theta_labels = list(COMPASS_16_LABELS)
    for col in wind_force_df.columns:
        fig.add_trace(
            go.Barpolar(
                r=wind_force_df[col].to_numpy(dtype=float),
                theta=theta_labels,
                name=str(col),
            ),
            row=1,
            col=1,
        )

    # 2. Sea state distribution
    records_per_day = _HOURS_PER_DAY / config.recording_interval_hours
    ss_grouped = _compute_seastate_durations(df_weather, records_per_day)
    if not ss_grouped.empty:
        fig.add_trace(
            go.Bar(
                x=ss_grouped["seaState"].astype(str),
                y=ss_grouped["Duration"],
                name="Sea State (Days)",
                marker_color=config.bar_color,
            ),
            row=1,
            col=2,
        )

    # 3. Wind speed (kn)
    df_kn = df_weather[["date", "speed_kn"]].dropna()
    if not df_kn.empty:
        fig.add_trace(
            go.Scatter(
                x=df_kn["date"],
                y=df_kn["speed_kn"],
                mode="lines",
                name="Wind Speed (kn)",
                line={"color": COLOR_SV, "width": 1.6},
            ),
            row=2,
            col=1,
        )

    # 4. Temperature & Air Pressure (dual y-axis)
    df_temp = df_weather[["date", "temperature"]].dropna()
    if not df_temp.empty:
        fig.add_trace(
            go.Scatter(
                x=df_temp["date"],
                y=df_temp["temperature"],
                mode="lines",
                name="Air Temp (°C)",
                line={"color": COLOR_TEMP, "width": 1.6},
            ),
            row=2,
            col=2,
            secondary_y=False,
        )
    df_pres = df_weather[["date", "airPressure"]].dropna()
    if not df_pres.empty:
        fig.add_trace(
            go.Scatter(
                x=df_pres["date"],
                y=df_pres["airPressure"],
                mode="lines",
                name="Air Pressure (hPa)",
                line={"color": "#7e22ce", "width": 1.5},
            ),
            row=2,
            col=2,
            secondary_y=True,
        )


def _project_client_parts(config: WeatherPlotsConfig) -> list[str]:
    parts: list[str] = []
    if config.project_name.strip():
        parts.append(f"Project: {config.project_name.strip()}")
    if config.client_name.strip():
        parts.append(f"Client: {config.client_name.strip()}")
    return parts


def make_weather_plotly_figure(
    df_weather: pd.DataFrame,
    wind_force_df: pd.DataFrame,
    stats: WeatherSummaryStats,
    config: WeatherPlotsConfig,
) -> go.Figure:
    """Build an interactive multi-panel Plotly HTML weather dashboard."""
    fig = make_subplots(
        rows=2,
        cols=2,
        specs=[
            [{"type": "polar"}, {"type": "xy"}],
            [{"type": "xy"}, {"type": "xy", "secondary_y": True}],
        ],
        vertical_spacing=0.14,
        horizontal_spacing=0.10,
        subplot_titles=(
            "Wind Force Shares (Days by Direction)",
            "Sea State Distribution (Days)",
            "Wind Speed (kn)",
            "Air Temperature (°C) & Pressure (hPa)",
        ),
    )

    _add_weather_plotly_traces(fig, df_weather, wind_force_df, config)

    subtitle_parts = [f"Vessel: {config.vessel}", *_project_client_parts(config)]
    subtitle_parts.extend(
        [
            _format_date_span(stats.date_min, stats.date_max, config.date_format),
            f"{stats.total_records} records ({stats.total_days:.1f} days)",
            f"Calm: {stats.calm_records}",
            f"VAR: {stats.var_records}",
        ]
    )
    subtitle = " | ".join(subtitle_parts)
    fig.update_polars(
        angularaxis={"direction": "clockwise", "rotation": 90},
        radialaxis={"title": "Days"},
    )
    fig.update_xaxes(title_text="Sea State (Douglas)", row=1, col=2)
    fig.update_yaxes(title_text="Days", row=1, col=2)
    fig.update_yaxes(title_text="Wind Speed (kn)", rangemode="tozero", row=2, col=1)
    fig.update_yaxes(title_text="Temperature (°C)", row=2, col=2, secondary_y=False)
    fig.update_yaxes(title_text="Air Pressure (hPa)", row=2, col=2, secondary_y=True)
    fig.update_layout(
        title={
            "text": (
                f"<b>Weather Report</b><br><sup>{escape_plotly_html(subtitle)}</sup>"
            ),
            "x": 0.5,
            "y": 0.98,
            "yref": "container",
        },
        template="plotly_white",
        height=980,
        margin={"t": 110, "b": 60, "l": 60, "r": 40},
        barmode="stack",
    )
    return fig


def _compute_weather_summary_stats(
    df: pd.DataFrame,
    df_dir: pd.DataFrame,
    records_per_day: float,
) -> WeatherSummaryStats:
    calm_count = int((df["speed"].dropna() == 0).sum())
    var_count = int((df["directionStr"] == "VAR").sum())

    return WeatherSummaryStats(
        total_records=int(len(df)),
        directional_wind_records=int(len(df_dir)),
        calm_records=calm_count,
        var_records=var_count,
        total_days=len(df) / records_per_day,
        date_min=pd.Timestamp(df["date"].min()),
        date_max=pd.Timestamp(df["date"].max()),
        max_wind_bft=(float(df["speed"].max()) if df["speed"].notna().any() else None),
        max_wind_kn=(
            float(df["speed_kn"].max()) if df["speed_kn"].notna().any() else None
        ),
        mean_temp_c=(
            float(df["temperature"].mean()) if df["temperature"].notna().any() else None
        ),
        mean_pressure_hpa=(
            float(df["airPressure"].mean()) if df["airPressure"].notna().any() else None
        ),
    )


def _build_weather_matplotlib_figures(
    df: pd.DataFrame,
    df_dir: pd.DataFrame,
    wind_force_df: pd.DataFrame,
    *,
    records_per_day: float,
    date_span: str,
    config: WeatherPlotsConfig,
    log: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[tuple[str, Figure]]:
    figures: list[tuple[str, Figure]] = []
    try:
        if not df_dir.empty and df_dir["speed"].notna().any():
            avg_by_dir = df_dir.groupby("direction")["speed"].mean().dropna()
            max_by_dir = df_dir.groupby("direction")["speed"].max().dropna()
            dur_by_dir = df_dir.groupby("direction")["date"].count() / records_per_day

            check_cancelled(cancel_event)
            figures.append(
                (
                    "AverageWindSpeed",
                    _make_polar_bar_figure(
                        avg_by_dir.index.to_numpy(dtype=float),
                        avg_by_dir.to_numpy(dtype=float),
                        title=f"Average Wind Speed ({config.units})",
                        subtitle=date_span,
                        color=config.rose_color,
                    ),
                )
            )
            check_cancelled(cancel_event)
            figures.append(
                (
                    "MaximumWindSpeed",
                    _make_polar_bar_figure(
                        max_by_dir.index.to_numpy(dtype=float),
                        max_by_dir.to_numpy(dtype=float),
                        title=f"Maximum Wind Speed ({config.units})",
                        subtitle=date_span,
                        color=config.rose_color,
                    ),
                )
            )
            check_cancelled(cancel_event)
            figures.append(
                (
                    "WindDirectionsDurations",
                    _make_polar_bar_figure(
                        dur_by_dir.index.to_numpy(dtype=float),
                        dur_by_dir.to_numpy(dtype=float),
                        title="Wind Directions and Durations (days)",
                        subtitle=date_span,
                        color=config.rose_color,
                    ),
                )
            )
            check_cancelled(cancel_event)
            figures.append(
                (
                    "WindForceShares",
                    _make_wind_force_shares_figure(
                        wind_force_df,
                        title="Wind Force Shares at Total Duration (days)",
                        subtitle=date_span,
                        palette_name=config.palette,
                    ),
                )
            )
        else:
            emit_log(
                log,
                "warning",
                "No directional wind speed records found for wind roses.",
            )

        check_cancelled(cancel_event)
        ss_fig = _make_seastate_figure(
            df,
            records_per_day=records_per_day,
            date_format=config.date_format,
            bar_color=config.bar_color,
        )
        if ss_fig is not None:
            figures.append(("SeaStateDistribution", ss_fig))
        else:
            emit_log(
                log, "warning", "No sea state records found; skipping Sea State plot."
            )

        check_cancelled(cancel_event)
        tp_fig = _make_temp_pressure_figure(df, date_format=config.date_format)
        if tp_fig is not None:
            figures.append(("AirTemperatureAndPressure", tp_fig))
        else:
            emit_log(
                log, "warning", "No temperature/pressure records found; skipping plot."
            )

        check_cancelled(cancel_event)
        kn_fig = _make_wind_speed_kn_figure(df, date_format=config.date_format)
        if kn_fig is not None:
            figures.append(("WindSpeedKn", kn_fig))
        else:
            emit_log(log, "warning", "No wind speed (kn) records found; skipping plot.")

        if not figures:
            raise ValueError("No valid weather data columns available to plot.")
    except BaseException:
        for _slug, fig in figures:
            plt.close(fig)
        raise
    return figures


def _save_weather_matplotlib_outputs(
    figures: list[tuple[str, Figure]],
    out_dir: Path,
    *,
    timestamp: str,
    seg_prefix: str,
    config: WeatherPlotsConfig,
    log: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[Path | None, list[Path]]:
    pdf_path: Path | None = None
    png_paths: list[Path] = []
    pdf_metadata = build_pdf_metadata(
        vessel=config.vessel,
        title="Weather Report",
        created=datetime.now(),
    )
    subject_parts = _project_client_parts(config)
    if subject_parts:
        pdf_metadata["Subject"] = " | ".join(subject_parts)

    try:
        check_cancelled(cancel_event)
        if config.save_pdf:
            pdf_path = out_dir / f"{timestamp}_{seg_prefix}_Weather_Report.pdf"
            with PdfPages(pdf_path, metadata=pdf_metadata) as pp:
                for _slug, fig in figures:
                    check_cancelled(cancel_event)
                    pp.savefig(fig, dpi=config.dpi, bbox_inches="tight")
            emit_log(log, "success", f"Saved combined Weather PDF: {pdf_path}")

        if config.save_png:
            check_cancelled(cancel_event)
            stem_clean = config.excel_path.stem.replace(" ", "_")
            for slug, fig in figures:
                check_cancelled(cancel_event)
                png_path = out_dir / f"{seg_prefix}-{stem_clean}-{slug}.png"
                fig.savefig(png_path, format="png", dpi=config.dpi, bbox_inches="tight")
                png_paths.append(png_path)
            emit_log(log, "info", f"Saved {len(png_paths)} PNG plot(s).")
    finally:
        for _slug, fig in figures:
            plt.close(fig)

    return pdf_path, png_paths


def run_weather_plots(
    config: WeatherPlotsConfig,
    *,
    log: LogCallback | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> WeatherPlotsResult:
    """Read a BOL-Weather `.xlsx` sheet and generate PDF, PNGs, CSV summary, and interactive HTML."""
    check_cancelled(cancel_event)

    if config.recording_interval_hours <= 0:
        raise ValueError("Recording interval must be greater than 0 hours.")

    out_dir = Path(config.output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    df = read_bol_weather_excel(
        config.excel_path,
        sheet_name=config.sheet_name,
        segment=config.segment,
        start_date=config.start_date,
        end_date=config.end_date,
        log=log,
    )
    if progress:
        progress(20)
    check_cancelled(cancel_event)

    records_per_day = _HOURS_PER_DAY / config.recording_interval_hours

    df_dir = df[
        df["directionStr"].isin(COMPASS_LABEL_TO_DEG) & (df["speed"] > 0)
    ].copy()
    df_dir["direction"] = df_dir["directionStr"].map(COMPASS_LABEL_TO_DEG)

    stats = _compute_weather_summary_stats(df, df_dir, records_per_day)
    emit_log(
        log,
        "info",
        f"Summary: {stats.total_records} records ({stats.total_days:.1f} days) | "
        f"Directional: {stats.directional_wind_records} | Calm (0 Bft): {stats.calm_records} | "
        f"VAR: {stats.var_records}",
    )

    wind_force_df = compute_wind_force_shares(
        df,
        recording_interval_hours=config.recording_interval_hours,
        units=config.units,
    )
    if progress:
        progress(35)
    check_cancelled(cancel_event)

    date_span = _format_date_span(stats.date_min, stats.date_max, config.date_format)
    seg_prefix = (
        "All_Segments"
        if not config.segment.strip()
        else "".join(config.segment.upper().split())
    )
    timestamp = make_timestamp_prefix()

    figures = _build_weather_matplotlib_figures(
        df,
        df_dir,
        wind_force_df,
        records_per_day=records_per_day,
        date_span=date_span,
        config=config,
        log=log,
        cancel_event=cancel_event,
    )

    if progress:
        progress(65)

    pdf_path, png_paths = _save_weather_matplotlib_outputs(
        figures,
        out_dir,
        timestamp=timestamp,
        seg_prefix=seg_prefix,
        config=config,
        log=log,
        cancel_event=cancel_event,
    )

    if progress:
        progress(85)

    check_cancelled(cancel_event)
    csv_path: Path | None = None
    if config.save_csv:
        csv_path = out_dir / f"{timestamp}_{seg_prefix}_Wind_Force_Shares.csv"
        export_df = wind_force_df.copy()
        export_df.insert(0, "Compass", list(COMPASS_16_LABELS))
        export_df.to_csv(csv_path, index=True, float_format="%.4f")
        emit_log(log, "success", f"Saved Wind Force Shares CSV: {csv_path}")

    check_cancelled(cancel_event)
    html_path: Path | None = None
    if config.save_html:
        html_path = out_dir / f"{timestamp}_{seg_prefix}_Weather_Report.html"
        include_js: bool | str = True if config.offline_html else "cdn"
        html_fig = make_weather_plotly_figure(df, wind_force_df, stats, config)
        html_fig.write_html(str(html_path), include_plotlyjs=include_js)
        emit_log(log, "success", f"Saved interactive Weather HTML: {html_path}")

    if progress:
        progress(100)

    return WeatherPlotsResult(
        output_folder=out_dir,
        stats=stats,
        wind_force_table=wind_force_df,
        pdf_file=pdf_path,
        png_files=png_paths,
        csv_file=csv_path,
        html_file=html_path,
    )
