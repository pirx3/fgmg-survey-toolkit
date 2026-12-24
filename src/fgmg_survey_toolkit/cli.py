"""Batch-friendly Typer CLI for FGMG Survey Toolkit with shared TOML project configs."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import typer

from fgmg_survey_toolkit import __version__
from fgmg_survey_toolkit.core.models import VESSEL_LIST, SvpReportConfig
from fgmg_survey_toolkit.core.project import ProjectConfig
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

app = typer.Typer(
    name="fgmg-survey",
    help="FGMG Survey Toolkit CLI — hydrographic QC, Kongsberg MBES (.kmall / .all) extraction & reporting (single files, batch folders, TOML projects).",
    no_args_is_help=True,
)
DEFAULT_LEAP_SECONDS = 18
project_app = typer.Typer(
    name="project",
    help="Manage FGMG Survey Toolkit TOML project configuration files.",
    no_args_is_help=True,
)
app.add_typer(project_app, name="project")

# Shared Typer Annotated option aliases across CLI commands
_ProjectFileOpt = Annotated[
    Path | None,
    typer.Option(
        "--project-file",
        "-p",
        exists=True,
        dir_okay=False,
        help="TOML project config file (CLI flags override project values).",
    ),
]
_VesselOpt = Annotated[
    str | None,
    typer.Option(
        "--vessel",
        help=f"Vessel name (e.g. {', '.join(VESSEL_LIST)}).",
    ),
]
_ProjectHeaderOpt = Annotated[
    str | None,
    typer.Option("--project", help="Project name for report header."),
]
_ClientHeaderOpt = Annotated[
    str | None,
    typer.Option("--client", help="Client name for report header."),
]
_ProjectShortOpt = Annotated[
    str | None,
    typer.Option("--project", help="Project name."),
]
_ClientShortOpt = Annotated[
    str | None,
    typer.Option("--client", help="Client name."),
]
_LocationOpt = Annotated[
    str | None,
    typer.Option("--location", help="Mobilization/survey location."),
]
_ReportTitleOpt = Annotated[
    str | None,
    typer.Option("--title", help="Report title."),
]
_CompanyLogoOpt = Annotated[
    Path | None,
    typer.Option("--company-logo", help="Optional path to company logo image."),
]
_ClientLogoOpt = Annotated[
    Path | None,
    typer.Option("--client-logo", help="Optional path to client logo image."),
]
_LeapSecondsOpt = Annotated[
    int | None,
    typer.Option("--leap-seconds", help="GPS − UTC leap seconds (default 18)."),
]
_StartIsoOpt = Annotated[
    str | None,
    typer.Option("--start", help="Optional inclusive start timestamp (ISO 8601)."),
]
_EndIsoOpt = Annotated[
    str | None,
    typer.Option("--end", help="Optional inclusive end timestamp (ISO 8601)."),
]
_RemoveZeroDepthOpt = Annotated[
    bool | None,
    typer.Option(
        "--remove-zero-depth/--keep-zero-depth",
        help="Filter out depth <= 0 m samples.",
    ),
]
_MaxDepthOpt = Annotated[
    float | None,
    typer.Option(
        "--max-depth",
        help="Optional maximum depth cutoff in meters (<= 0 disables cutoff).",
    ),
]
_PngImageOpt = Annotated[
    bool | None,
    typer.Option("--png/--no-png", help="Also export high-DPI PNG image."),
]
_CsvSummaryOpt = Annotated[
    bool | None,
    typer.Option("--csv/--no-csv", help="Export summary statistics CSV."),
]
_CsvMergedOpt = Annotated[
    bool | None,
    typer.Option("--csv/--no-csv", help="Export merged verification CSV."),
]
_HtmlPlotlyOpt = Annotated[
    bool | None,
    typer.Option("--html/--no-html", help="Export interactive Plotly HTML."),
]
_OfflineHtmlFullOpt = Annotated[
    bool | None,
    typer.Option(
        "--offline-html/--cdn-html",
        help="Bundle Plotly.js inside HTML (works offline) vs smaller CDN-linked HTML.",
    ),
]
_OfflineHtmlOpt = Annotated[
    bool | None,
    typer.Option(
        "--offline-html/--cdn-html",
        help="Bundle Plotly.js inside HTML (offline) vs CDN-linked HTML.",
    ),
]
_OfflineHtmlShortOpt = Annotated[
    bool | None,
    typer.Option("--offline-html/--cdn-html", help="Offline vs CDN Plotly HTML."),
]


def _console_log(level: str, message: str) -> None:
    color_map = {
        "info": None,
        "warning": typer.colors.YELLOW,
        "error": typer.colors.RED,
        "success": typer.colors.GREEN,
    }
    prefix = f"[{level.upper():7s}]"
    fg = color_map.get(level)
    if fg is not None:
        typer.secho(f"{prefix} {message}", fg=fg, err=(level == "error"))
    else:
        typer.echo(f"{prefix} {message}")


def _opt_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    return Path(text) if text else None


def _pick(cli_val: Any, defaults: dict[str, Any], key: str, fallback: Any) -> Any:
    if cli_val is not None:
        return cli_val
    if key in defaults and defaults[key] not in (None, ""):
        return defaults[key]
    return fallback


def _load_project_defaults(
    project_file: Path | None, tool_id: str
) -> tuple[ProjectConfig | None, dict[str, Any]]:
    if project_file is None:
        return None, {}
    proj_cfg = ProjectConfig.load(project_file)
    return proj_cfg, dict(proj_cfg.get_tool_settings(tool_id))


def _resolve_output_folder(
    out: Path | None, defaults: dict[str, Any], fallback: Path
) -> Path:
    proj_out = _opt_path(defaults.get("output_folder"))
    return (out or proj_out or fallback).resolve()


def _pick_positive_float(
    cli_val: float | None, defaults: dict[str, Any], key: str
) -> float | None:
    resolved = _pick(cli_val, defaults, key, None)
    if resolved is None:
        return None
    val = float(resolved)
    return val if val > 0 else None


def _pick_optional_float(
    cli_val: float | None, defaults: dict[str, Any], key: str
) -> float | None:
    if cli_val is not None:
        return cli_val
    raw = defaults.get(key)
    return float(raw) if raw not in (None, "") else None


def _parse_optional_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        _console_log("error", f"Invalid ISO-8601 timestamp: {exc}")
        raise typer.Exit(code=1) from exc


def _execute_cli_tool[T](runner: Callable[..., T], config: Any) -> T:
    try:
        return runner(config, log=_console_log)
    except Exception as exc:
        _console_log("error", str(exc))
        raise typer.Exit(code=1) from exc


def _print_standard_outputs(
    output_folder: Path,
    *,
    pdf_file: Path | None = None,
    pdf_files: Sequence[Path] = (),
    html_file: Path | None = None,
    html_files: Sequence[Path] = (),
    map_html_file: Path | None = None,
    csv_file: Path | None = None,
    png_file: Path | None = None,
    png_files: Sequence[Path] = (),
    csv_label: str = "CSV: ",
) -> None:
    typer.echo("")
    typer.secho(f"Output folder: {output_folder}", fg=typer.colors.CYAN, bold=True)
    if pdf_files:
        typer.echo(f"  PDFs ({len(pdf_files)}): {pdf_files[0]}")
    elif pdf_file is not None:
        typer.echo(f"  PDF:  {pdf_file}")
    if html_files:
        typer.echo(f"  HTML ({len(html_files)}): {html_files[0]}")
    elif html_file is not None:
        typer.echo(f"  HTML: {html_file}")
    if map_html_file is not None:
        typer.echo(f"  Map HTML: {map_html_file}")
    if csv_file is not None:
        typer.echo(f"  {csv_label} {csv_file}")
    if png_files:
        typer.echo(f"  PNGs ({len(png_files)}): {png_files[0]}")
    elif png_file is not None:
        typer.echo(f"  PNG:  {png_file}")


def _resolve_heading_baseline(
    baseline: str | None,
    proj_cfg: ProjectConfig | None,
    gnss_system: str | None,
    hdg_adjustment: float | None,
) -> tuple[str | None, float | None]:
    resolved_name = gnss_system
    resolved_adj = hdg_adjustment
    if baseline is None:
        return resolved_name, resolved_adj
    if proj_cfg is None:
        _console_log("error", "--baseline requires --project-file to be provided.")
        raise typer.Exit(code=1)
    matched = proj_cfg.find_baseline(baseline)
    if matched is None:
        available = ", ".join(b.name for b in proj_cfg.baselines) or "(none)"
        source_name = (
            proj_cfg.source_path.name
            if proj_cfg.source_path is not None
            else "project file"
        )
        _console_log(
            "error",
            f"Baseline '{baseline}' not found in {source_name}. Available: {available}",
        )
        raise typer.Exit(code=1)
    if resolved_name is None:
        resolved_name = matched.name
    if resolved_adj is None:
        resolved_adj = matched.hdg_adjustment_deg
        _console_log(
            "info",
            f"Using baseline '{matched.name}' → heading adjustment {resolved_adj:+.3f}°",
        )
    return resolved_name, resolved_adj


@app.command("svp-report")
def svp_report_cmd(
    input_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            resolve_path=True,
            help="Single SVP file (.unb/.asvp/.s01/.m1) OR folder searched recursively.",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <input>/svp_output).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    vessel: _VesselOpt = None,
    project: _ProjectHeaderOpt = None,
    client: _ClientHeaderOpt = None,
    title: _ReportTitleOpt = None,
    company_logo: _CompanyLogoOpt = None,
    client_logo: _ClientLogoOpt = None,
    individual_pdfs: Annotated[
        bool | None,
        typer.Option(
            "--individual-pdfs/--combined-pdf",
            help="Also write one individual PDF/HTML per cast alongside the combined report.",
        ),
    ] = None,
    png: Annotated[
        bool | None,
        typer.Option("--png/--no-png", help="Also export high-DPI PNG per cast."),
    ] = None,
    csv: _CsvSummaryOpt = None,
    html: Annotated[
        bool | None,
        typer.Option("--html/--no-html", help="Export interactive Plotly HTML report."),
    ] = None,
    save_map: Annotated[
        bool | None,
        typer.Option(
            "--map/--no-map",
            help="Export interactive Leaflet + OpenSeaMap HTML of SVP cast locations.",
        ),
    ] = None,
    offline_html: _OfflineHtmlFullOpt = None,
    remove_zero_depth: _RemoveZeroDepthOpt = None,
    max_depth: _MaxDepthOpt = None,
    preset: Annotated[
        Path | None,
        typer.Option(
            "--preset",
            exists=True,
            dir_okay=False,
            help="Legacy JSON preset file (use --project-file for TOML projects).",
        ),
    ] = None,
) -> None:
    """Generate A4 PDF, optional PNG, CSV statistics, and interactive HTML SVP reports."""
    _, defaults = _load_project_defaults(project_file, "svp_report")
    if preset is not None:
        defaults.update(SvpReportConfig.load_preset(preset))

    default_out = (
        input_path / "svp_output"
        if input_path.is_dir()
        else input_path.parent / "svp_output"
    )
    output_folder = _resolve_output_folder(out, defaults, default_out)
    resolved_max_depth = _pick_positive_float(max_depth, defaults, "max_depth")

    config = SvpReportConfig(
        input_path=input_path,
        output_folder=output_folder,
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        title=str(_pick(title, defaults, "title", "Sound Velocity Profile Report")),
        company_logo=_opt_path(_pick(company_logo, defaults, "company_logo", None)),
        client_logo=_opt_path(_pick(client_logo, defaults, "client_logo", None)),
        individual_pdfs=bool(
            _pick(individual_pdfs, defaults, "individual_pdfs", False)
        ),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        save_map=bool(_pick(save_map, defaults, "save_map", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
        remove_zero_depth=bool(
            _pick(remove_zero_depth, defaults, "remove_zero_depth", True)
        ),
        max_depth=resolved_max_depth,
    )

    result = _execute_cli_tool(run_svp_report, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_files=result.pdf_files,
        html_files=result.html_files,
        map_html_file=result.map_html_file,
        csv_file=result.csv_file,
        png_files=result.png_files,
        csv_label="CSV:",
    )


@app.command("svp-compare")
def svp_compare_cmd(
    primary_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Primary SVP cast file (.unb, .asvp, .s01, .m1).",
        ),
    ],
    secondary_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Secondary SVP cast file (.unb, .asvp, .s01, .m1).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <primary>/svp_comparison).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    vessel: _VesselOpt = None,
    project: _ProjectHeaderOpt = None,
    client: _ClientHeaderOpt = None,
    title: _ReportTitleOpt = None,
    company_logo: _CompanyLogoOpt = None,
    client_logo: _ClientLogoOpt = None,
    residuals: Annotated[
        bool | None,
        typer.Option(
            "--residuals/--no-residuals",
            help="Overlay/show SV residuals (Primary - Secondary).",
        ),
    ] = None,
    png: _PngImageOpt = None,
    csv: Annotated[
        bool | None,
        typer.Option("--csv/--no-csv", help="Export depth/residual CSV table."),
    ] = None,
    html: Annotated[
        bool | None,
        typer.Option("--html/--no-html", help="Export interactive Plotly HTML plot."),
    ] = None,
    offline_html: _OfflineHtmlFullOpt = None,
    remove_zero_depth: _RemoveZeroDepthOpt = None,
    max_depth: _MaxDepthOpt = None,
) -> None:
    """Compare two SVP casts (.unb/.asvp/.s01/.m1) and generate PDF, CSV, PNG, and HTML."""
    _, defaults = _load_project_defaults(project_file, "svp_comparison")
    output_folder = _resolve_output_folder(
        out, defaults, primary_file.parent / "svp_comparison"
    )
    resolved_max_depth = _pick_positive_float(max_depth, defaults, "max_depth")

    config = SvpComparisonConfig(
        primary_path=primary_file,
        secondary_path=secondary_file,
        output_folder=output_folder,
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        title=str(_pick(title, defaults, "title", "Sound Velocity Profile Comparison")),
        company_logo=_opt_path(_pick(company_logo, defaults, "company_logo", None)),
        client_logo=_opt_path(_pick(client_logo, defaults, "client_logo", None)),
        plot_residuals=bool(_pick(residuals, defaults, "plot_residuals", True)),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
        remove_zero_depth=bool(
            _pick(remove_zero_depth, defaults, "remove_zero_depth", True)
        ),
        max_depth=resolved_max_depth,
    )

    result = _execute_cli_tool(run_svp_comparison, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_file=result.pdf_file,
        html_file=result.html_file,
        csv_file=result.csv_file,
        png_file=result.png_file,
    )


@app.command("dgnss-verify")
def dgnss_verify_cmd(
    observed_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Observed GNSS file (.txt, .pos, .csv).",
        ),
    ],
    reference_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Reference GNSS PPP file (.pos, Inertial Explorer .txt, or Qinsy .txt).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <observed>/dgnss_verification).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    observed_name: Annotated[
        str | None,
        typer.Option("--observed-name", help="Observed GNSS system label."),
    ] = None,
    reference_name: Annotated[
        str | None,
        typer.Option("--reference-name", help="Reference GNSS system label."),
    ] = None,
    observed_ts: Annotated[
        str | None,
        typer.Option("--observed-ts", help="Observed time system ('UTC' or 'GPS')."),
    ] = None,
    reference_ts: Annotated[
        str | None,
        typer.Option("--reference-ts", help="Reference time system ('GPS' or 'UTC')."),
    ] = None,
    vessel: _VesselOpt = None,
    location: _LocationOpt = None,
    project: _ProjectHeaderOpt = None,
    client: _ClientHeaderOpt = None,
    company_logo: _CompanyLogoOpt = None,
    client_logo: _ClientLogoOpt = None,
    histogram: Annotated[
        bool | None,
        typer.Option(
            "--histogram/--no-histogram",
            help="Include marginal dE/dN histograms around the Delta scatter plot.",
        ),
    ] = None,
    dynamic: Annotated[
        bool | None,
        typer.Option(
            "--dynamic/--static",
            help="Dynamic mode (N/A absolute stats; delta-only outlier filter).",
        ),
    ] = None,
    remove_outliers: Annotated[
        bool | None,
        typer.Option(
            "--remove-outliers/--keep-outliers",
            help="Filter observations outside ±2σ.",
        ),
    ] = None,
    leap_seconds: _LeapSecondsOpt = None,
    start_time: _StartIsoOpt = None,
    end_time: _EndIsoOpt = None,
    plot_margin: Annotated[
        float | None,
        typer.Option("--plot-margin", help="Axis margin fraction (default 0.1)."),
    ] = None,
    kmall_sensor: Annotated[
        str | None,
        typer.Option(
            "--kmall-sensor",
            help="Kongsberg (.kmall / .all) position sensor (e.g. 'Primary (Active)', 'Secondary (Passive)', '0', '1', '2').",
        ),
    ] = None,
    kmall_1hz: Annotated[
        bool | None,
        typer.Option(
            "--kmall-1hz/--kmall-native-rate",
            help="Resample Kongsberg (.kmall / .all) position timestamps to whole-second 1 Hz (default True).",
        ),
    ] = None,
    png: _PngImageOpt = None,
    csv: _CsvMergedOpt = None,
    html: _HtmlPlotlyOpt = None,
    offline_html: _OfflineHtmlOpt = None,
) -> None:
    """Verify Observed GNSS against Reference PPP positions (unified static/dynamic/histogram)."""
    _, defaults = _load_project_defaults(project_file, "dgnss_verification")
    output_folder = _resolve_output_folder(
        out, defaults, observed_file.parent / "dgnss_verification"
    )

    config = DgnssVerificationConfig(
        observed_path=observed_file,
        reference_path=reference_file,
        output_folder=output_folder,
        observed_name=str(
            _pick(observed_name, defaults, "observed_name", "Observed GNSS")
        ),
        reference_name=str(
            _pick(reference_name, defaults, "reference_name", "Reference GNSS PPP")
        ),
        observed_time_system=str(
            _pick(observed_ts, defaults, "observed_time_system", "UTC")
        ),
        reference_time_system=str(
            _pick(reference_ts, defaults, "reference_time_system", "GPS")
        ),
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        location=str(_pick(location, defaults, "location", "")),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        company_logo=_opt_path(_pick(company_logo, defaults, "company_logo", None)),
        client_logo=_opt_path(_pick(client_logo, defaults, "client_logo", None)),
        dynamic=bool(_pick(dynamic, defaults, "dynamic", False)),
        include_histogram=bool(_pick(histogram, defaults, "include_histogram", False)),
        plot_margin=float(_pick(plot_margin, defaults, "plot_margin", 0.1)),
        leap_seconds=int(
            _pick(leap_seconds, defaults, "leap_seconds", DEFAULT_LEAP_SECONDS)
        ),
        start_time=start_time,
        end_time=end_time,
        remove_outliers=bool(
            _pick(remove_outliers, defaults, "remove_outliers", False)
        ),
        kmall_position_sensor=str(
            _pick(kmall_sensor, defaults, "kmall_position_sensor", "Primary (Active)")
        ),
        kmall_resample_1hz=bool(_pick(kmall_1hz, defaults, "kmall_resample_1hz", True)),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
    )

    result = _execute_cli_tool(run_dgnss_verification, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_file=result.pdf_file,
        html_file=result.html_file,
        csv_file=result.csv_file,
        png_file=result.png_file,
    )


@app.command("heading-verify")
def heading_verify_cmd(
    position_antenna_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Primary / Position Antenna GNSS PPP file (.pos, Inertial Explorer .txt, POS MV .txt).",
        ),
    ],
    vector_antenna_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Secondary / Vector Antenna GNSS PPP file (.pos, Inertial Explorer .txt, POS MV .txt).",
        ),
    ],
    observed_heading_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Observed Heading file (Qinsy 2-col .txt/.csv or POS MV .txt).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <observed>/heading_verification).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    baseline: Annotated[
        str | None,
        typer.Option(
            "--baseline",
            "-b",
            help="Named antenna baseline from --project-file (auto-fills heading adjustment).",
        ),
    ] = None,
    hdg_adjustment: Annotated[
        float | None,
        typer.Option(
            "--hdg-adjustment",
            help="Antenna heading adjustment in degrees (overrides --baseline).",
        ),
    ] = None,
    gnss_system: Annotated[
        str | None,
        typer.Option("--gnss-system", help="Reference GNSS baseline label."),
    ] = None,
    hdg_system: Annotated[
        str | None,
        typer.Option("--hdg-system", help="Observed Heading / Gyro system label."),
    ] = None,
    reference_ts: Annotated[
        str | None,
        typer.Option(
            "--reference-ts", help="Reference GNSS time system ('GPS' or 'UTC')."
        ),
    ] = None,
    observed_ts: Annotated[
        str | None,
        typer.Option(
            "--observed-ts", help="Observed heading time system ('UTC' or 'GPS')."
        ),
    ] = None,
    vessel: _VesselOpt = None,
    location: _LocationOpt = None,
    project: _ProjectHeaderOpt = None,
    client: _ClientHeaderOpt = None,
    company_logo: _CompanyLogoOpt = None,
    client_logo: _ClientLogoOpt = None,
    dynamic: Annotated[
        bool | None,
        typer.Option("--dynamic/--static", help="Dynamic heading verification mode."),
    ] = None,
    remove_outliers: Annotated[
        bool | None,
        typer.Option(
            "--remove-outliers/--keep-outliers",
            help="Filter GNSS antenna positions outside ±2σ (static mode).",
        ),
    ] = None,
    leap_seconds: _LeapSecondsOpt = None,
    start_time: _StartIsoOpt = None,
    end_time: _EndIsoOpt = None,
    kmall_sensor: Annotated[
        str | None,
        typer.Option(
            "--kmall-sensor",
            help="Kongsberg (.kmall / .all) heading sensor (e.g. 'Primary (Active)', 'Secondary (Passive)', '0', '1').",
        ),
    ] = None,
    kmall_1hz: Annotated[
        bool | None,
        typer.Option(
            "--kmall-1hz/--kmall-native-rate",
            help="Resample Kongsberg (.kmall / .all) heading to whole-second 1 Hz (default True).",
        ),
    ] = None,
    png: _PngImageOpt = None,
    csv: _CsvMergedOpt = None,
    html: _HtmlPlotlyOpt = None,
    offline_html: _OfflineHtmlOpt = None,
) -> None:
    """Verify Observed Heading against dual-antenna GNSS PPP True Heading."""
    proj_cfg, defaults = _load_project_defaults(project_file, "heading_verification")
    resolved_baseline_name, resolved_adj = _resolve_heading_baseline(
        baseline, proj_cfg, gnss_system, hdg_adjustment
    )
    output_folder = _resolve_output_folder(
        out, defaults, observed_heading_file.parent / "heading_verification"
    )

    config = HeadingVerificationConfig(
        position_antenna_path=position_antenna_file,
        vector_antenna_path=vector_antenna_file,
        observed_heading_path=observed_heading_file,
        output_folder=output_folder,
        gnss_system_name=str(
            _pick(
                resolved_baseline_name,
                defaults,
                "gnss_system_name",
                "Trimble-Along GNSS",
            )
        ),
        hdg_system_name=str(
            _pick(hdg_system, defaults, "hdg_system_name", "Observed Gyro")
        ),
        heading_adjustment_deg=float(
            _pick(resolved_adj, defaults, "heading_adjustment_deg", 0.0)
        ),
        reference_time_system=str(
            _pick(reference_ts, defaults, "reference_time_system", "GPS")
        ),
        observed_hdg_time_system=str(
            _pick(observed_ts, defaults, "observed_hdg_time_system", "UTC")
        ),
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        location=str(_pick(location, defaults, "location", "")),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        company_logo=_opt_path(_pick(company_logo, defaults, "company_logo", None)),
        client_logo=_opt_path(_pick(client_logo, defaults, "client_logo", None)),
        dynamic=bool(_pick(dynamic, defaults, "dynamic", False)),
        leap_seconds=int(
            _pick(leap_seconds, defaults, "leap_seconds", DEFAULT_LEAP_SECONDS)
        ),
        start_time=start_time,
        end_time=end_time,
        remove_outliers=bool(
            _pick(remove_outliers, defaults, "remove_outliers", False)
        ),
        kmall_heading_sensor=str(
            _pick(kmall_sensor, defaults, "kmall_heading_sensor", "Primary (Active)")
        ),
        kmall_resample_1hz=bool(_pick(kmall_1hz, defaults, "kmall_resample_1hz", True)),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
    )

    result = _execute_cli_tool(run_heading_verification, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_file=result.pdf_file,
        html_file=result.html_file,
        csv_file=result.csv_file,
        png_file=result.png_file,
    )


@app.command("system-compare")
def system_compare_cmd(
    main_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Main System delimited ASCII/CSV file.",
        ),
    ],
    reference_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Reference System delimited ASCII/CSV file.",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <main>/system_comparison).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    main_name: Annotated[
        str | None, typer.Option("--main-name", help="Main system label.")
    ] = None,
    reference_name: Annotated[
        str | None, typer.Option("--ref-name", help="Reference system label.")
    ] = None,
    main_adj: Annotated[
        float | None, typer.Option("--main-adj", help="Offset added to Main values.")
    ] = None,
    ref_adj: Annotated[
        float | None,
        typer.Option("--ref-adj", help="Offset added to Reference values."),
    ] = None,
    main_ts: Annotated[
        str | None, typer.Option("--main-ts", help="Main time system ('UTC' or 'GPS').")
    ] = None,
    ref_ts: Annotated[
        str | None,
        typer.Option("--ref-ts", help="Reference time system ('UTC' or 'GPS')."),
    ] = None,
    main_header_row: Annotated[
        int | None, typer.Option("--main-header-row", help="1-based header row.")
    ] = None,
    main_value_row: Annotated[
        int | None, typer.Option("--main-value-row", help="1-based first data row.")
    ] = None,
    main_dt_col: Annotated[
        int | None, typer.Option("--main-dt-col", help="1-based datetime column.")
    ] = None,
    main_val_col: Annotated[
        int | None, typer.Option("--main-val-col", help="1-based value column.")
    ] = None,
    ref_header_row: Annotated[
        int | None, typer.Option("--ref-header-row", help="1-based header row.")
    ] = None,
    ref_value_row: Annotated[
        int | None, typer.Option("--ref-value-row", help="1-based first data row.")
    ] = None,
    ref_dt_col: Annotated[
        int | None, typer.Option("--ref-dt-col", help="1-based datetime column.")
    ] = None,
    ref_val_col: Annotated[
        int | None, typer.Option("--ref-val-col", help="1-based value column.")
    ] = None,
    vessel: _VesselOpt = None,
    location: Annotated[
        str | None, typer.Option("--location", help="Location.")
    ] = None,
    project: _ProjectShortOpt = None,
    client: _ClientShortOpt = None,
    title: _ReportTitleOpt = None,
    company_logo: Annotated[
        Path | None, typer.Option("--company-logo", help="Company logo image.")
    ] = None,
    client_logo: Annotated[
        Path | None, typer.Option("--client-logo", help="Client logo image.")
    ] = None,
    leap_seconds: Annotated[
        int | None, typer.Option("--leap-seconds", help="GPS − UTC leap seconds.")
    ] = None,
    start_time: Annotated[
        str | None,
        typer.Option("--start", help="Optional inclusive start ISO timestamp."),
    ] = None,
    end_time: Annotated[
        str | None, typer.Option("--end", help="Optional inclusive end ISO timestamp.")
    ] = None,
    remove_outliers: Annotated[
        bool | None,
        typer.Option("--remove-outliers/--keep-outliers", help="Filter outside ±2σ."),
    ] = None,
    png: Annotated[
        bool | None, typer.Option("--png/--no-png", help="Export high-DPI PNG.")
    ] = None,
    csv: Annotated[
        bool | None, typer.Option("--csv/--no-csv", help="Export merged CSV.")
    ] = None,
    html: Annotated[
        bool | None, typer.Option("--html/--no-html", help="Export interactive HTML.")
    ] = None,
    offline_html: _OfflineHtmlShortOpt = None,
) -> None:
    """Compare any two delimited ASCII/CSV time-series files."""
    _, defaults = _load_project_defaults(project_file, "system_comparison")
    output_folder = _resolve_output_folder(
        out, defaults, main_file.parent / "system_comparison"
    )

    config = SystemComparisonConfig(
        main_path=main_file,
        reference_path=reference_file,
        output_folder=output_folder,
        main_name=str(_pick(main_name, defaults, "main_name", "Main System")),
        reference_name=str(
            _pick(reference_name, defaults, "reference_name", "Reference System")
        ),
        main_adjustment=float(_pick(main_adj, defaults, "main_adjustment", 0.0)),
        reference_adjustment=float(
            _pick(ref_adj, defaults, "reference_adjustment", 0.0)
        ),
        main_time_system=str(_pick(main_ts, defaults, "main_time_system", "UTC")),
        reference_time_system=str(
            _pick(ref_ts, defaults, "reference_time_system", "UTC")
        ),
        main_header_row=int(_pick(main_header_row, defaults, "main_header_row", 1)),
        main_value_row=int(_pick(main_value_row, defaults, "main_value_row", 2)),
        main_datetime_col=int(_pick(main_dt_col, defaults, "main_datetime_col", 1)),
        main_value_col=int(_pick(main_val_col, defaults, "main_value_col", 2)),
        reference_header_row=int(
            _pick(ref_header_row, defaults, "reference_header_row", 1)
        ),
        reference_value_row=int(
            _pick(ref_value_row, defaults, "reference_value_row", 2)
        ),
        reference_datetime_col=int(
            _pick(ref_dt_col, defaults, "reference_datetime_col", 1)
        ),
        reference_value_col=int(_pick(ref_val_col, defaults, "reference_value_col", 2)),
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        location=str(_pick(location, defaults, "location", "")),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        title=str(_pick(title, defaults, "title", "System Comparison Report")),
        company_logo=_opt_path(_pick(company_logo, defaults, "company_logo", None)),
        client_logo=_opt_path(_pick(client_logo, defaults, "client_logo", None)),
        leap_seconds=int(
            _pick(leap_seconds, defaults, "leap_seconds", DEFAULT_LEAP_SECONDS)
        ),
        start_time=start_time,
        end_time=end_time,
        remove_outliers=bool(
            _pick(remove_outliers, defaults, "remove_outliers", False)
        ),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
    )

    result = _execute_cli_tool(run_system_comparison, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_file=result.pdf_file,
        html_file=result.html_file,
        csv_file=result.csv_file,
        png_file=result.png_file,
    )


@app.command("weather-plots")
def weather_plots_cmd(
    excel_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="BOL-Weather Excel workbook (.xlsx).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <excel>/weather_plots).",
        ),
    ] = None,
    project_file: _ProjectFileOpt = None,
    sheet: Annotated[
        str | None,
        typer.Option("--sheet", help="Excel worksheet name (default 'BOL-Weather')."),
    ] = None,
    interval: Annotated[
        float | None,
        typer.Option("--interval", help="Recording interval in hours (default 6.0)."),
    ] = None,
    segment: Annotated[
        str | None, typer.Option("--segment", help="Optional segment filter.")
    ] = None,
    start_date: Annotated[
        str | None,
        typer.Option("--start", help="Optional inclusive start date (YYYY-MM-DD)."),
    ] = None,
    end_date: Annotated[
        str | None,
        typer.Option("--end", help="Optional inclusive end date (YYYY-MM-DD)."),
    ] = None,
    vessel: _VesselOpt = None,
    project: _ProjectShortOpt = None,
    client: _ClientShortOpt = None,
    palette: Annotated[
        str | None,
        typer.Option("--palette", help="Matplotlib colormap name (default 'inferno')."),
    ] = None,
    pdf: Annotated[
        bool | None,
        typer.Option("--pdf/--no-pdf", help="Export combined multi-page PDF."),
    ] = None,
    png: Annotated[
        bool | None, typer.Option("--png/--no-png", help="Export individual PNG plots.")
    ] = None,
    csv: Annotated[
        bool | None,
        typer.Option("--csv/--no-csv", help="Export Wind Force Shares CSV."),
    ] = None,
    html: Annotated[
        bool | None,
        typer.Option("--html/--no-html", help="Export interactive HTML dashboard."),
    ] = None,
    offline_html: _OfflineHtmlShortOpt = None,
) -> None:
    """Generate wind roses, Wind Force Shares, sea state, temp/pressure, and wind speed plots from BOL .xlsx."""
    _, defaults = _load_project_defaults(project_file, "weather_plots")
    output_folder = _resolve_output_folder(
        out, defaults, excel_file.parent / "weather_plots"
    )

    config = WeatherPlotsConfig(
        excel_path=excel_file,
        output_folder=output_folder,
        sheet_name=str(_pick(sheet, defaults, "sheet_name", "BOL-Weather")),
        recording_interval_hours=float(
            _pick(interval, defaults, "recording_interval_hours", 6.0)
        ),
        segment=str(_pick(segment, defaults, "segment", "")),
        start_date=start_date,
        end_date=end_date,
        vessel=str(_pick(vessel, defaults, "vessel", VESSEL_LIST[0])),
        project_name=str(_pick(project, defaults, "project_name", "")),
        client_name=str(_pick(client, defaults, "client_name", "")),
        palette=str(_pick(palette, defaults, "palette", "inferno")),
        save_pdf=bool(_pick(pdf, defaults, "save_pdf", True)),
        save_png=bool(_pick(png, defaults, "save_png", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        save_html=bool(_pick(html, defaults, "save_html", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
    )

    result = _execute_cli_tool(run_weather_plots, config)
    _print_standard_outputs(
        result.output_folder,
        pdf_file=result.pdf_file,
        html_file=result.html_file,
        csv_file=result.csv_file,
        png_files=result.png_files,
    )


@app.command("mbes-extract")
@app.command("kmall-extract")
def kmall_extract_cmd(
    input_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            resolve_path=True,
            help="Single Kongsberg .kmall / .all file or folder containing .kmall / .all files.",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to <input>/mbes_extracted).",
        ),
    ] = None,
    svp: Annotated[
        bool,
        typer.Option("--svp/--no-svp", help="Extract SVP profiles (.asvp / CTD CSV)."),
    ] = True,
    position: Annotated[
        bool,
        typer.Option(
            "--position/--no-position",
            help="Extract Primary & Secondary Position (UTM .txt / Full CSV).",
        ),
    ] = True,
    heading: Annotated[
        bool,
        typer.Option(
            "--heading/--no-heading",
            help="Extract Primary & Secondary Heading (.txt / Full CSV).",
        ),
    ] = True,
    motion: Annotated[
        bool,
        typer.Option(
            "--motion/--no-motion",
            help="Extract Primary & Secondary Motion (Datetime, Roll, Pitch, Heave).",
        ),
    ] = True,
    runtime: Annotated[
        bool,
        typer.Option(
            "--runtime/--no-runtime",
            help="Extract MBS Runtime Parameters (#IOP / .all R) grouped by ping/time intervals to HTML and Markdown.",
        ),
    ] = True,
    coverage: Annotated[
        bool,
        typer.Option(
            "--coverage/--no-coverage",
            help="Extract achieved MBES swath coverage limits (#MRZ / .all XYZ88 & Depth D) for the Track Map and summary.",
        ),
    ] = False,
    resample_1hz: Annotated[
        bool,
        typer.Option(
            "--1hz/--native-rate",
            help="Interpolate Position, Heading & Motion to whole-second 1 Hz UTC (default) or keep native sensor rate.",
        ),
    ] = True,
    full_metadata: Annotated[
        bool,
        typer.Option(
            "--full-csv/--minimal-csv",
            help="Also write full Lat/Lon/Height, Attitude, and CTD CSV files.",
        ),
    ] = True,
    save_map: Annotated[
        bool,
        typer.Option(
            "--map/--no-map",
            help="Export interactive Leaflet HTML map of vessel navigation track(s).",
        ),
    ] = True,
    motion_html: Annotated[
        bool,
        typer.Option(
            "--motion-html/--no-motion-html",
            help="Export interactive Plotly HTML time-series plot of Roll, Pitch, and Heave.",
        ),
    ] = True,
    offline_html: Annotated[
        bool,
        typer.Option(
            "--offline-html/--cdn-html",
            help="Bundle Plotly.js inside Motion HTML (works offline) vs smaller CDN-linked HTML.",
        ),
    ] = True,
) -> None:
    """Extract SVP, Position, Heading, Motion, Runtime Parameters & Coverage from Kongsberg .kmall / .all file(s)."""
    base_dir = input_path.parent if input_path.is_file() else input_path
    output_folder = (out or (base_dir / "mbes_extracted")).resolve()

    config = KmallExtractorConfig(
        input_path=input_path,
        output_folder=output_folder,
        extract_svp=svp,
        extract_position=position,
        extract_heading=heading,
        extract_motion=motion,
        extract_runtime=runtime,
        extract_coverage=coverage,
        resample_1hz=resample_1hz,
        export_full_metadata=full_metadata,
        save_map=save_map,
        save_motion_html=motion_html,
        offline_html=offline_html,
    )
    result = _execute_cli_tool(run_kmall_extractor, config)

    _print_standard_outputs(result.output_folder)
    typer.echo(f"  SVP files:      {len(result.svp_files)}")
    typer.echo(f"  Position files: {len(result.position_files)}")
    typer.echo(f"  Heading files:  {len(result.heading_files)}")
    typer.echo(f"  Motion files:   {len(result.motion_files)}")
    if result.coverage_stats:
        cov_desc = ", ".join(
            f"{st.label}: {st.mean_width_m:.1f} m mean width ({st.swath_count:,} swaths)"
            for st in result.coverage_stats
        )
        typer.echo(f"  MBES Coverage:  {cov_desc}")
    if result.map_html_file:
        typer.echo(f"  Map HTML:       {result.map_html_file}")
    if result.motion_html_file:
        typer.echo(f"  Motion HTML:    {result.motion_html_file}")
    if result.runtime_html_file:
        typer.echo(f"  Runtime HTML:   {result.runtime_html_file}")
    if result.runtime_md_file:
        typer.echo(f"  Runtime MD:     {result.runtime_md_file}")
    if result.summary_file:
        typer.echo(f"  Summary:        {result.summary_file}")


@app.command("timeseries-qc")
def timeseries_qc_cmd(
    input_path: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Delimited ASCII / CSV time-series file (.csv, .txt, .log).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output folder (defaults to project default or <input>/qc_output).",
        ),
    ] = None,
    project_file: Annotated[
        Path | None,
        typer.Option(
            "--project-file",
            "-p",
            exists=True,
            dir_okay=False,
            help="Optional TOML project config file.",
        ),
    ] = None,
    datetime_col: Annotated[
        str | None,
        typer.Option(
            "--datetime-col",
            help="Datetime column name or 1-based index (omit to auto-detect).",
        ),
    ] = None,
    columns: Annotated[
        str | None,
        typer.Option(
            "--columns",
            "-c",
            help="Comma-separated data column names or 1-based indices to plot (omit for all numeric columns).",
        ),
    ] = None,
    layout: Annotated[
        str | None,
        typer.Option(
            "--layout",
            help="Multi-column layout: Stacked (default) or Overlay.",
        ),
    ] = None,
    show_mean: Annotated[
        bool | None,
        typer.Option("--mean/--no-mean", help="Show horizontal Mean line."),
    ] = None,
    show_1sigma: Annotated[
        bool | None,
        typer.Option("--1sigma/--no-1sigma", help="Show ±1σ limit lines/band."),
    ] = None,
    show_2sigma: Annotated[
        bool | None,
        typer.Option("--2sigma/--no-2sigma", help="Show ±2σ (95%) limit lines/band."),
    ] = None,
    lower_limit: Annotated[
        float | None,
        typer.Option(
            "--lower-limit",
            help="Optional user-defined lower accuracy limit (horizontal line).",
        ),
    ] = None,
    upper_limit: Annotated[
        float | None,
        typer.Option(
            "--upper-limit",
            help="Optional user-defined upper accuracy limit (horizontal line).",
        ),
    ] = None,
    highlight_exceedances: Annotated[
        bool | None,
        typer.Option(
            "--highlight-exceedances/--no-highlight-exceedances",
            help="Highlight out-of-limit points in red and compute % in-spec.",
        ),
    ] = None,
    break_gaps: Annotated[
        bool | None,
        typer.Option(
            "--break-gaps/--connect-gaps",
            help="Break plotted lines across large time gaps (> 5× median interval).",
        ),
    ] = None,
    rolling_window: Annotated[
        int | None,
        typer.Option(
            "--rolling-window",
            help="Optional rolling mean window in samples (0 disables).",
        ),
    ] = None,
    histogram: Annotated[
        bool | None,
        typer.Option(
            "--histogram/--no-histogram",
            help="Include value distribution histograms.",
        ),
    ] = None,
    csv: _CsvSummaryOpt = None,
    offline_html: _OfflineHtmlOpt = None,
    header_row: Annotated[
        int | None,
        typer.Option("--header-row", help="1-based header row (0 = no header)."),
    ] = None,
    start_row: Annotated[
        int | None,
        typer.Option("--start-row", help="1-based first numeric data row."),
    ] = None,
    separator: Annotated[
        str | None,
        typer.Option(
            "--separator",
            help="Delimiter override (',', ';', '\\t', 'space'; omit to auto-detect).",
        ),
    ] = None,
    start: Annotated[
        str | None,
        typer.Option("--start", help="Optional UTC start time (ISO-8601)."),
    ] = None,
    end: Annotated[
        str | None,
        typer.Option("--end", help="Optional UTC end time (ISO-8601)."),
    ] = None,
    title: Annotated[
        str | None,
        typer.Option("--title", help="Custom plot title."),
    ] = None,
) -> None:
    """Interactive Data QC for any ASCII/CSV time-series file with statistics, limits, and HTML plot."""
    _, defaults = _load_project_defaults(project_file, "timeseries_qc")
    output_folder = _resolve_output_folder(
        out, defaults, input_path.parent / "qc_output"
    )

    raw_layout = str(_pick(layout, defaults, "layout_mode", "Stacked")).strip()
    layout_mode: LayoutMode = (
        "Overlay" if raw_layout.lower() == "overlay" else "Stacked"
    )

    col_tuple: tuple[str, ...] = ()
    if columns is not None and columns.strip():
        col_tuple = tuple(c.strip() for c in columns.split(",") if c.strip())

    start_dt = _parse_optional_iso_datetime(start)
    end_dt = _parse_optional_iso_datetime(end)
    resolved_lower = _pick_optional_float(lower_limit, defaults, "lower_limit")
    resolved_upper = _pick_optional_float(upper_limit, defaults, "upper_limit")

    config = TimeSeriesQcConfig(
        input_path=input_path,
        output_folder=output_folder,
        datetime_column=str(datetime_col or ""),
        data_columns=col_tuple,
        layout_mode=layout_mode,
        show_mean=bool(_pick(show_mean, defaults, "show_mean", True)),
        show_1sigma=bool(_pick(show_1sigma, defaults, "show_1sigma", True)),
        show_2sigma=bool(_pick(show_2sigma, defaults, "show_2sigma", True)),
        lower_limit=resolved_lower,
        upper_limit=resolved_upper,
        highlight_exceedances=bool(
            _pick(highlight_exceedances, defaults, "highlight_exceedances", True)
        ),
        break_gaps=bool(_pick(break_gaps, defaults, "break_gaps", True)),
        rolling_window=int(_pick(rolling_window, defaults, "rolling_window", 0)),
        include_histogram=bool(_pick(histogram, defaults, "include_histogram", False)),
        save_csv=bool(_pick(csv, defaults, "save_csv", True)),
        offline_html=bool(_pick(offline_html, defaults, "offline_html", True)),
        header_row=int(_pick(header_row, defaults, "header_row", 1)),
        value_start_row=int(_pick(start_row, defaults, "value_start_row", 2)),
        separator=str(_pick(separator, defaults, "separator", "")),
        start_time=start_dt,
        end_time=end_dt,
        title=str(_pick(title, defaults, "title", "")),
        vessel=str(defaults.get("vessel") or ""),
        project_name=str(defaults.get("project_name") or ""),
        client_name=str(defaults.get("client_name") or ""),
    )

    result = _execute_cli_tool(run_timeseries_qc, config)
    _print_standard_outputs(
        result.output_folder,
        html_file=result.html_file,
        csv_file=result.csv_file,
    )


@project_app.command("import-setup")
def project_import_setup_cmd(
    setup_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Legacy mobilization setup text file (*_Setup.txt).",
        ),
    ],
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output .toml path (defaults to <setup_file stem>.toml).",
        ),
    ] = None,
) -> None:
    """Convert a legacy mobilization Setup.txt note into an FGMG Survey Toolkit TOML project file."""
    try:
        cfg = ProjectConfig.import_setup_txt(setup_file)
        target = out.resolve() if out is not None else setup_file.with_suffix(".toml")
        saved = cfg.save(target)
    except Exception as exc:
        _console_log("error", str(exc))
        raise typer.Exit(code=1) from exc
    typer.secho(f"Created project config: {saved}", fg=typer.colors.GREEN)
    typer.echo(f"  Vessel:    {cfg.vessel}")
    typer.echo(f"  Project:   {cfg.name}")
    typer.echo(f"  Client:    {cfg.client}")
    typer.echo(f"  Location:  {cfg.location}")
    typer.echo(f"  Baselines: {len(cfg.baselines)}")
    typer.echo(f"  GNSS:      {', '.join(cfg.sensors.gnss_systems) or '-'}")
    typer.echo(f"  HDG:       {', '.join(cfg.sensors.hdg_systems) or '-'}")


@project_app.command("show")
def project_show_cmd(
    project_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            dir_okay=False,
            resolve_path=True,
            help="Path to an FGMG Survey Toolkit .toml project file.",
        ),
    ],
) -> None:
    """Print a summary of an FGMG Survey Toolkit TOML project file."""
    try:
        cfg = ProjectConfig.load(project_file)
    except Exception as exc:
        _console_log("error", str(exc))
        raise typer.Exit(code=1) from exc
    typer.secho(f"Project: {cfg.name or '(unnamed)'}", fg=typer.colors.CYAN, bold=True)
    typer.echo(f"  File:         {cfg.source_path}")
    typer.echo(f"  Vessel:       {cfg.vessel}")
    typer.echo(f"  Client:       {cfg.client}")
    typer.echo(f"  Location:     {cfg.location}")
    typer.echo(f"  Leap Seconds: {cfg.leap_seconds} s")
    typer.echo(
        f"  Time Systems: GNSS={cfg.time_systems.observed_gnss}, "
        f"HDG={cfg.time_systems.observed_hdg}"
    )
    if cfg.baselines:
        typer.echo("  Baselines:")
        for b in cfg.baselines:
            typer.echo(f"    - {b.name}: {b.hdg_adjustment_deg:+.3f}°")


@app.command("version")
def version_cmd() -> None:
    """Print FGMG Survey Toolkit version."""
    typer.echo(f"fgmg-survey-toolkit {__version__}")


if __name__ == "__main__":
    app()
