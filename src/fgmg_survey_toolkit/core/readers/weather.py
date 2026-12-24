"""Pure-Python Excel reader (openpyxl) for Fugro BOL-Weather workbooks (.xlsx)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile

import pandas as pd

from fgmg_survey_toolkit.core.models import LogCallback, emit_log

COMPASS_16_LABELS: tuple[str, ...] = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)

COMPASS_16_DEGREES: tuple[float, ...] = tuple(i * 22.5 for i in range(16))
COMPASS_LABEL_TO_DEG: dict[str, float] = dict(
    zip(COMPASS_16_LABELS, COMPASS_16_DEGREES, strict=True)
)

# Default BOL-Weather column positions (0-based) and canonical names
BOL_DEFAULT_COLUMNS: tuple[int, ...] = (0, 5, 6, 7, 8, 9, 14, 15)
BOL_COLUMN_NAMES: tuple[str, ...] = (
    "date",
    "segment",
    "directionStr",
    "speed",
    "speed_kn",
    "seaState",
    "airPressure",
    "temperature",
)


def _normalize_date_bound(
    raw: str | datetime | None, *, end_of_day: bool = False
) -> pd.Timestamp | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    ts = pd.Timestamp(raw)
    if pd.isna(ts):
        raise ValueError(f"Invalid date bound: {raw!r}")
    if end_of_day and ts.hour == 0 and ts.minute == 0 and ts.second == 0:
        ts = ts + pd.Timedelta(hours=23, minutes=59, seconds=59)
    return ts


def _load_bol_sheet(
    file_path: Path,
    *,
    sheet_name: str,
    skip_rows: int,
    log: LogCallback | None,
) -> pd.DataFrame:
    if not file_path.is_file():
        raise FileNotFoundError(f"BOL Excel file not found: {file_path}")
    if file_path.suffix.lower() != ".xlsx":
        raise ValueError(
            f"Unsupported Excel format '{file_path.suffix}'. "
            "Weather Plots requires modern '.xlsx' workbooks (openpyxl)."
        )

    emit_log(
        log,
        "info",
        f"Reading Excel workbook: {file_path.name} (sheet='{sheet_name}')",
    )

    try:
        df = pd.read_excel(
            file_path,
            sheet_name=sheet_name,
            usecols=list(BOL_DEFAULT_COLUMNS),
            names=list(BOL_COLUMN_NAMES),
            skiprows=skip_rows,
            header=None,
            engine="openpyxl",
        )
    except BadZipFile as exc:
        raise ValueError(
            f"'{file_path.name}' is not a valid .xlsx workbook (corrupted, password-protected, or legacy .xls)."
        ) from exc
    except ValueError as exc:
        raise ValueError(
            f"Could not read sheet '{sheet_name}' from '{file_path.name}': {exc}"
        ) from exc

    if df.empty:
        raise ValueError(
            f"No rows found in sheet '{sheet_name}' of '{file_path.name}'."
        )
    return df


def _clean_and_filter_weather(
    df: pd.DataFrame,
    *,
    filename: str,
    segment: str,
    start_date: str | datetime | None,
    end_date: str | datetime | None,
    log: LogCallback | None,
) -> pd.DataFrame:
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    if df.empty:
        raise ValueError(f"No valid dates could be parsed from '{filename}'.")

    # Normalize string columns without deprecated applymap
    for str_col in ("segment", "directionStr"):
        df[str_col] = (
            df[str_col]
            .where(df[str_col].notna(), "")
            .astype(str)
            .str.strip()
            .str.upper()
            .str.replace(r"\s+", "", regex=True)
        )

    # Convert numeric columns cleanly preserving floats
    for num_col in ("speed", "speed_kn", "seaState", "airPressure", "temperature"):
        df[num_col] = pd.to_numeric(df[num_col], errors="coerce")

    start_ts = _normalize_date_bound(start_date, end_of_day=False)
    end_ts = _normalize_date_bound(end_date, end_of_day=True)
    if start_ts is not None and end_ts is not None and start_ts > end_ts:
        raise ValueError(
            f"Start date ({start_ts.date()}) cannot be after end date ({end_ts.date()})."
        )
    if start_ts is not None:
        df = df[df["date"] >= start_ts]
    if end_ts is not None:
        df = df[df["date"] <= end_ts]
    if df.empty:
        raise ValueError("No weather records remain within the specified date range.")

    seg_clean = "".join(segment.upper().split())
    if seg_clean:
        emit_log(log, "info", f"Filtering weather data to segment: {seg_clean}")
        df = df[df["segment"] == seg_clean]
        if df.empty:
            raise ValueError(
                f"No weather records found for segment '{seg_clean}' in '{filename}'."
            )
    else:
        emit_log(log, "info", "Processing all segments.")

    return df.reset_index(drop=True)


def read_bol_weather_excel(
    path: Path,
    *,
    sheet_name: str = "BOL-Weather",
    skip_rows: int = 4,
    segment: str = "",
    start_date: str | datetime | None = None,
    end_date: str | datetime | None = None,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read and clean a Fugro BOL-Weather `.xlsx` sheet using openpyxl.

    Fixes legacy issues:
    - Parses timestamps before inclusive date-range filtering (handles arbitrary minutes/seconds
      and single-ended start or end bounds).
    - Uses ``pd.to_numeric(..., errors="coerce")`` so float precision is preserved and blank
      cells do not turn entire columns into object strings.
    - Avoids deprecated ``DataFrame.applymap`` and ``sys.exit``.
    """
    file_path = Path(path)
    df = _load_bol_sheet(
        file_path,
        sheet_name=sheet_name,
        skip_rows=skip_rows,
        log=log,
    )
    df = _clean_and_filter_weather(
        df,
        filename=file_path.name,
        segment=segment,
        start_date=start_date,
        end_date=end_date,
        log=log,
    )
    emit_log(
        log,
        "info",
        f"Loaded {len(df)} weather record(s) "
        f"({df['date'].min():%Y-%m-%d} to {df['date'].max():%Y-%m-%d}).",
    )
    return df
