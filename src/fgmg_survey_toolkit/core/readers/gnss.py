"""Pure-Python GNSS position & heading readers: NRCAN (.pos), Inertial Explorer, POS MV, and Qinsy CSV."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd

from fgmg_survey_toolkit.core.geodesy import (
    dms_to_decimal_degrees,
    meridian_convergence_array,
)
from fgmg_survey_toolkit.core.models import LogCallback
from fgmg_survey_toolkit.core.timeseries import calculate_sampling_frequency

_IE_DATA_ROW_RE = re.compile(r"^\s*\d{4}/\d{2}/\d{2}\s+\d+(?:\.\d+)?")


def _emit(log: LogCallback | None, level: str, message: str) -> None:
    if log is not None:
        log(level, message)


def _attach_meridian_convergence(
    df: pd.DataFrame,
    *,
    role: str,
    utm_zone: int | None = None,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    lat_col = f"Lat_{role}"
    lon_col = f"Lon_{role}"
    if lat_col not in df.columns or lon_col not in df.columns or df.empty:
        return df

    conv, epsg, zone = meridian_convergence_array(
        df[lat_col].to_numpy(dtype=float),
        df[lon_col].to_numpy(dtype=float),
        utm_zone=utm_zone,
    )
    df[f"UTMZONE_{role}"] = zone
    df[f"MERIDIAN_CONVERGENCE_{role}"] = conv
    mean_lat = float(np.nanmean(df[lat_col].to_numpy(dtype=float)))
    mean_lon = float(np.nanmean(df[lon_col].to_numpy(dtype=float)))
    mean_conv = float(np.nanmean(conv))
    _emit(
        log,
        "info",
        f"Meridian convergence ({role}): {mean_conv:.4f}° "
        f"(EPSG:{epsg}, Zone {zone}, Lat {mean_lat:.5f}, Lon {mean_lon:.5f})",
    )
    return df


def read_nrcan_pos(
    path: Path,
    *,
    role: str = "Reference",
    include_geo: bool = False,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read an NRCAN CSRS-PPP `.pos` file into Datetime + signed UTM Easting/Northing."""
    header_idx: int | None = None
    col_names: list[str] = []

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            if "DIR FRAME" in line:
                header_idx = idx
                col_names = re.split(r"\s+", line.strip())
                break

    if header_idx is None:
        raise ValueError(f"NRCAN '.pos' header ('DIR FRAME') not found in: {path.name}")

    df_raw = pd.read_csv(
        path,
        skiprows=header_idx + 1,
        header=None,
        sep=r"\s+",
        engine="python",
        dtype=str,
    )
    if df_raw.shape[1] != len(col_names):
        raise ValueError(
            f"POS file {path.name} has {df_raw.shape[1]} columns, "
            f"expected {len(col_names)} from header."
        )
    df_raw.columns = col_names

    required = {"YEAR-MM-DD", "HR:MN:SS.SS", "UTM_EASTING", "UTM_NORTHING"}
    missing = required - set(df_raw.columns)
    if missing:
        raise ValueError(
            f"POS file {path.name} is missing required columns: {', '.join(sorted(missing))}"
        )

    out = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(
                df_raw["YEAR-MM-DD"].astype(str)
                + " "
                + df_raw["HR:MN:SS.SS"].astype(str),
                errors="coerce",
            ),
            f"UTM_EASTING_{role}": pd.to_numeric(
                df_raw["UTM_EASTING"], errors="coerce"
            ),
            f"UTM_NORTHING_{role}": pd.to_numeric(
                df_raw["UTM_NORTHING"], errors="coerce"
            ),
        }
    )

    utm_zone_hint: int | None = None
    if include_geo and {
        "LATDD",
        "LATMN",
        "LATSS",
        "LONDD",
        "LONMN",
        "LONSS",
    }.issubset(df_raw.columns):
        # Preserve '-0' sign by inspecting string prefix before float conversion
        lat_deg_raw = df_raw["LATDD"].astype(str).str.strip()
        lon_deg_raw = df_raw["LONDD"].astype(str).str.strip()
        lat_deg = pd.to_numeric(lat_deg_raw, errors="coerce").to_numpy(dtype=float)
        lon_deg = pd.to_numeric(lon_deg_raw, errors="coerce").to_numpy(dtype=float)
        lat_deg = np.where(lat_deg_raw.str.startswith("-"), -np.abs(lat_deg), lat_deg)
        lon_deg = np.where(lon_deg_raw.str.startswith("-"), -np.abs(lon_deg), lon_deg)

        out[f"Lat_{role}"] = dms_to_decimal_degrees(
            lat_deg,
            pd.to_numeric(df_raw["LATMN"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df_raw["LATSS"], errors="coerce").to_numpy(dtype=float),
        )
        out[f"Lon_{role}"] = dms_to_decimal_degrees(
            lon_deg,
            pd.to_numeric(df_raw["LONMN"], errors="coerce").to_numpy(dtype=float),
            pd.to_numeric(df_raw["LONSS"], errors="coerce").to_numpy(dtype=float),
        )
        if "UTMZONE" in df_raw.columns:
            zones = pd.to_numeric(df_raw["UTMZONE"], errors="coerce").dropna()
            if not zones.empty:
                utm_zone_hint = int(zones.iloc[0])

    drop_cols = ["Datetime", f"UTM_EASTING_{role}", f"UTM_NORTHING_{role}"]
    if include_geo and f"Lat_{role}" in out.columns:
        drop_cols.extend([f"Lat_{role}", f"Lon_{role}"])
    out = out.dropna(subset=drop_cols).reset_index(drop=True)
    if out.empty:
        raise ValueError(f"No valid epochs found in POS file: {path.name}")

    if include_geo:
        out = _attach_meridian_convergence(
            out, role=role, utm_zone=utm_zone_hint, log=log
        )

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=path.name
    )
    _emit(
        log,
        "info",
        f"Loaded NRCAN POS ({role}): {path.name} "
        f"({freq.sample_count} epochs, {freq.frequency_hz:.2f} Hz)",
    )
    return out


def read_ie_epochs_txt(
    path: Path,
    *,
    role: str = "Reference",
    include_geo: bool = False,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read an Inertial Explorer PPP epochs `.txt` file."""
    data_start: int | None = None
    utm_zone_hint: int | None = None
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            if "UTM Zone:" in line:
                try:
                    utm_zone_hint = int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
            if _IE_DATA_ROW_RE.match(line):
                data_start = idx
                break

    if data_start is None:
        raise ValueError(f"No Inertial Explorer data rows found in: {path.name}")

    df_raw = pd.read_csv(
        path,
        skiprows=data_start,
        sep=r"\s+",
        header=None,
        engine="python",
    )
    if df_raw.shape[1] < 6:
        raise ValueError(
            f"Inertial Explorer file {path.name} has {df_raw.shape[1]} columns; expected >= 6."
        )

    base_date = pd.to_datetime(df_raw.iloc[:, 0], format="%Y/%m/%d", errors="coerce")
    time_seconds = pd.to_numeric(df_raw.iloc[:, 1], errors="coerce")
    datetimes = base_date + pd.to_timedelta(time_seconds, unit="s")

    out = pd.DataFrame(
        {
            "Datetime": datetimes,
            f"UTM_EASTING_{role}": pd.to_numeric(df_raw.iloc[:, 4], errors="coerce"),
            f"UTM_NORTHING_{role}": pd.to_numeric(df_raw.iloc[:, 5], errors="coerce"),
        }
    )
    if include_geo:
        out[f"Lat_{role}"] = pd.to_numeric(df_raw.iloc[:, 2], errors="coerce")
        out[f"Lon_{role}"] = pd.to_numeric(df_raw.iloc[:, 3], errors="coerce")

    drop_cols = ["Datetime", f"UTM_EASTING_{role}", f"UTM_NORTHING_{role}"]
    if include_geo:
        drop_cols.extend([f"Lat_{role}", f"Lon_{role}"])
    out = out.dropna(subset=drop_cols).reset_index(drop=True)
    if out.empty:
        raise ValueError(
            f"No valid epochs found in Inertial Explorer file: {path.name}"
        )

    if include_geo:
        out = _attach_meridian_convergence(
            out, role=role, utm_zone=utm_zone_hint, log=log
        )

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=path.name
    )
    _emit(
        log,
        "info",
        f"Loaded Inertial Explorer TXT ({role}): {path.name} "
        f"({freq.sample_count} epochs, {freq.frequency_hz:.2f} Hz)",
    )
    return out


def read_posmv_txt(
    path: Path,
    *,
    role: str = "Observed",
    include_geo: bool = False,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a tab-separated POS MV export `.txt` file."""
    df_raw = pd.read_csv(path, sep="\t", index_col=False)
    required = {"UTCTime", "Easting", "Northing"}
    missing = required - set(df_raw.columns)
    if missing:
        raise ValueError(
            f"POS MV file {path.name} is missing columns: {', '.join(sorted(missing))}"
        )

    out = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(df_raw["UTCTime"], errors="coerce"),
            f"UTM_EASTING_{role}": pd.to_numeric(df_raw["Easting"], errors="coerce"),
            f"UTM_NORTHING_{role}": pd.to_numeric(df_raw["Northing"], errors="coerce"),
        }
    )
    if include_geo and {"Lat", "Long"}.issubset(df_raw.columns):
        out[f"Lat_{role}"] = pd.to_numeric(df_raw["Lat"], errors="coerce")
        out[f"Lon_{role}"] = pd.to_numeric(df_raw["Long"], errors="coerce")

    drop_cols = ["Datetime", f"UTM_EASTING_{role}", f"UTM_NORTHING_{role}"]
    if include_geo and f"Lat_{role}" in out.columns:
        drop_cols.extend([f"Lat_{role}", f"Lon_{role}"])
    out = out.dropna(subset=drop_cols).reset_index(drop=True)
    if out.empty:
        raise ValueError(f"No valid epochs found in POS MV file: {path.name}")

    if include_geo:
        out = _attach_meridian_convergence(out, role=role, log=log)

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=path.name
    )
    _emit(
        log,
        "info",
        f"Loaded POS MV TXT ({role}): {path.name} "
        f"({freq.sample_count} epochs, {freq.frequency_hz:.2f} Hz)",
    )
    return out


def read_qinsy_gnss_txt(
    path: Path,
    *,
    role: str = "Observed",
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read a comma-separated 3-column Qinsy GNSS export (`Datetime, Easting, Northing`)."""
    df_raw = pd.read_csv(path, sep=",", engine="python")
    if df_raw.shape[1] < 3:
        raise ValueError(
            f"TXT file '{path.name}' has only {df_raw.shape[1]} column(s), "
            f"but DGNSS Verification requires at least 3 columns "
            f"(Datetime, Easting, Northing). Check that you did not select a 2-column Heading file."
        )

    out = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(df_raw.iloc[:, 0], errors="coerce"),
            f"UTM_EASTING_{role}": pd.to_numeric(df_raw.iloc[:, 1], errors="coerce"),
            f"UTM_NORTHING_{role}": pd.to_numeric(df_raw.iloc[:, 2], errors="coerce"),
        }
    )
    out = out.dropna(
        subset=["Datetime", f"UTM_EASTING_{role}", f"UTM_NORTHING_{role}"]
    ).reset_index(drop=True)
    if out.empty:
        raise ValueError(f"No valid epochs found in Qinsy TXT file: {path.name}")

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=path.name
    )
    if freq.frequency_hz < 1.0:
        _emit(
            log,
            "warning",
            f"Data frequency of {path.name} is {freq.frequency_hz:.5f} Hz "
            f"(expected >= 1.0 Hz).",
        )
    else:
        _emit(
            log,
            "info",
            f"Loaded Qinsy GNSS TXT ({role}): {path.name} "
            f"({freq.sample_count} epochs, {freq.frequency_hz:.2f} Hz)",
        )
    return out


def read_gnss_position_file(
    path: Path,
    *,
    role: str = "Observed",
    include_geo: bool = False,
    kmall_sensor: str = "Primary (Active)",
    kmall_resample_1hz: bool = True,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Auto-detect and read a GNSS position file (.pos, .kmall, .all, IE, POS MV, or Qinsy TXT)."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"GNSS input file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".pos":
        return read_nrcan_pos(file_path, role=role, include_geo=include_geo, log=log)

    if suffix in {".kmall", ".all"}:
        from fgmg_survey_toolkit.core.readers.mbes import read_mbes_position_df

        return read_mbes_position_df(
            file_path,
            role=role,
            sensor=kmall_sensor,
            resample_1hz=kmall_resample_1hz,
            include_geo=include_geo,
            log=log,
        )

    if suffix in {".txt", ".csv"}:
        with file_path.open("r", encoding="utf-8", errors="replace") as fh:
            first_line = fh.readline().strip()
            header_preview = (
                first_line + "\n" + "".join(fh.readline() for _ in range(12))
            )

        if (
            "\t" in first_line
            and "UTCTime" in first_line
            and "Easting" in first_line
            and "Northing" in first_line
        ):
            return read_posmv_txt(
                file_path, role=role, include_geo=include_geo, log=log
            )
        if "Inertial Explorer" in header_preview or "Epochs(PPP" in header_preview:
            return read_ie_epochs_txt(
                file_path, role=role, include_geo=include_geo, log=log
            )
        return read_qinsy_gnss_txt(file_path, role=role, log=log)

    raise ValueError(
        f"Unsupported GNSS file format '{file_path.suffix}'. Expected .pos, .kmall, .all, .txt, or .csv."
    )


def read_heading_file(
    path: Path,
    *,
    role: str = "Observed",
    kmall_sensor: str = "Primary (Active)",
    kmall_resample_1hz: bool = True,
    log: LogCallback | None = None,
) -> pd.DataFrame:
    """Read an observed heading file (Qinsy CSV, POS MV tab-TXT, or Kongsberg `.kmall`/`.all`)."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Heading input file not found: {file_path}")

    if file_path.suffix.lower() in {".kmall", ".all"}:
        from fgmg_survey_toolkit.core.readers.mbes import read_mbes_heading_df

        out = read_mbes_heading_df(
            file_path,
            role=role,
            sensor=kmall_sensor,
            resample_1hz=kmall_resample_1hz,
            log=log,
        )
        source_kind = (
            "Kongsberg ALL Heading"
            if file_path.suffix.lower() == ".all"
            else "KMALL Heading"
        )
    else:
        with file_path.open("r", encoding="utf-8", errors="replace") as fh:
            first_line = fh.readline().strip()

        if "\t" in first_line and "UTCTime" in first_line and "Heading" in first_line:
            df_raw = pd.read_csv(file_path, sep="\t", index_col=False)
            out = pd.DataFrame(
                {
                    "Datetime": pd.to_datetime(df_raw["UTCTime"], errors="coerce"),
                    f"HEADING_{role}": pd.to_numeric(
                        df_raw["Heading"], errors="coerce"
                    ),
                }
            )
            source_kind = "POS MV Heading"
        else:
            df_raw = pd.read_csv(file_path, sep=",", engine="python")
            if df_raw.shape[1] < 2:
                raise ValueError(
                    f"Heading file '{file_path.name}' has only {df_raw.shape[1]} column(s); "
                    f"expected at least 2 columns (Datetime, Heading)."
                )
            out = pd.DataFrame(
                {
                    "Datetime": pd.to_datetime(df_raw.iloc[:, 0], errors="coerce"),
                    f"HEADING_{role}": pd.to_numeric(
                        df_raw.iloc[:, 1], errors="coerce"
                    ),
                }
            )
            source_kind = "Heading TXT"

    out = out.dropna(subset=["Datetime", f"HEADING_{role}"]).reset_index(drop=True)
    if out.empty:
        raise ValueError(f"No valid heading epochs found in: {file_path.name}")

    freq = calculate_sampling_frequency(
        out["Datetime"], log=log, source_label=file_path.name
    )
    if freq.frequency_hz < 1.0:
        _emit(
            log,
            "warning",
            f"Data frequency of {file_path.name} is {freq.frequency_hz:.5f} Hz "
            f"(expected >= 1.0 Hz).",
        )
    else:
        _emit(
            log,
            "info",
            f"Loaded {source_kind} ({role}): {file_path.name} "
            f"({freq.sample_count} epochs, {freq.frequency_hz:.2f} Hz)",
        )
    return out
