# Migration Plan: QGIS Processing Scripts → `dataplotter-qt`

This document maps out the complete migration of the standalone hydrographic QC and reporting scripts from `../QGIS-Processing-Scripts/` (plus all data readers from `../Dataplotter/src/dataplotter/dataio/readers/`) into `dataplotter-qt`.

---

## 1. Scope & Confirmed Decisions

- **Excluded:** `QAlg_seacat_mission_checker.py` stays in QGIS (it creates styled QGIS vector map layers and symbology directly inside a QGIS project).
- **Data Readers:** Port **all** available readers from `../Dataplotter/src/dataplotter/dataio/readers/`:
  - **SVP / Sound Speed Profiles:** `.unb` (`UnbReader`), `.asvp` (`AsvpReader`), `.s01` (`S01Reader`), `.m1` (`M1Reader`).
  - **Time-Series / GNSS / Attitude:** NRCAN CSRS-PPP `.pos` (`PosReader`), generic ASCII/CSV time-series (`.txt`/`.csv`, `TimeSeriesReader`), plus Inertial Explorer (`IEReader` extensible slot).
- **Excel Support:** `openpyxl` only (`.xlsx`; no legacy binary `.xls` / `xlrd`).
- **Windows Distribution:** Portable `.zip` folder built with PyInstaller `onedir` (unzip and run `DataPlotter.exe` / `dataplotter-cli.exe`, no admin rights required).
- **Project Management:** First-class file-based project configuration (`*.toml`) shared across all tools in both GUI and CLI (see §2).

---

## 2. Project Management Design (`*.toml` Project Config)

On board a vessel, a single survey mobilization shares the same header metadata, logos, leap seconds, antenna baselines, and installed GNSS/Heading system names across every deliverable (SVP reports, DGNSS verifications, Heading verifications, System comparisons, Weather plots).

Instead of re-entering parameters per tool or per restart, `dataplotter-qt` uses a lightweight, human-readable **Project Config file** (`<project>.toml`, readable via Python stdlib `tomllib` and editable either in the GUI **Project Settings** dialog or in any text editor):

```toml
schema_version = 1

[project]
name = "National Seagrass Mapping"
client = "ISPRA"
vessel = "Arctic"
location = "Trapani"
company_logo = "logos/fugro_logo.png"    # relative to project file or absolute
client_logo = "logos/ispra_logo.png"
default_output_folder = "outputs"
leap_seconds = 18

[time_systems]
observed_gnss = "UTC"                    # "UTC" | "GPS"
observed_hdg = "UTC"                     # "UTC" | "GPS"

[sensors]
gnss_systems = [
  "POS MV GNSS Marinestar G4+",
  "Seapath380 GNSS Starfix G4+",
]
hdg_systems = [
  "POS MV V5 WaveMaster",
  "Seapath 380-5+",
]

[[baselines]]
name = "Trimble-Along (Ant#11-#12)"
hdg_adjustment_deg = 0.556

[[baselines]]
name = "Trimble-Across (Ant#01-#04)"
hdg_adjustment_deg = -89.833

[[baselines]]
name = "POS MV (Ant#14-#13)"
hdg_adjustment_deg = -90.703

# Per-tool persisted preferences (auto-saved when running a tool)
[tools.svp_report]
save_html = true
save_csv = true
individual_pdfs = false
offline_html = true
remove_zero_depth = true
```

### How Project Management Works in Practice

1. **Zero-Friction Startup:** `QSettings` remembers the path to the last active project file and re-opens it automatically on launch (plus a Recent Projects list).
2. **Single Source of Truth in GUI:**
   - Top project bar: **Active Project** selector, **New…**, **Open…**, **Project Settings…**, **Save**.
   - All tools automatically inherit `vessel`, `project`, `client`, `location`, `logos`, `leap_seconds`, and `time_systems` from the active project (still overridable per run if needed).
   - **Baseline & Sensor Pickers:** In Heading Verification, selecting `"Trimble-Across (Ant#01-#04)"` auto-populates `hdg_adjustment_deg = -89.833°` — eliminating manual transcription errors during mobilization. In DGNSS / Heading Verification, GNSS and HDG system dropdowns are pre-populated with the vessel's configured sensors.
   - Tool-specific toggles (e.g., `include_histogram`, `save_png`, `y_min`/`y_max`) persist automatically under `[tools.<tool_id>]` inside the project file.
3. **Relative Paths for Portability:** Logo and output paths can be stored relative to the `.toml` file, so copying the project folder to a NAS or another laptop keeps everything working immediately.
4. **First-Class CLI Support:** Every CLI command accepts `--project-file <path.toml>` (and `--baseline <name>` for Heading Verification). Explicit CLI flags always override values from the project file:
   ```bash
   dataplotter-cli svp-report ./01_SVP --project-file ./Arctic_ISPRA.toml
   dataplotter-cli heading-verify prim.pos sec.pos obs.txt \
     --project-file ./Arctic_ISPRA.toml \
     --baseline "Trimble-Across (Ant#01-#04)" \
     --hdg-system "Seapath 380-5+"
   ```
5. **Bonus — Legacy Setup File Import:** Optionally provide an "Import Setup TXT…" helper that parses mobilization notes formatted like `docs/20260804_ARC_DGPS_HDG_VERIF/20260804_ARC_DGPS_HDG_VERIF_Setup.txt` into a clean `.toml` project file.

---

## 3. Complete Script & Tool Inventory

| Legacy QGIS Script | Target Tool in `dataplotter-qt` | Category | Status | Notes |
| --- | --- | --- | --- | --- |
| `QAlg_svp_report.py` | **SVP Report** (`svp-report`) | Sound Velocity | **Done (Phase 0)** | Supports `.unb`, `.asvp`, `.s01`, `.m1` + TOML project config + fixed Plotly HTML axes |
| `QAlg_svp_comparison.py` | **SVP Comparison** (`svp-compare`) | Sound Velocity | **Done (Phase 1)** | Cross-format dual-cast comparison (`.unb`/`.asvp`/`.s01`/`.m1`), PDF/PNG/CSV + side-by-side Plotly HTML |
| `QAlg_dgnss_verification.py` + `QAlg_dgnss_verification_hist.py` | **DGNSS Verification** (`dgnss-verify`) | Positioning QC | **Done (Phase 2)** | Unified tool (`--histogram`, `--dynamic`), `pyproj` geodesy, NRCAN/IE/POS MV/Qinsy readers, WebGL HTML |
| `QAlg_heading_verification.py` | **Heading Verification** (`heading-verify`) | Attitude / Gyro QC | **Done (Phase 3)** | Dual-antenna GNSS PPP True Heading, `pyproj` meridian convergence, TOML baseline auto-fill (`--baseline`) |
| `QAlg_system_comparison.py` | **System Comparison** (`system-compare`) | General QC | **Done (Phase 4)** | Generic 2-file ASCII/CSV comparator (auto-delimiter, custom rows/cols, offsets, UTC/GPS, WebGL HTML) |
| `QAlg_weatherplots.py` | **Weather Plots** (`weather-plots`) | Metocean / Ops | **Done (Phase 5)** | `.xlsx` (`openpyxl`), fixed 16-sector Wind Force Shares, calm distribution, inclusive dates, PDF/PNG/CSV/HTML |

---

## 4. Phased Implementation Roadmap

### Phase 0 — Project Management, All SVP Readers & Shared Core (~1–1.5 days)
- **Project Config Engine (`core/project.py`):**
  - Typed `ProjectConfig`, `BaselineSpec`, `SensorCatalog`, `TimeSystemDefaults` dataclasses with TOML load (`tomllib`) / save (clean deterministic writer or `tomli-w`), relative-path resolution, and optional legacy `*_Setup.txt` importer.
  - Add top Project Bar + **Project Settings Dialog** (`gui/project_dialog.py`) and auto-restore last project on startup.
  - Replace ad-hoc JSON presets with `--project-file <path.toml>` in CLI (while keeping backward compatibility if needed).
- **Port All SVP Readers (`core/readers/svp.py`):**
  - Port `S01Reader` (`.s01`) and `M1Reader` (`.m1`) from `../Dataplotter/src/dataplotter/dataio/readers/mvp.py` alongside `UnbReader` (`.unb`) and `AsvpReader` (`.asvp`), with unified auto-dispatch and tests.
- **Polish SVP Report & Shared Reporting (`core/reporting.py`):**
  - Fix overlapping `xaxis2` (Temperature) / `xaxis3` (Salinity) labels in `make_svp_plotly_figure` by reserving top domain (`yaxis.domain = [0, 0.86]`) and spacing secondary axes cleanly.
  - Extract shared A4 figure/logo/style helpers into `core/reporting.py`.
  - Add `int`, optional `datetime`, and project-bound `enum` (`choices_from_project`) `ParamKind` widgets + cooperative task cancellation to `gui/`.

### Phase 1 — SVP Comparison (`QAlg_svp_comparison.py`) (~1 day)
- **Core (`core/tools/svp_comparison.py`):**
  - Compares Reference vs Observed cast across any supported SVP format (`.unb`, `.asvp`, `.s01`, `.m1`).
  - Depth-grid interpolation, SV delta profile, RMS / mean / min / max / 95% delta stats.
  - A4 Matplotlib dual-panel PDF/PNG (profiles + SV delta), CSV summary, and interactive Plotly HTML.
- **CLI & GUI:** `dataplotter-cli svp-compare <ref> <obs> --project-file ...` + `SVP_COMPARISON_TOOL` in `gui/tool_specs.py`.
- **Tests:** Unit + real-data tests against `../QGIS-Processing-Scripts/test-data/svp/unb/` (plus `.s01`/`.m1` samples from `../Dataplotter/test-data/`).

### Phase 2 — DGNSS Verification (`QAlg_dgnss_verification.py` + `_hist.py`) (~2 days)
- **New dependency:** `pyproj>=3.7.0`.
- **Shared modules created:**
  - `core/geodesy.py` — automatic UTM zone/EPSG selection, vectorized WGS84 → UTM, meridian convergence.
  - `core/readers/gnss.py` — `PosReader` (NRCAN CSRS-PPP `.pos`), `TimeSeriesReader` (generic ASCII/CSV `.txt`/`.csv` with upfront column-count validation), and extensible `IEReader` slot.
  - `core/timeseries.py` — UTC ↔ GPS conversion (leap seconds), median consecutive interval frequency + large-gap warning (`> 5 * median_dt`), start/end window filtering, timestamp alignment, outlier removal.
- **Core (`core/tools/dgnss_verification.py`):**
  - Unifies both legacy scripts via `include_histogram: bool = False`.
  - dE / dN / dH / 2D radial statistics (mean, SD, 95%, DRMS, 2DRMS, CEP), static vs dynamic mode.
  - A4 PDF/PNG (with optional histograms), CSV export, and interactive Plotly HTML (`Scattergl` for 60k+ epochs).
- **CLI & GUI:** `dataplotter-cli dgnss-verify <ref> <obs> [--histogram] --project-file ...` + `DGNSS_VERIFICATION_TOOL`.
- **Tests:** Real-data verification against `../QGIS-Processing-Scripts/test-data/20250721_ARC_DGPS_HDG_VERIF/` and `20250612_FGAU_DGPS_HDG_VERIF/`.

### Phase 3 — Heading Verification (`QAlg_heading_verification.py`) (~1.5–2 days)
- **Reuses:** `core/geodesy.py`, `core/readers/gnss.py`, `core/timeseries.py`, `core/project.py`.
- **Core (`core/tools/heading_verification.py`):**
  - Primary + Secondary GNSS `.pos` baseline bearing → grid/true heading via meridian convergence + selected baseline heading adjustment.
  - Observed heading TXT parsing, circular 0°/360° wrap-safe delta calculation, median-interval frequency + gap warnings, outlier removal, auto/manual Y-axis limits.
  - A4 PDF/PNG, CSV export, and interactive Plotly HTML (`Scattergl`).
- **CLI & GUI:** `dataplotter-cli heading-verify <prim_pos> <sec_pos> <obs_hdg> --project-file ... --baseline ...` + `HEADING_VERIFICATION_TOOL` (baseline dropdown auto-fills `hdg_adjustment_deg`).
- **Tests:** Real-data verification against `20250721_ARC_DGPS_HDG_VERIF` (including gap warnings).

### Phase 4 — System Comparison (`QAlg_system_comparison.py`) (~1–1.5 days)
- **Reuses:** `core/readers/gnss.py` (`TimeSeriesReader`), `core/timeseries.py`, `core/reporting.py`.
- **Core (`core/tools/system_comparison.py`):**
  - Generic 2-file ASCII comparator with configurable header row, value start row, datetime & value column indices, adjustments, time-system conversion, and outlier removal.
  - Absolute + delta time-series A4 PDF/PNG, CSV, and interactive Plotly HTML.
- **CLI & GUI:** `dataplotter-cli system-compare <main_file> <ref_file> --project-file ...` + `SYSTEM_COMPARISON_TOOL`.

### Phase 5 — Weather Plots (`QAlg_weatherplots.py`) (~1.5 days)
- **New dependency:** `openpyxl>=3.1.0` (`.xlsx` only).
- **Core (`core/tools/weather_plots.py`):**
  - Excel workbook/sheet reader, segment & date-range filtering, Beaufort/wind-direction binning.
  - Polar wind rose, wind speed/force duration, sea state, and temperature/pressure plots as PNG/PDF (plus optional interactive Plotly HTML).
- **CLI & GUI:** `dataplotter-cli weather-plots <workbook.xlsx> --project-file ...` + `WEATHER_PLOTS_TOOL`.

### Phase 6 — Portable Windows `.zip` Packaging & UX Polish (**Done**)
- **Packaging (`packaging/dataplotter.spec`, `packaging/build_portable.py`):** PyInstaller `onedir` multi-executable spec producing `dist/DataPlotter-v0.1.0-win64.zip` containing:
  - `DataPlotter.exe` (windowed GUI, no console window)
  - `dataplotter-cli.exe` (console CLI for batch PowerShell/CMD scripts) sharing one `_internal/` folder
  - `open_cli_shell.bat` + `README_PORTABLE.txt`, bundled `pyproj` PROJ data & `plotly` assets, excluding unused `QtWebEngine`/`QtQuick`/`tkinter`.
- **CI/CD (`.github/workflows/ci-and-release.yml`):** Automated Linux lint/mypy/pytest + `windows-latest` portable `.zip` build & CLI smoke test.
- **UX Polish:** Built-in **Help & Workflow Guide** page (`gui/help_page.py`), drag-and-drop onto `PathPickerWidget` and `.toml` drop onto `MainWindow`, persisted **Recent ▾** projects dropdown, and **Copy CLI Command** button (`gui/cli_builder.py`).

---

## 5. Verification Strategy Across All Phases

Every phase must pass before moving to the next:
1. **Numerical parity:** Compare summary statistics (mean, SD, min/max, 95%, sample counts) against the legacy QGIS script outputs on `../QGIS-Processing-Scripts/test-data/`.
2. **Project config & CLI parity:** Verify running a tool via `--project-file` in CLI produces the same metadata/outputs as running it in the GUI with that project loaded.
3. **Headless GUI check:** Verify `MainWindow` loads the tool, binds project settings/baselines, and passes under `QT_QPA_PLATFORM=offscreen`.
4. **Static gates:** `ruff format --check .`, `ruff check .`, `mypy src/`, and `pytest` all green.
