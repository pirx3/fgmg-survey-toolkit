"""Declarative tool and parameter specification registry for the PySide6 runner."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fgmg_survey_toolkit.core.models import (
    VESSEL_LIST,
    LogCallback,
    ProgressCallback,
    SvpReportConfig,
)
from fgmg_survey_toolkit.core.readers.kmall import (
    KMALL_HEADING_SENSOR_CHOICES,
    KMALL_POSITION_SENSOR_CHOICES,
)
from fgmg_survey_toolkit.core.tools.dgnss_verification import (
    DgnssVerificationConfig,
    run_dgnss_verification,
)
from fgmg_survey_toolkit.core.tools.heading_verification import (
    HeadingVerificationConfig,
    run_heading_verification,
)
from fgmg_survey_toolkit.core.tools.kmall_extractor import (
    KmallExtractorConfig,
    run_kmall_extractor,
)
from fgmg_survey_toolkit.core.tools.svp_comparison import (
    SvpComparisonConfig,
    run_svp_comparison,
)
from fgmg_survey_toolkit.core.tools.svp_report import run_svp_report
from fgmg_survey_toolkit.core.tools.system_comparison import (
    SystemComparisonConfig,
    run_system_comparison,
)
from fgmg_survey_toolkit.core.tools.timeseries_qc import (
    LayoutMode,
    TimeSeriesQcConfig,
    run_timeseries_qc,
)
from fgmg_survey_toolkit.core.tools.weather_plots import (
    WeatherPlotsConfig,
    run_weather_plots,
)

ParamKind = Literal[
    "path_file_or_dir",
    "file",
    "folder",
    "str",
    "enum",
    "int",
    "float",
    "optional_float",
    "bool",
    "datetime",
    "column_select",
    "column_multi_select",
]


@dataclass(frozen=True, slots=True)
class ParamSpec:
    """Declarative UI parameter definition (generates native Qt form controls)."""

    name: str
    label: str
    kind: ParamKind
    default: Any = None
    required: bool = False
    advanced: bool = False
    help_text: str = ""
    choices: tuple[str, ...] = ()
    file_filter: str = "All Files (*)"
    placeholder: str = ""
    min_value: float = 0.0
    max_value: float = 100000.0
    decimals: int = 2
    persist: bool = True
    project_choices: Literal["gnss_systems", "hdg_systems", "baselines"] | None = None
    baseline_target: str | None = None
    source_file_param: str | None = None


@dataclass(slots=True)
class ToolRunOutput:
    """Normalized output summary returned by any tool runner for GUI quick actions."""

    output_folder: Path
    summary: str
    primary_pdf: Path | None = None
    primary_html: Path | None = None
    primary_map: Path | None = None
    primary_runtime_html: Path | None = None
    primary_csv: Path | None = None


ToolRunner = Callable[
    [dict[str, Any], LogCallback, ProgressCallback, threading.Event],
    ToolRunOutput,
]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Self-contained registration entry for a processing tool in the desktop UI."""

    tool_id: str
    name: str
    category: str
    description: str
    params: tuple[ParamSpec, ...]
    runner: ToolRunner
    project_exclude: frozenset[str] = field(
        default_factory=lambda: frozenset(
            {
                "input_path",
                "output_folder",
                "vessel",
                "project_name",
                "client_name",
                "company_logo",
                "client_logo",
            }
        )
    )


def _opt_path(raw: Any) -> Path | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return Path(text) if text else None


def _run_svp_report_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    input_path = _opt_path(values.get("input_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if input_path is None:
        raise ValueError("Please select an input SVP file or folder.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    max_depth_val = values.get("max_depth")
    max_depth: float | None = None
    if max_depth_val is not None and float(max_depth_val) > 0:
        max_depth = float(max_depth_val)

    config = SvpReportConfig(
        input_path=input_path,
        output_folder=output_folder,
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        title=str(values.get("title") or "Sound Velocity Profile Report"),
        company_logo=_opt_path(values.get("company_logo")),
        client_logo=_opt_path(values.get("client_logo")),
        individual_pdfs=bool(values.get("individual_pdfs", False)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        save_map=bool(values.get("save_map", True)),
        offline_html=bool(values.get("offline_html", True)),
        remove_zero_depth=bool(values.get("remove_zero_depth", True)),
        max_depth=max_depth,
    )

    result = run_svp_report(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Processed {result.processed_count} cast(s) "
            f"({len(result.skipped_files)} skipped)."
        ),
        primary_pdf=result.pdf_files[0] if result.pdf_files else None,
        primary_html=result.html_files[0] if result.html_files else None,
        primary_map=result.map_html_file,
        primary_csv=result.csv_file,
    )


SVP_REPORT_TOOL = ToolSpec(
    tool_id="svp_report",
    name="SVP Report",
    category="Sound Velocity",
    description=(
        "Generate A4 PDF reports, CSV summary statistics, optional PNGs, and "
        "interactive Plotly HTML plots from a single SVP/MBES file (.unb, .asvp, .s01, .m1, .kmall, .all) "
        "or a batch folder."
    ),
    params=(
        ParamSpec(
            name="input_path",
            label="Input SVP / MBES File or Folder",
            kind="path_file_or_dir",
            required=True,
            file_filter="SVP / Kongsberg MBES Files (*.unb *.asvp *.s01 *.m1 *.kmall *.all);;All Files (*)",
            placeholder="Select a single .unb/.asvp/.s01/.m1/.kmall/.all file or a folder of casts...",
            help_text="Accepts a single cast/.kmall/.all file or a folder searched recursively.",
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, CSV, HTML, and PNG outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. F279342 NESIC-TA6-CRS",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. ASN",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML",
            kind="bool",
            default=True,
            help_text="Export interactive HTML plot (with cast selector for batches).",
        ),
        ParamSpec(
            name="save_map",
            label="SVP Location Map HTML (OpenSeaMap)",
            kind="bool",
            default=True,
            help_text="Export interactive Leaflet + OpenSeaMap HTML with cast markers, metadata popups, and mini SV profiles.",
        ),
        ParamSpec(
            name="save_csv",
            label="Export Statistics CSV",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="individual_pdfs",
            label="Also Export Individual PDF/HTML per Cast",
            kind="bool",
            default=False,
            help_text="Always creates the combined report; when checked, also exports one PDF/HTML per cast.",
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNGs",
            kind="bool",
            default=False,
        ),
        # Advanced options
        ParamSpec(
            name="company_logo",
            label="Company Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
            placeholder="Optional company logo image...",
        ),
        ParamSpec(
            name="client_logo",
            label="Client Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
            placeholder="Optional client logo image...",
        ),
        ParamSpec(
            name="title",
            label="Report Title",
            kind="str",
            default="Sound Velocity Profile Report",
            advanced=True,
        ),
        ParamSpec(
            name="remove_zero_depth",
            label="Remove Depth <= 0 m",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="max_depth",
            label="Max Depth Cutoff (m, 0 = off)",
            kind="float",
            default=0.0,
            advanced=True,
            min_value=0.0,
            max_value=12000.0,
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
            help_text="Embeds Plotly.js so HTML opens without internet access.",
        ),
    ),
    runner=_run_svp_report_tool,
)


def _run_svp_comparison_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    primary_path = _opt_path(values.get("primary_path"))
    secondary_path = _opt_path(values.get("secondary_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if primary_path is None:
        raise ValueError("Please select a Primary SVP file.")
    if secondary_path is None:
        raise ValueError("Please select a Secondary SVP file.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    max_depth_val = values.get("max_depth")
    max_depth: float | None = None
    if max_depth_val is not None and float(max_depth_val) > 0:
        max_depth = float(max_depth_val)

    config = SvpComparisonConfig(
        primary_path=primary_path,
        secondary_path=secondary_path,
        output_folder=output_folder,
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        title=str(values.get("title") or "Sound Velocity Profile Comparison"),
        company_logo=_opt_path(values.get("company_logo")),
        client_logo=_opt_path(values.get("client_logo")),
        plot_residuals=bool(values.get("plot_residuals", True)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        offline_html=bool(values.get("offline_html", True)),
        remove_zero_depth=bool(values.get("remove_zero_depth", True)),
        max_depth=max_depth,
    )

    result = run_svp_comparison(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Mean ΔSV: {result.stats.mean_diff:+.3f} m/s | "
            f"SD: ±{result.stats.std_diff:.3f} m/s | "
            f"RMS: {result.stats.rms_diff:.3f} m/s."
        ),
        primary_pdf=result.pdf_file,
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


SVP_COMPARISON_TOOL = ToolSpec(
    tool_id="svp_comparison",
    name="SVP Comparison",
    category="Sound Velocity",
    description=(
        "Compare two SVP casts (.unb, .asvp, .s01, .m1) on a common 0.01 m depth grid, "
        "computing sound velocity residuals, A4 PDF report, CSV, PNG, and interactive HTML."
    ),
    params=(
        ParamSpec(
            name="primary_path",
            label="Primary SVP File",
            kind="file",
            required=True,
            file_filter="SVP / Kongsberg MBES Files (*.unb *.asvp *.s01 *.m1 *.kmall *.all);;All Files (*)",
            placeholder="Select Primary/Reference cast (.unb, .asvp, .s01, .m1, .kmall, .all)...",
        ),
        ParamSpec(
            name="secondary_path",
            label="Secondary SVP File",
            kind="file",
            required=True,
            file_filter="SVP / Kongsberg MBES Files (*.unb *.asvp *.s01 *.m1 *.kmall *.all);;All Files (*)",
            placeholder="Select Secondary/Observed cast (.unb, .asvp, .s01, .m1, .kmall, .all)...",
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, CSV, HTML, and PNG outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. National Seagrass Mapping",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. ISPRA",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="plot_residuals",
            label="Plot Residuals (Primary − Secondary)",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_csv",
            label="Export Residuals CSV",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNG",
            kind="bool",
            default=False,
        ),
        # Advanced options
        ParamSpec(
            name="company_logo",
            label="Company Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
            placeholder="Optional company logo image...",
        ),
        ParamSpec(
            name="client_logo",
            label="Client Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
            placeholder="Optional client logo image...",
        ),
        ParamSpec(
            name="title",
            label="Report Title",
            kind="str",
            default="Sound Velocity Profile Comparison",
            advanced=True,
        ),
        ParamSpec(
            name="remove_zero_depth",
            label="Remove Depth <= 0 m",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="max_depth",
            label="Max Depth Cutoff (m, 0 = off)",
            kind="float",
            default=0.0,
            advanced=True,
            min_value=0.0,
            max_value=12000.0,
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_svp_comparison_tool,
    project_exclude=frozenset(
        {
            "primary_path",
            "secondary_path",
            "output_folder",
            "vessel",
            "project_name",
            "client_name",
            "company_logo",
            "client_logo",
        }
    ),
)


def _run_dgnss_verification_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    observed_path = _opt_path(values.get("observed_path"))
    reference_path = _opt_path(values.get("reference_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if observed_path is None:
        raise ValueError("Please select an Observed GNSS file.")
    if reference_path is None:
        raise ValueError("Please select a Reference GNSS file.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    config = DgnssVerificationConfig(
        observed_path=observed_path,
        reference_path=reference_path,
        output_folder=output_folder,
        observed_name=str(values.get("observed_name") or "Observed GNSS"),
        reference_name=str(values.get("reference_name") or "Reference GNSS PPP"),
        observed_time_system=str(values.get("observed_time_system") or "UTC"),
        reference_time_system=str(values.get("reference_time_system") or "GPS"),
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        location=str(values.get("location") or ""),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        title=str(values.get("title") or "GNSS Verification Report"),
        company_logo=_opt_path(values.get("company_logo")),
        client_logo=_opt_path(values.get("client_logo")),
        dynamic=bool(values.get("dynamic", False)),
        include_histogram=bool(values.get("include_histogram", False)),
        plot_margin=float(values.get("plot_margin", 0.1)),
        leap_seconds=int(values.get("leap_seconds", 18)),
        start_time=values.get("start_time"),
        end_time=values.get("end_time"),
        remove_outliers=bool(values.get("remove_outliers", False)),
        kmall_position_sensor=str(
            values.get("kmall_position_sensor") or KMALL_POSITION_SENSOR_CHOICES[0]
        ),
        kmall_resample_1hz=bool(values.get("kmall_resample_1hz", True)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        offline_html=bool(values.get("offline_html", True)),
    )

    result = run_dgnss_verification(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Matched {result.stats.observations_count} epochs | "
            f"Mean dE/dN: {result.stats.delta_mean_e:+.3f} / {result.stats.delta_mean_n:+.3f} m | "
            f"2DRMS: {result.stats.drms2_2d:.3f} m."
        ),
        primary_pdf=result.pdf_file,
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


DGNSS_VERIFICATION_TOOL = ToolSpec(
    tool_id="dgnss_verification",
    name="DGNSS Verification",
    category="Positioning QC",
    description=(
        "Verify observed GNSS positions against PPP/reference positions (.pos, .kmall, .all, "
        "Inertial Explorer, POS MV, or Qinsy TXT). Supports static/dynamic modes, "
        "optional marginal histograms, A4 PDF, PNG, CSV, and interactive WebGL HTML."
    ),
    params=(
        ParamSpec(
            name="observed_name",
            label="Observed GNSS System",
            kind="enum",
            default="Seapath GNSS Starfix G4+",
            choices=("Seapath GNSS Starfix G4+", "POS MV GNSS Marinestar G4+"),
            project_choices="gnss_systems",
        ),
        ParamSpec(
            name="observed_path",
            label="Observed GNSS File",
            kind="file",
            required=True,
            file_filter="GNSS / Kongsberg MBES Files (*.txt *.pos *.csv *.kmall *.all);;All Files (*)",
            placeholder="Select Observed GNSS file (.txt, .pos, .kmall, .all)...",
        ),
        ParamSpec(
            name="observed_time_system",
            label="Observed Time System",
            kind="enum",
            default="UTC",
            choices=("UTC", "GPS"),
        ),
        ParamSpec(
            name="reference_name",
            label="Reference GNSS System",
            kind="str",
            default="Trimble BX982 PPP",
            placeholder="e.g. Trimble BX982 PPP (NRCAN)",
        ),
        ParamSpec(
            name="reference_path",
            label="Reference GNSS File",
            kind="file",
            required=True,
            file_filter="GNSS / Kongsberg MBES Files (*.pos *.txt *.csv *.kmall *.all);;All Files (*)",
            placeholder="Select Reference PPP file (.pos, IE .txt, .kmall, .all)...",
        ),
        ParamSpec(
            name="reference_time_system",
            label="Reference Time System",
            kind="enum",
            default="GPS",
            choices=("GPS", "UTC"),
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, CSV, HTML, and PNG outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="location",
            label="Location",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. Trapani",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="include_histogram",
            label="Include Delta Histograms",
            kind="bool",
            default=False,
            help_text="Add marginal dE/dN histograms around the Delta scatter plot.",
        ),
        ParamSpec(
            name="dynamic",
            label="Dynamic Verification Mode",
            kind="bool",
            default=False,
            help_text="Marks absolute stats as N/A and restricts outlier filter to deltas.",
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_csv",
            label="Export Merged CSV",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNG",
            kind="bool",
            default=False,
        ),
        # Advanced options
        ParamSpec(
            name="leap_seconds",
            label="Leap Seconds (GPS − UTC)",
            kind="int",
            default=18,
            advanced=True,
            min_value=0,
            max_value=60,
        ),
        ParamSpec(
            name="start_time",
            label="Start Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="end_time",
            label="End Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="remove_outliers",
            label="Remove Outliers (±2σ)",
            kind="bool",
            default=False,
            advanced=True,
        ),
        ParamSpec(
            name="plot_margin",
            label="Plot Margin Fraction",
            kind="float",
            default=0.1,
            advanced=True,
            min_value=0.0,
            max_value=1.0,
        ),
        ParamSpec(
            name="company_logo",
            label="Company Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="client_logo",
            label="Client Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="title",
            label="Report Title",
            kind="str",
            default="GNSS Verification Report",
            advanced=True,
        ),
        ParamSpec(
            name="kmall_position_sensor",
            label="Kongsberg (.kmall / .all) Position Sensor",
            kind="enum",
            default=KMALL_POSITION_SENSOR_CHOICES[0],
            choices=KMALL_POSITION_SENSOR_CHOICES,
            advanced=True,
            help_text="Used when a .kmall or .all file is selected as input (Primary Active vs Secondary Passive).",
        ),
        ParamSpec(
            name="kmall_resample_1hz",
            label="Resample Kongsberg (.kmall / .all) to 1 Hz",
            kind="bool",
            default=True,
            advanced=True,
            help_text="Interpolate Kongsberg position timestamps to whole seconds for 1 Hz PPP alignment.",
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_dgnss_verification_tool,
    project_exclude=frozenset(
        {
            "observed_path",
            "reference_path",
            "output_folder",
            "vessel",
            "location",
            "project_name",
            "client_name",
            "company_logo",
            "client_logo",
            "leap_seconds",
            "start_time",
            "end_time",
        }
    ),
)


def _run_heading_verification_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    pos_path = _opt_path(values.get("position_antenna_path"))
    vec_path = _opt_path(values.get("vector_antenna_path"))
    hdg_path = _opt_path(values.get("observed_heading_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if pos_path is None:
        raise ValueError("Please select a Position Antenna GNSS file.")
    if vec_path is None:
        raise ValueError("Please select a Vector Antenna GNSS file.")
    if hdg_path is None:
        raise ValueError("Please select an Observed Heading file.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    gnss_label = str(values.get("gnss_system_name") or "").strip() or "GNSS PPP"

    config = HeadingVerificationConfig(
        position_antenna_path=pos_path,
        vector_antenna_path=vec_path,
        observed_heading_path=hdg_path,
        output_folder=output_folder,
        gnss_system_name=gnss_label,
        hdg_system_name=str(values.get("hdg_system_name") or "Observed Gyro"),
        heading_adjustment_deg=float(values.get("heading_adjustment_deg", 0.0)),
        reference_time_system=str(values.get("reference_time_system") or "GPS"),
        observed_hdg_time_system=str(values.get("observed_hdg_time_system") or "UTC"),
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        location=str(values.get("location") or ""),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        title=str(values.get("title") or "Heading Verification Report"),
        company_logo=_opt_path(values.get("company_logo")),
        client_logo=_opt_path(values.get("client_logo")),
        dynamic=bool(values.get("dynamic", False)),
        leap_seconds=int(values.get("leap_seconds", 18)),
        start_time=values.get("start_time"),
        end_time=values.get("end_time"),
        remove_outliers=bool(values.get("remove_outliers", False)),
        yaxis_autoscale_abs=bool(values.get("yaxis_autoscale_abs", True)),
        yaxis_min_abs=float(values.get("yaxis_min_abs", 0.0)),
        yaxis_max_abs=float(values.get("yaxis_max_abs", 360.0)),
        yaxis_autoscale_delta=bool(values.get("yaxis_autoscale_delta", False)),
        yaxis_min_delta=float(values.get("yaxis_min_delta", -0.5)),
        yaxis_max_delta=float(values.get("yaxis_max_delta", 0.5)),
        kmall_heading_sensor=str(
            values.get("kmall_heading_sensor") or KMALL_HEADING_SENSOR_CHOICES[0]
        ),
        kmall_resample_1hz=bool(values.get("kmall_resample_1hz", True)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        offline_html=bool(values.get("offline_html", True)),
    )

    result = run_heading_verification(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Matched {result.stats.observations_count} epochs | "
            f"C−O Mean: {result.stats.co_mean_deg:+.3f}° (±{result.stats.co_sd2_deg:.3f}° 2σ) | "
            f"Conv: {result.stats.mean_convergence_deg:.3f}°."
        ),
        primary_pdf=result.pdf_file,
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


HEADING_VERIFICATION_TOOL = ToolSpec(
    tool_id="heading_verification",
    name="Heading Verification",
    category="Attitude / Gyro QC",
    description=(
        "Verify observed vessel heading against dual-antenna GNSS PPP baseline heading "
        "with pyproj meridian convergence and project baseline heading adjustments."
    ),
    params=(
        ParamSpec(
            name="gnss_system_name",
            label="GNSS Antenna Baseline",
            kind="enum",
            default="Trimble-Along GNSS",
            choices=("Trimble-Along GNSS", "Trimble-Across GNSS", "POS MV Baseline"),
            project_choices="baselines",
            baseline_target="heading_adjustment_deg",
            help_text=(
                "Selecting a project baseline automatically fills Antenna Heading Adjustment."
            ),
        ),
        ParamSpec(
            name="heading_adjustment_deg",
            label="Antenna Heading Adjustment (°)",
            kind="float",
            default=0.0,
            min_value=-360.0,
            max_value=360.0,
            decimals=3,
            help_text="Fixed offset between GNSS baseline vector and vessel bow (+CW).",
        ),
        ParamSpec(
            name="position_antenna_path",
            label="Position Antenna GNSS File",
            kind="file",
            required=True,
            file_filter="GNSS Files (*.pos *.txt);;All Files (*)",
            placeholder="Select Primary / Position Antenna PPP file (.pos, IE .txt)...",
        ),
        ParamSpec(
            name="vector_antenna_path",
            label="Vector Antenna GNSS File",
            kind="file",
            required=True,
            file_filter="GNSS Files (*.pos *.txt);;All Files (*)",
            placeholder="Select Secondary / Vector Antenna PPP file (.pos, IE .txt)...",
        ),
        ParamSpec(
            name="reference_time_system",
            label="Reference GNSS Time System",
            kind="enum",
            default="GPS",
            choices=("GPS", "UTC"),
        ),
        ParamSpec(
            name="hdg_system_name",
            label="Observed Heading System",
            kind="enum",
            default="Seapath 380-5+",
            choices=("Seapath 380-5+", "POS MV V5 WaveMaster"),
            project_choices="hdg_systems",
        ),
        ParamSpec(
            name="observed_heading_path",
            label="Observed Heading File",
            kind="file",
            required=True,
            file_filter="Heading / Kongsberg MBES Files (*.txt *.csv *.kmall *.all);;All Files (*)",
            placeholder="Select Observed Heading file (Qinsy .txt, POS MV .txt, .kmall, or .all)...",
        ),
        ParamSpec(
            name="observed_hdg_time_system",
            label="Observed Heading Time System",
            kind="enum",
            default="UTC",
            choices=("UTC", "GPS"),
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, CSV, HTML, and PNG outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="location",
            label="Location",
            kind="str",
            default="",
            advanced=True,
            placeholder="e.g. Trapani",
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="dynamic",
            label="Dynamic Verification Mode",
            kind="bool",
            default=False,
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_csv",
            label="Export Merged CSV",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNG",
            kind="bool",
            default=False,
        ),
        # Advanced options
        ParamSpec(
            name="leap_seconds",
            label="Leap Seconds (GPS − UTC)",
            kind="int",
            default=18,
            advanced=True,
            min_value=0,
            max_value=60,
        ),
        ParamSpec(
            name="start_time",
            label="Start Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="end_time",
            label="End Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="remove_outliers",
            label="Remove GNSS Outliers (±2σ)",
            kind="bool",
            default=False,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_autoscale_abs",
            label="Autoscale Absolute Heading Y-Axis",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_min_abs",
            label="Absolute Heading Y-Min (°)",
            kind="float",
            default=0.0,
            advanced=True,
            min_value=0.0,
            max_value=360.0,
        ),
        ParamSpec(
            name="yaxis_max_abs",
            label="Absolute Heading Y-Max (°)",
            kind="float",
            default=360.0,
            advanced=True,
            min_value=0.0,
            max_value=360.0,
        ),
        ParamSpec(
            name="yaxis_autoscale_delta",
            label="Autoscale C−O Y-Axis",
            kind="bool",
            default=False,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_min_delta",
            label="C−O Y-Min (°)",
            kind="float",
            default=-0.5,
            advanced=True,
            min_value=-180.0,
            max_value=180.0,
        ),
        ParamSpec(
            name="yaxis_max_delta",
            label="C−O Y-Max (°)",
            kind="float",
            default=0.5,
            advanced=True,
            min_value=-180.0,
            max_value=180.0,
        ),
        ParamSpec(
            name="company_logo",
            label="Company Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="client_logo",
            label="Client Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="title",
            label="Report Title",
            kind="str",
            default="Heading Verification Report",
            advanced=True,
        ),
        ParamSpec(
            name="kmall_heading_sensor",
            label="Kongsberg (.kmall / .all) Heading Sensor",
            kind="enum",
            default=KMALL_HEADING_SENSOR_CHOICES[0],
            choices=KMALL_HEADING_SENSOR_CHOICES,
            advanced=True,
            help_text="Used when a .kmall or .all file is selected as Observed Heading (Primary Active vs Secondary Passive).",
        ),
        ParamSpec(
            name="kmall_resample_1hz",
            label="Resample Kongsberg (.kmall / .all) to 1 Hz",
            kind="bool",
            default=True,
            advanced=True,
            help_text="Circularly interpolate Kongsberg heading to whole seconds for 1 Hz PPP alignment.",
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_heading_verification_tool,
    project_exclude=frozenset(
        {
            "position_antenna_path",
            "vector_antenna_path",
            "observed_heading_path",
            "output_folder",
            "vessel",
            "location",
            "project_name",
            "client_name",
            "company_logo",
            "client_logo",
            "leap_seconds",
            "start_time",
            "end_time",
        }
    ),
)


def _run_system_comparison_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    main_path = _opt_path(values.get("main_path"))
    ref_path = _opt_path(values.get("reference_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if main_path is None:
        raise ValueError("Please select a Main System data file.")
    if ref_path is None:
        raise ValueError("Please select a Reference System data file.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    config = SystemComparisonConfig(
        main_path=main_path,
        reference_path=ref_path,
        output_folder=output_folder,
        main_name=str(values.get("main_name") or "Main System"),
        reference_name=str(values.get("reference_name") or "Reference System"),
        main_adjustment=float(values.get("main_adjustment", 0.0)),
        reference_adjustment=float(values.get("reference_adjustment", 0.0)),
        main_time_system=str(values.get("main_time_system") or "UTC"),
        reference_time_system=str(values.get("reference_time_system") or "UTC"),
        main_header_row=int(values.get("main_header_row", 1)),
        main_value_row=int(values.get("main_value_row", 2)),
        main_datetime_col=int(values.get("main_datetime_col", 1)),
        main_value_col=int(values.get("main_value_col", 2)),
        reference_header_row=int(values.get("reference_header_row", 1)),
        reference_value_row=int(values.get("reference_value_row", 2)),
        reference_datetime_col=int(values.get("reference_datetime_col", 1)),
        reference_value_col=int(values.get("reference_value_col", 2)),
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        location=str(values.get("location") or ""),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        title=str(values.get("title") or "System Comparison Report"),
        company_logo=_opt_path(values.get("company_logo")),
        client_logo=_opt_path(values.get("client_logo")),
        leap_seconds=int(values.get("leap_seconds", 18)),
        start_time=values.get("start_time"),
        end_time=values.get("end_time"),
        remove_outliers=bool(values.get("remove_outliers", False)),
        yaxis_autoscale_abs=bool(values.get("yaxis_autoscale_abs", True)),
        yaxis_min_abs=float(values.get("yaxis_min_abs", 0.0)),
        yaxis_max_abs=float(values.get("yaxis_max_abs", 100.0)),
        yaxis_autoscale_delta=bool(values.get("yaxis_autoscale_delta", True)),
        yaxis_min_delta=float(values.get("yaxis_min_delta", -0.5)),
        yaxis_max_delta=float(values.get("yaxis_max_delta", 0.5)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        offline_html=bool(values.get("offline_html", True)),
    )

    result = run_system_comparison(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Matched {result.stats.observations_count} epochs | "
            f"Mean Δ: {result.stats.delta_mean:+.3f} (±{result.stats.delta_sd2:.3f} 2σ) | "
            f"RMS: {result.stats.delta_rms:.3f}."
        ),
        primary_pdf=result.pdf_file,
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


SYSTEM_COMPARISON_TOOL = ToolSpec(
    tool_id="system_comparison",
    name="System Comparison",
    category="General QC",
    description=(
        "Compare any two delimited ASCII/CSV time-series files (configurable header/data "
        "rows and column indices, offsets, UTC/GPS alignment, outlier filter, A4 PDF, CSV, "
        "and WebGL HTML)."
    ),
    params=(
        ParamSpec(
            name="main_name",
            label="Main System Name",
            kind="str",
            default="Main System",
            required=True,
        ),
        ParamSpec(
            name="main_path",
            label="Main System Data File",
            kind="file",
            required=True,
            file_filter="Data Files (*.txt *.csv *.log);;All Files (*)",
            placeholder="Select Main System ASCII/CSV file...",
        ),
        ParamSpec(
            name="main_time_system",
            label="Main Time System",
            kind="enum",
            default="UTC",
            choices=("UTC", "GPS"),
        ),
        ParamSpec(
            name="main_adjustment",
            label="Main System Adjustment",
            kind="float",
            default=0.0,
            min_value=-100000.0,
            max_value=100000.0,
            decimals=3,
        ),
        ParamSpec(
            name="reference_name",
            label="Reference System Name",
            kind="str",
            default="Reference System",
            required=True,
        ),
        ParamSpec(
            name="reference_path",
            label="Reference System Data File",
            kind="file",
            required=True,
            file_filter="Data Files (*.txt *.csv *.log);;All Files (*)",
            placeholder="Select Reference System ASCII/CSV file...",
        ),
        ParamSpec(
            name="reference_time_system",
            label="Reference Time System",
            kind="enum",
            default="UTC",
            choices=("UTC", "GPS"),
        ),
        ParamSpec(
            name="reference_adjustment",
            label="Reference System Adjustment",
            kind="float",
            default=0.0,
            min_value=-100000.0,
            max_value=100000.0,
            decimals=3,
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, CSV, HTML, and PNG outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="location",
            label="Location",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_csv",
            label="Export Merged CSV",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNG",
            kind="bool",
            default=False,
        ),
        # Advanced: ASCII column mapping, time window, outliers, Y-axis, logos
        ParamSpec(
            name="main_header_row",
            label="Main Header Row (1-based)",
            kind="int",
            default=1,
            advanced=True,
            min_value=0,
            max_value=1000,
        ),
        ParamSpec(
            name="main_value_row",
            label="Main First Data Row (1-based)",
            kind="int",
            default=2,
            advanced=True,
            min_value=1,
            max_value=1000,
        ),
        ParamSpec(
            name="main_datetime_col",
            label="Main Datetime Column (1-based)",
            kind="int",
            default=1,
            advanced=True,
            min_value=1,
            max_value=200,
        ),
        ParamSpec(
            name="main_value_col",
            label="Main Value Column (1-based)",
            kind="int",
            default=2,
            advanced=True,
            min_value=1,
            max_value=200,
        ),
        ParamSpec(
            name="reference_header_row",
            label="Reference Header Row (1-based)",
            kind="int",
            default=1,
            advanced=True,
            min_value=0,
            max_value=1000,
        ),
        ParamSpec(
            name="reference_value_row",
            label="Reference First Data Row (1-based)",
            kind="int",
            default=2,
            advanced=True,
            min_value=1,
            max_value=1000,
        ),
        ParamSpec(
            name="reference_datetime_col",
            label="Reference Datetime Column (1-based)",
            kind="int",
            default=1,
            advanced=True,
            min_value=1,
            max_value=200,
        ),
        ParamSpec(
            name="reference_value_col",
            label="Reference Value Column (1-based)",
            kind="int",
            default=2,
            advanced=True,
            min_value=1,
            max_value=200,
        ),
        ParamSpec(
            name="leap_seconds",
            label="Leap Seconds (GPS − UTC)",
            kind="int",
            default=18,
            advanced=True,
            min_value=0,
            max_value=60,
        ),
        ParamSpec(
            name="start_time",
            label="Start Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="end_time",
            label="End Time Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="remove_outliers",
            label="Remove Outliers (±2σ)",
            kind="bool",
            default=False,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_autoscale_abs",
            label="Autoscale Absolute Plot Y-Axis",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_min_abs",
            label="Absolute Plot Y-Min",
            kind="float",
            default=0.0,
            advanced=True,
            min_value=-1000000.0,
            max_value=1000000.0,
        ),
        ParamSpec(
            name="yaxis_max_abs",
            label="Absolute Plot Y-Max",
            kind="float",
            default=100.0,
            advanced=True,
            min_value=-1000000.0,
            max_value=1000000.0,
        ),
        ParamSpec(
            name="yaxis_autoscale_delta",
            label="Autoscale Delta Plot Y-Axis",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="yaxis_min_delta",
            label="Delta Plot Y-Min",
            kind="float",
            default=-0.5,
            advanced=True,
            min_value=-1000000.0,
            max_value=1000000.0,
        ),
        ParamSpec(
            name="yaxis_max_delta",
            label="Delta Plot Y-Max",
            kind="float",
            default=0.5,
            advanced=True,
            min_value=-1000000.0,
            max_value=1000000.0,
        ),
        ParamSpec(
            name="company_logo",
            label="Company Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="client_logo",
            label="Client Logo",
            kind="file",
            default="",
            advanced=True,
            file_filter="Images (*.png *.jpg *.jpeg);;All Files (*)",
        ),
        ParamSpec(
            name="title",
            label="Report Title",
            kind="str",
            default="System Comparison Report",
            advanced=True,
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_system_comparison_tool,
    project_exclude=frozenset(
        {
            "main_path",
            "reference_path",
            "output_folder",
            "vessel",
            "location",
            "project_name",
            "client_name",
            "company_logo",
            "client_logo",
            "leap_seconds",
            "start_time",
            "end_time",
        }
    ),
)


def _run_weather_plots_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    excel_path = _opt_path(values.get("excel_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if excel_path is None:
        raise ValueError("Please select a BOL-Weather Excel (.xlsx) file.")
    if output_folder is None:
        output_folder = excel_path.parent / "weather_plots"

    config = WeatherPlotsConfig(
        excel_path=excel_path,
        output_folder=output_folder,
        sheet_name=str(values.get("sheet_name") or "BOL-Weather"),
        recording_interval_hours=float(values.get("recording_interval_hours", 6.0)),
        segment=str(values.get("segment") or ""),
        start_date=values.get("start_date"),
        end_date=values.get("end_date"),
        vessel=str(values.get("vessel") or VESSEL_LIST[0]),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
        units=str(values.get("units") or "Bft"),
        palette=str(values.get("palette") or "inferno"),
        save_pdf=bool(values.get("save_pdf", True)),
        save_png=bool(values.get("save_png", False)),
        save_csv=bool(values.get("save_csv", True)),
        save_html=bool(values.get("save_html", True)),
        offline_html=bool(values.get("offline_html", True)),
    )

    result = run_weather_plots(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Processed {result.stats.total_records} records ({result.stats.total_days:.1f} days) | "
            f"Calm: {result.stats.calm_records} | VAR: {result.stats.var_records}."
        ),
        primary_pdf=result.pdf_file,
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


WEATHER_PLOTS_TOOL = ToolSpec(
    tool_id="weather_plots",
    name="Weather Plots",
    category="Metocean / Ops",
    description=(
        "Generate wind roses, stacked Wind Force Shares (16-sector, calm-distributed), "
        "Sea State distribution, Air Temperature/Pressure, and Wind Speed (kn) plots "
        "from a BOL-Weather Excel (.xlsx) workbook."
    ),
    params=(
        ParamSpec(
            name="excel_path",
            label="BOL Excel File (.xlsx)",
            kind="file",
            required=True,
            file_filter="Excel Workbooks (*.xlsx);;All Files (*)",
            placeholder="Select BOL-Weather .xlsx workbook...",
        ),
        ParamSpec(
            name="sheet_name",
            label="Worksheet Name",
            kind="str",
            default="BOL-Weather",
            required=True,
        ),
        ParamSpec(
            name="recording_interval_hours",
            label="Recording Interval (hours)",
            kind="float",
            default=6.0,
            min_value=0.25,
            max_value=24.0,
            decimals=2,
            help_text="Logging interval in hours (e.g. 6 = 4 records/day).",
        ),
        ParamSpec(
            name="segment",
            label="Segment Filter (optional)",
            kind="str",
            default="",
            placeholder="Leave empty for all segments...",
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for PDF, PNG, CSV, and HTML outputs...",
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
            help_text="Inherited from Project Settings (override here if needed).",
        ),
        ParamSpec(
            name="save_pdf",
            label="Combined Multi-Page PDF",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_png",
            label="Export High-DPI PNGs",
            kind="bool",
            default=False,
        ),
        ParamSpec(
            name="save_html",
            label="Interactive Plotly HTML Dashboard",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="save_csv",
            label="Export Wind Force Shares CSV",
            kind="bool",
            default=True,
        ),
        # Advanced options
        ParamSpec(
            name="start_date",
            label="Start Date Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="end_date",
            label="End Date Filter",
            kind="datetime",
            default=None,
            advanced=True,
        ),
        ParamSpec(
            name="units",
            label="Wind Force Units",
            kind="str",
            default="Bft",
            advanced=True,
        ),
        ParamSpec(
            name="palette",
            label="Rose Colour Palette",
            kind="enum",
            default="inferno",
            choices=("inferno", "viridis", "plasma", "cividis", "magma", "Blues"),
            advanced=True,
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_weather_plots_tool,
    project_exclude=frozenset(
        {
            "excel_path",
            "output_folder",
            "vessel",
            "project_name",
            "client_name",
            "start_date",
            "end_date",
        }
    ),
)


def _run_kmall_extractor_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    input_path = _opt_path(values.get("input_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if input_path is None:
        raise ValueError(
            "Please select a Kongsberg .kmall / .all file or folder containing MBES files."
        )
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    config = KmallExtractorConfig(
        input_path=input_path,
        output_folder=output_folder,
        extract_svp=bool(values.get("extract_svp", True)),
        extract_position=bool(values.get("extract_position", True)),
        extract_heading=bool(values.get("extract_heading", True)),
        extract_motion=bool(values.get("extract_motion", True)),
        extract_runtime=bool(values.get("extract_runtime", True)),
        extract_coverage=bool(values.get("extract_coverage", False)),
        resample_1hz=bool(values.get("resample_1hz", True)),
        export_full_metadata=bool(values.get("export_full_metadata", True)),
        save_map=bool(values.get("save_map", True)),
        save_motion_html=bool(values.get("save_motion_html", True)),
        offline_html=bool(values.get("offline_html", True)),
    )
    result = run_kmall_extractor(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"Scanned {result.files_scanned} Kongsberg MBES file(s) → "
            f"{len(result.svp_files)} SVP, {len(result.position_files)} position, "
            f"{len(result.heading_files)} heading, {len(result.motion_files)} motion file(s)"
            + (
                f", {len(result.coverage_stats)} RX coverage layer(s)"
                if result.coverage_stats
                else ""
            )
            + (
                ", runtime params HTML/MD."
                if result.runtime_html_file is not None
                else "."
            )
        ),
        primary_html=result.motion_html_file or result.runtime_html_file,
        primary_map=result.map_html_file,
        primary_runtime_html=result.runtime_html_file,
        primary_csv=result.summary_file,
    )


KMALL_EXTRACTOR_TOOL = ToolSpec(
    tool_id="kmall_extractor",
    name="Kongsberg MBES Extractor (.kmall / .all)",
    category="Data Extraction",
    description=(
        "Extract Sound Velocity Profiles (.asvp), Primary/Secondary Position (Qinsy-ready UTM "
        "and Lat/Lon CSV), Primary/Secondary Heading (Qinsy-ready CSV), Motion "
        "(Timestamp, Roll, Pitch, Heave), MBS Runtime Parameters (#IOP / .all R), and optional "
        "achieved MBES swath coverage (#MRZ / .all XYZ88 & Depth D) from Kongsberg .kmall or "
        "legacy .all files or batch folders."
    ),
    params=(
        ParamSpec(
            name="input_path",
            label="Input Kongsberg (.kmall / .all) File or Folder",
            kind="path_file_or_dir",
            required=True,
            file_filter="Kongsberg MBES Files (*.kmall *.all);;KMALL Files (*.kmall);;Legacy ALL Files (*.all);;All Files (*)",
            placeholder="Select a .kmall / .all file or a folder of Kongsberg MBES files...",
            help_text="Accepts a single .kmall / .all file or a folder searched recursively and merged in chronological order.",
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for extracted ASCII (.asvp, .txt, .csv) outputs...",
        ),
        ParamSpec(
            name="extract_svp",
            label="Extract SVP Profiles (.asvp)",
            kind="bool",
            default=True,
            help_text="Extracts unique #SVP casts to Kongsberg .asvp (plus CTD CSV when Temp/Salinity are present).",
        ),
        ParamSpec(
            name="extract_position",
            label="Extract Primary & Secondary Position",
            kind="bool",
            default=True,
            help_text="Extracts #SPO sensors to Qinsy-ready UTM .txt (auto-projected via pyproj) and full Lat/Lon CSV.",
        ),
        ParamSpec(
            name="extract_heading",
            label="Extract Primary & Secondary Heading",
            kind="bool",
            default=True,
            help_text="Extracts #SKM sensors to Qinsy-ready 2-column Heading .txt and full Attitude CSV.",
        ),
        ParamSpec(
            name="extract_motion",
            label="Extract Primary & Secondary Motion (Roll/Pitch/Heave)",
            kind="bool",
            default=True,
            help_text="Extracts #SKM sensors to ASCII .txt (Datetime, Roll, Pitch, Heave) for motion QC / System Comparison.",
        ),
        ParamSpec(
            name="extract_runtime",
            label="Extract MBS Runtime Parameters (HTML + Markdown)",
            kind="bool",
            default=True,
            help_text="Extracts Kongsberg #IOP runtime parameters grouped by ping/time intervals into HTML and Markdown tables.",
        ),
        ParamSpec(
            name="extract_coverage",
            label="Extract MBES Swath Coverage for Map (#MRZ / XYZ88)",
            kind="bool",
            default=False,
            help_text=(
                "Decodes #MRZ (.kmall) or XYZ88/Depth D (.all) valid detections to plot "
                "combined and per-RX achieved swath coverage limits on the Leaflet Track Map "
                "and add swath statistics to the summary (disabled by default for faster scans)."
            ),
        ),
        ParamSpec(
            name="resample_1hz",
            label="Resample Position, Heading & Motion to 1 Hz",
            kind="bool",
            default=True,
            help_text="Interpolates sub-second #SPO and 100 Hz #SKM timestamps to whole UTC seconds for 1 Hz PPP matching.",
        ),
        ParamSpec(
            name="save_map",
            label="Vessel Track Map HTML (Leaflet)",
            kind="bool",
            default=True,
            help_text=(
                "Export interactive Leaflet HTML map showing vessel navigation track "
                "polyline(s), optional per-RX MBES coverage, and extracted SVP casts "
                "(works standalone without exporting Position ASCII files)."
            ),
        ),
        ParamSpec(
            name="save_motion_html",
            label="Interactive Motion Plot HTML (Roll / Pitch / Heave)",
            kind="bool",
            default=True,
            help_text=(
                "Export interactive WebGL Plotly HTML time-series plot of Roll, Pitch, "
                "and Heave with summary statistics (works standalone without exporting "
                "Motion ASCII files)."
            ),
        ),
        ParamSpec(
            name="export_full_metadata",
            label="Also Export Full Metadata CSVs",
            kind="bool",
            default=True,
            advanced=True,
            help_text="Also writes Lat/Lon/Height/SOG/COG CSV, Roll/Pitch/Heave CSV, and SVP CTD CSV.",
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
            help_text="Embeds Plotly.js inside Motion HTML so it opens without internet access.",
        ),
    ),
    runner=_run_kmall_extractor_tool,
    project_exclude=frozenset({"input_path", "output_folder"}),
)


def _opt_float(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", ".")
    if not text:
        return None
    return float(text)


def _run_timeseries_qc_tool(
    values: dict[str, Any],
    log: LogCallback,
    progress: ProgressCallback,
    cancel_event: threading.Event,
) -> ToolRunOutput:
    input_path = _opt_path(values.get("input_path"))
    output_folder = _opt_path(values.get("output_folder"))
    if input_path is None:
        raise ValueError("Please select an input ASCII/CSV time-series file.")
    if output_folder is None:
        raise ValueError("Please select an output folder.")

    raw_cols = values.get("data_columns")
    if isinstance(raw_cols, (list, tuple)):
        data_columns = tuple(str(c).strip() for c in raw_cols if str(c).strip())
    elif isinstance(raw_cols, str) and raw_cols.strip():
        data_columns = tuple(c.strip() for c in raw_cols.split(",") if c.strip())
    else:
        data_columns = ()

    raw_dt = str(values.get("datetime_column") or "").strip()
    if raw_dt.lower() in {"auto", "auto-detect"}:
        raw_dt = ""

    raw_layout = str(values.get("layout_mode") or "Stacked").strip()
    layout_mode: LayoutMode = (
        "Overlay" if raw_layout.lower() == "overlay" else "Stacked"
    )

    raw_start = values.get("start_time")
    raw_end = values.get("end_time")
    start_dt = (
        datetime.fromisoformat(str(raw_start))
        if raw_start and str(raw_start).strip()
        else None
    )
    end_dt = (
        datetime.fromisoformat(str(raw_end))
        if raw_end and str(raw_end).strip()
        else None
    )

    raw_header_row = values.get("header_row")
    header_row = 1 if raw_header_row is None else int(raw_header_row)
    config = TimeSeriesQcConfig(
        input_path=input_path,
        output_folder=output_folder,
        datetime_column=raw_dt,
        data_columns=data_columns,
        layout_mode=layout_mode,
        show_mean=bool(values.get("show_mean", True)),
        show_1sigma=bool(values.get("show_1sigma", True)),
        show_2sigma=bool(values.get("show_2sigma", True)),
        lower_limit=_opt_float(values.get("lower_limit")),
        upper_limit=_opt_float(values.get("upper_limit")),
        highlight_exceedances=bool(values.get("highlight_exceedances", True)),
        break_gaps=bool(values.get("break_gaps", True)),
        rolling_window=int(values.get("rolling_window") or 0),
        include_histogram=bool(values.get("include_histogram", False)),
        save_csv=bool(values.get("save_csv", True)),
        offline_html=bool(values.get("offline_html", True)),
        header_row=header_row,
        value_start_row=int(values.get("value_start_row") or 2),
        separator=str(values.get("separator") or ""),
        start_time=start_dt,
        end_time=end_dt,
        title=str(values.get("title") or ""),
        vessel=str(values.get("vessel") or ""),
        project_name=str(values.get("project_name") or ""),
        client_name=str(values.get("client_name") or ""),
    )

    result = run_timeseries_qc(
        config,
        log=log,
        progress=progress,
        cancel_event=cancel_event,
    )
    col_names = ", ".join(st.column for st in result.column_stats)
    return ToolRunOutput(
        output_folder=result.output_folder,
        summary=(
            f"QC plotted {len(result.column_stats)} column(s) ({col_names}) — "
            f"{result.row_count:,} rows @ {result.frequency.frequency_hz:.2f} Hz."
        ),
        primary_html=result.html_file,
        primary_csv=result.csv_file,
    )


TIMESERIES_QC_TOOL = ToolSpec(
    tool_id="timeseries_qc",
    name="Time-Series QC",
    category="General QC",
    description=(
        "Quick interactive Data QC for any delimited ASCII/CSV time-series file: "
        "auto-detects headers and datetime column, plots one or multiple selected columns "
        "with basic statistics, ±1σ/±2σ bands, custom upper/lower accuracy limits, exceedance "
        "highlighting, time-gap breaks, rolling mean, and optional distribution histograms."
    ),
    params=(
        ParamSpec(
            name="input_path",
            label="Input ASCII / CSV File",
            kind="file",
            required=True,
            file_filter="ASCII / CSV Files (*.csv *.txt *.log *.dat);;All Files (*)",
            placeholder="Select or drop any delimited ASCII / CSV time-series file...",
            help_text="Auto-detects delimiter (comma, tab, semicolon, whitespace) and loads column headers.",
        ),
        ParamSpec(
            name="output_folder",
            label="Output Folder",
            kind="folder",
            required=True,
            placeholder="Select folder for interactive HTML plot and optional CSV...",
        ),
        ParamSpec(
            name="datetime_column",
            label="Datetime Column",
            kind="column_select",
            default="Auto-detect",
            source_file_param="input_path",
            persist=False,
            help_text="Auto-detected from the input file header; override if needed.",
        ),
        ParamSpec(
            name="data_columns",
            label="Data Columns to Plot",
            kind="column_multi_select",
            default=(),
            source_file_param="input_path",
            persist=False,
            help_text="Select one or multiple numeric columns to plot (leave all unchecked to plot all numeric columns).",
        ),
        ParamSpec(
            name="layout_mode",
            label="Multi-Column Layout",
            kind="enum",
            default="Stacked",
            choices=("Stacked", "Overlay"),
            help_text="Stacked = synchronized subplot per column (best for mixed units); Overlay = single combined plot.",
        ),
        ParamSpec(
            name="show_1sigma",
            label="Show ±1σ Limits",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="show_2sigma",
            label="Show ±2σ Limits (95%)",
            kind="bool",
            default=True,
        ),
        ParamSpec(
            name="lower_limit",
            label="Lower Accuracy Limit (blank = off)",
            kind="optional_float",
            default=None,
            placeholder="Blank = off (e.g. -0.05)",
            help_text="Optional horizontal lower specification/accuracy line (supports 0.0 and negative values).",
        ),
        ParamSpec(
            name="upper_limit",
            label="Upper Accuracy Limit (blank = off)",
            kind="optional_float",
            default=None,
            placeholder="Blank = off (e.g. 0.05)",
            help_text="Optional horizontal upper specification/accuracy line.",
        ),
        ParamSpec(
            name="highlight_exceedances",
            label="Highlight Out-of-Limit Points",
            kind="bool",
            default=True,
            help_text="Marks samples outside active user limits (or ±2σ / ±1σ) in red and reports % in-spec.",
        ),
        ParamSpec(
            name="include_histogram",
            label="Include Distribution Histograms",
            kind="bool",
            default=False,
            help_text="Adds side-by-side (Stacked) or bottom (Overlay) value distribution histograms.",
        ),
        ParamSpec(
            name="rolling_window",
            label="Rolling Mean Window (samples, 0 = off)",
            kind="int",
            default=0,
            min_value=0,
            max_value=10000,
            help_text="Centered moving-average window size to reveal slow drift beneath noise (0 disables).",
        ),
        ParamSpec(
            name="save_csv",
            label="Export Statistics CSV",
            kind="bool",
            default=True,
        ),
        # Advanced options
        ParamSpec(
            name="show_mean",
            label="Show Mean Line",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="break_gaps",
            label="Break Lines Across Time Gaps (> 5× median dt)",
            kind="bool",
            default=True,
            advanced=True,
        ),
        ParamSpec(
            name="header_row",
            label="Header Row (1-based, 0 = none)",
            kind="int",
            default=1,
            min_value=0,
            max_value=500,
            advanced=True,
        ),
        ParamSpec(
            name="value_start_row",
            label="Data Start Row (1-based)",
            kind="int",
            default=2,
            min_value=1,
            max_value=500,
            advanced=True,
        ),
        ParamSpec(
            name="separator",
            label="Delimiter Override (blank = auto)",
            kind="str",
            default="",
            placeholder="Auto-detect (or ',', ';', '\\t', 'space')",
            advanced=True,
        ),
        ParamSpec(
            name="start_time",
            label="Filter Start Time (UTC)",
            kind="datetime",
            default=None,
            advanced=True,
            persist=False,
        ),
        ParamSpec(
            name="end_time",
            label="Filter End Time (UTC)",
            kind="datetime",
            default=None,
            advanced=True,
            persist=False,
        ),
        ParamSpec(
            name="title",
            label="Plot Title (blank = auto)",
            kind="str",
            default="",
            placeholder="Default: Time-Series Data QC — <filename>",
            advanced=True,
        ),
        ParamSpec(
            name="vessel",
            label="Vessel",
            kind="enum",
            default=VESSEL_LIST[0],
            choices=VESSEL_LIST,
            advanced=True,
        ),
        ParamSpec(
            name="project_name",
            label="Project Name",
            kind="str",
            default="",
            advanced=True,
        ),
        ParamSpec(
            name="client_name",
            label="Client Name",
            kind="str",
            default="",
            advanced=True,
        ),
        ParamSpec(
            name="offline_html",
            label="Offline Self-Contained HTML",
            kind="bool",
            default=True,
            advanced=True,
        ),
    ),
    runner=_run_timeseries_qc_tool,
    project_exclude=frozenset(
        {
            "input_path",
            "output_folder",
            "datetime_column",
            "data_columns",
            "start_time",
            "end_time",
            "vessel",
            "project_name",
            "client_name",
        }
    ),
)

REGISTERED_TOOLS: tuple[ToolSpec, ...] = (
    SVP_REPORT_TOOL,
    SVP_COMPARISON_TOOL,
    DGNSS_VERIFICATION_TOOL,
    HEADING_VERIFICATION_TOOL,
    SYSTEM_COMPARISON_TOOL,
    TIMESERIES_QC_TOOL,
    WEATHER_PLOTS_TOOL,
    KMALL_EXTRACTOR_TOOL,
)
