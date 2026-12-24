"""Typed domain models for hydrographic QC and reporting."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

LogCallback = Callable[[str, str], None]
ProgressCallback = Callable[[int], None]

VESSEL_LIST: tuple[str, ...] = (
    "Arctic",
    "Fugro Discovery",
    "Fugro Gauss",
    "Fugro Supporter",
    "Polaris",
    "Baltic",
)


class OperationCancelledError(RuntimeError):
    """Raised when a user cancels an active processing run."""


def emit_log(log: LogCallback | None, level: str, message: str) -> None:
    """Safely dispatch a log message when a callback is provided."""
    if log is not None:
        log(level, message)


def check_cancelled(cancel_event: threading.Event | None) -> None:
    """Raise `OperationCancelledError` if cooperative cancellation was requested."""
    if cancel_event is not None and cancel_event.is_set():
        raise OperationCancelledError("Operation cancelled by user.")


@dataclass(slots=True)
class SvpStats:
    """Header metadata and summary statistics for a single SVP cast."""

    filename: str
    svp_number: int | None
    probe_type: str | None
    date: str | None
    time: str | None
    lat: float | None
    lon: float | None
    count_samples: int
    min_depth: float | None
    max_depth: float | None
    min_sv: float | None
    max_sv: float | None
    mean_sv: float | None
    surface_sv: float | None
    bottom_sv: float | None
    min_temp: float | None = None
    max_temp: float | None = None
    mean_temp: float | None = None
    min_sal: float | None = None
    max_sal: float | None = None
    mean_sal: float | None = None
    vessel_name: str = ""
    project_name: str = ""
    client_name: str = ""

    def to_csv_row(self) -> dict[str, Any]:
        """Return a flat dictionary matching the legacy SVP statistics CSV schema."""
        return {
            "Filename": self.filename,
            "SVP Number": self.svp_number,
            "Probe Type": self.probe_type,
            "Date": self.date,
            "Time": self.time,
            "Lat": self.lat,
            "Lon": self.lon,
            "Count Samples": self.count_samples,
            "Min Depth": self.min_depth,
            "Max Depth": self.max_depth,
            "Min SV": self.min_sv,
            "Max SV": self.max_sv,
            "Mean SV": self.mean_sv,
            "Surface SV": self.surface_sv,
            "Bottom SV": self.bottom_sv,
            "Min Temp": self.min_temp,
            "Max Temp": self.max_temp,
            "Mean Temp": self.mean_temp,
            "Min Sal": self.min_sal,
            "Max Sal": self.max_sal,
            "Mean Sal": self.mean_sal,
            "Vessel Name": self.vessel_name,
            "Project Name": self.project_name,
            "Client Name": self.client_name,
        }


@dataclass(slots=True)
class SvpProfile:
    """Parsed SVP profile data and computed statistics."""

    source_path: Path
    data: pd.DataFrame
    stats: SvpStats


@dataclass(slots=True)
class SvpReportConfig:
    """Input configuration for single-file or batch-folder SVP reporting."""

    input_path: Path
    output_folder: Path
    vessel: str = VESSEL_LIST[0]
    project_name: str = ""
    client_name: str = ""
    title: str = "Sound Velocity Profile Report"
    company_logo: Path | None = None
    client_logo: Path | None = None
    individual_pdfs: bool = False
    save_png: bool = False
    save_csv: bool = True
    save_html: bool = True
    save_map: bool = True
    offline_html: bool = True
    remove_zero_depth: bool = True
    max_depth: float | None = None

    @classmethod
    def load_preset(cls, preset_path: Path) -> dict[str, Any]:
        """Load legacy JSON preset defaults."""
        raw = json.loads(preset_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Preset file must contain a JSON object: {preset_path}")
        return raw


@dataclass(slots=True)
class SvpReportResult:
    """Paths and summary counts produced by an SVP report run."""

    output_folder: Path
    processed_count: int = 0
    skipped_files: list[Path] = field(default_factory=list)
    pdf_files: list[Path] = field(default_factory=list)
    png_files: list[Path] = field(default_factory=list)
    html_files: list[Path] = field(default_factory=list)
    map_html_file: Path | None = None
    csv_file: Path | None = None
    profiles: list[SvpProfile] = field(default_factory=list)
