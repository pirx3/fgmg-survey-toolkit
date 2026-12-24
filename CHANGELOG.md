# Changelog

All notable user-facing changes to **FGMG Survey Toolkit** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-24

### Added
- **Cognitive Complexity Quality Gate (`complexipy`)**:
  - Configured `[tool.complexipy]` in `pyproject.toml` (`paths = ["src"]`, `max-complexity-allowed = 15`) with a committed one-way ratchet snapshot (`complexipy-snapshot.json`).
  - Added offline-safe local `uv` hooks in `.pre-commit-config.yaml` (`ruff format --check`, `ruff check`, `mypy src/`, `complexipy src/`) and a `complexipy` step in GitHub Actions CI.
  - Documented complexipy triage, refactoring, and snapshot-ratchet rules in `Agents.md`.
- **Expanded Regression Test Suite**: grew automated test coverage from 60 to **99 tests** covering MBES/KMALL/ALL edge cases, SVP formats & stem collisions, timezone normalization, Plotly HTML escaping, decimated time-series gap handling, weather calm/cancellation guards, and GUI CLI command building.

### Changed
- **Codebase-Wide Maintainability Refactoring**: applied 127 structured refactorings across all 35 source modules—extracting reusable widgets into `gui/widgets.py`, splitting complex readers, mapping, reporting, CLI, and GUI routines into cohesive helpers, removing dead code, and consolidating repeated configuration and plotting logic without changing behavior.

### Fixed
- **Mapping & Interactive Reports**:
  - Escaped Leaflet layer-control overlay names to prevent DOM-based XSS (`B1`), guarded optional `Datetime` columns in track maps (`B2`), and fixed ISO-seconds parsing, `svp_number == 0`, and tie-breaker ordering in SVP map sorting (`B3`).
  - Escaped user system/column labels with `escape_plotly_html` across DGNSS Verification (`B19`), Heading Verification (`B20`), Time-Series QC (`B23`), and System Comparison (`B24`) Plotly subplot titles, summary tables, and axis labels.
  - Applied manual Y-axis limits (`yaxis_autoscale_abs`/`delta`) in System Comparison Plotly HTML reports (`B25`).
- **MBES (`.kmall` & `.all`) Readers & Extractor**:
  - Ignored continuation partitions in `#MRZ` runtime ping counting (`B4`).
  - Preserved `NaN` for invalid Attitude headings instead of coercing to `0.0°` (Due North) and updated 1 Hz circular heading resampling to unwrap finite epochs with `max_gap_sec` and `360° -> 0°` clamping (`B5`).
  - Scoped `HDG(H)` merge label flag per attitude sensor (`B6`), preserved exact-hit epochs adjacent to gaps in `.kmall` and `.all` gap-guarded resamplers (`B7`, `B8`), and rejected unsupported file extensions passed explicitly to `read_mbes_bundle` (`B12`).
  - Added `cancel_event` checkpoints before `output_folder` creation and across post-read KMALL export stages (`B30`), and ignored `NaN` Temp/Salinity when deciding whether to export `_ctd.csv` (`B31`).
- **SVP, Time-Series, Heading & Weather Tools**:
  - Preserved positional columns and trimmed optional inline header fields in MVP `.s01` reader (`B9`).
  - Normalized tz-aware CSV timestamps (including mixed UTC offsets) and tz-aware time bounds to naive UTC (`B10`), and matched exact numeric header names before 1-based `datetime_col` indexing (`B11`).
  - Kept SVP Report skipped-file progress monotonic within `0–90%` (`B13`), disambiguated colliding cast output stems and map popup links (`B14`), omitted blank time/`UTC` in date-only Plotly subtitles (`B15`), and listed `SUPPORTED_SVP_EXTENSIONS` dynamically in empty-folder errors (`B16`).
  - Rejected non-finite (`NaN`/`inf`) `depth_step` values in SVP Comparison (`B17`) and ensured Matplotlib figures always close in a `finally:` block.
  - Moved static 2σ outlier filtering in Heading Verification to run after merging with observed heading (`B18`).
  - Fixed Time-Series QC decimated gap detection so `> 1.25M`-row continuous series do not render blank (`B21`), and clamped stacked `vertical_spacing` below Plotly's `1 / (rows - 1)` limit for 51+ columns (`B22`).
  - Rendered `project_name` and `client_name` in Weather Plots Plotly subtitles and PDF metadata (`B26`), excluded calm/NaN-speed rows from directional wind stats (`B27`), respected `config.date_format` in Plotly subtitles (`B28`), and added post-load/render/export cancellation checks (`B29`).
- **GUI CLI Command Builder**:
  - Switched `system_comparison` form-value keys to canonical `tool_specs.py` names (`B32`), guarded `None` values in `_add_bool` to avoid spurious `--no-*` flags (`B33`), and emitted `--keep-zero-depth` for `svp_comparison` when `remove_zero_depth` is `False` (`B34`).

## [0.2.0] - 2026-12-16

### Added
- **Kongsberg Legacy `.all` Binary Format Support (`mbes-extract`, alias `kmall-extract`)**:
  - Native, zero-dependency seek-based binary parser (`core/readers/all_reader.py`) implementing Kongsberg EM Datagram Formats (`850-160692/W`) with automatic little/big-endian detection and unified `.kmall` / `.all` dispatching (`core/readers/mbes.py`, supporting single files and mixed batch folders).
  - Full functional parity across `I`/`i` Installation (EM 122, 302, 710, 712, 2040, 2040C Dual-Head, 3002, etc.), `U` SVP, `P` + `h` Position/Height (Systems 1–3, active/passive), `A` / `n` / `H` Attitude & Heading, binary `R` Runtime Parameters (decoded into human-readable `Section / Key` intervals for the HTML/Markdown report), and `X` (`XYZ88`) + legacy `D` (`Depth`) MBES swath coverage georeferenced via interpolated vessel position & ping heading.
  - Direct `.all` ingestion across **SVP Report**, **SVP Comparison**, **DGNSS Verification**, and **Heading Verification**, plus updated GUI (`Kongsberg MBES Extractor (.kmall / .all)`) and CLI (`mbes-extract` with `kmall-extract` alias).
- **KMALL Extractor — Achieved MBES Swath Coverage (`#MRZ`)**:
  - New optional `--coverage / --no-coverage` CLI flag and **Extract MBES Swath Coverage for Map (#MRZ)** GUI checkbox (disabled by default to keep standard scans fast).
  - Vectorized NumPy decoding of Kongsberg `#MRZ` soundings (including interleaved multi-partition datagram reassembly), following MB-System (`mbsys_kmbes.c`) conventions: filters strictly to clean normal bottom detections (`detectionType == 0`, `detectionMethod > 0`, `rejectionInfo1 == 0`, `realTimeCleanInfo == 0`), trims isolated outer stray detections, and consolidates dual-swath sub-pings per ping cycle.
  - Canvas-accelerated Leaflet rendering on `*_Track_Map.html` with a **Combined (All RX)** system footprint enabled by default on dual-RX systems plus individually toggleable per-RX layers (`RX1 (Port)` / `RX2 (Starboard)`), along-track rolling-median boundary smoothing and windowed decimation, hover tooltips, and subtle semi-transparent swath fill.
  - Achieved swath statistics (ping cycle count, median/mean/P5–P95 swath width, Port/Starboard extent re vessel RP, median/min/max water depth, and coverage ratio) shown in Leaflet popups and appended to `*_kmall_summary.txt`.
- **Standalone KMALL Visual Exports**:
  - **Vessel Track Map HTML (Leaflet)** and **Interactive Motion Plot HTML** can now run standalone without requiring Position or Motion ASCII `.txt`/`.csv` extraction checkboxes to be enabled.
- **Release Packaging & Version Visibility**:
  - Added `CHANGELOG.md` to the repository and bundled it into the portable Windows `.zip` build (`FGMG-Survey-Toolkit-v<version>-win64.zip`).
  - Highlighted the active release version in the GUI **Help & Workflow Guide** header and GitHub Actions portable artifact name.

### Changed
- Standardized hydrographic terminology to **GNSS / DGNSS** across documentation, help templates, and folder scaffolds (while preserving official `GPS` / `GPS Time` time-scale labels).
- Hardened core readers, tools, CLI, and GUI following a full codebase audit:
  - Added Subresource Integrity (SRI) hashes for CDN-loaded Leaflet CSS/JS assets.
  - Filtered null-island `(0.0, 0.0)` `#SPO` position epochs with a warning before UTM projection and 1 Hz resampling.
  - Deduplicated and sorted timestamps prior to one-to-one merges in DGNSS Verification, Heading Verification, and System Comparison.
  - Escaped user/column strings in Plotly titles and hover templates across interactive HTML reports.
  - Fixed secondary-axis Air Pressure plotting alongside Air Temperature in Weather Plots.
  - Improved bounded header preview reading and CSV parser performance in the generic ASCII time-series reader.
  - Added cooperative background worker shutdown on GUI window close and cleaner CLI error reporting.

### Fixed
- Fixed KMALL Extractor validation error when running with only **Vessel Track Map HTML (Leaflet)** or **Interactive Motion Plot HTML** selected.
- Fixed `#IIP` installation string trimming to exclude the trailing 4-byte KMALL datagram footer.
- Fixed Overlay mode sigma annotation behavior in Time-Series QC.

## [0.1.0] - 2026-12-14

Initial consolidated release of **FGMG Survey Toolkit** (formerly DataPlotter Qt) — QGIS-independent native desktop GUI (**PySide6-Essentials**), batch CLI (**Typer**), shared TOML project management, and portable Windows `.zip` packaging.

### Added
- **Desktop GUI & Project Workflow**:
  - Native PySide6 desktop app with declarative tool forms, drag-and-drop file/folder inputs, persistent recent projects, **Copy CLI Command** generator, built-in **Help & Workflow Guide**, and one-click sample mobilization folder creation.
  - Shared `.toml` project configurations (`ProjectConfig`) storing vessel, project, client, location, portable relative logo/output paths, leap seconds, time systems, sensor catalogs, and named GNSS antenna baselines, plus one-click import from legacy `*_Setup.txt` notes.
- **8 Hydrographic QC, Verification & Extraction Tools**:
  - **SVP Report (`svp-report`)**: `.unb`, `.asvp`, MVP `.s01`/`.m1`, and Kongsberg `.kmall` ingestion (single file or recursive batch folder) with A4 PDFs, PNGs, CSV statistics, interactive Plotly HTML, and interactive **Leaflet** cast location map HTML (`Esri World Imagery` default, Esri Ocean/Street, EMODnet Bathymetry, GEBCO Bathymetry, OpenSeaMap Seamarks) with inline mini SV sparklines.
  - **SVP Comparison (`svp-compare`)**: Cross-format cast comparison on a 0.01 m overlapping depth grid with residual PDF, PNG, CSV, and linked Plotly HTML.
  - **DGNSS Verification (`dgnss-verify`)**: Static/dynamic verification with optional marginal histograms (`--histogram`) supporting NRCAN `.pos`, Inertial Explorer, POS MV, Qinsy `.txt`, and direct `.kmall` input.
  - **Heading Verification (`heading-verify`)**: Dual-antenna GNSS PPP True Heading vs. Observed Gyro/Heading with `pyproj` meridian convergence, circular statistics, named TOML baseline lookup (`--baseline`), and direct `.kmall` input.
  - **System Comparison (`system-compare`)**: Generic two-file delimited ASCII/CSV time-series comparison with auto-detected delimiter, UTC/GPS alignment, outlier filtering, PDF/PNG, CSV, and WebGL HTML.
  - **Time-Series QC (`timeseries-qc`)**: Quick interactive Data QC for any delimited ASCII/CSV time-series file with live multi-column selection, Stacked/Overlay WebGL Plotly HTML, formatted statistics table, Mean / ±1σ / ±2σ limits, custom Lower/Upper accuracy limits, exceedance highlighting, time-gap breaks, rolling mean, distribution histograms, and statistics CSV.
  - **Weather Plots (`weather-plots`)**: BOL-Weather `.xlsx` wind roses, 16-sector Wind Force Shares, Sea State (Douglas), Air Temperature/Pressure, and Wind Speed exported as PDF, PNGs, CSV, and interactive HTML dashboard.
  - **KMALL Extractor (`kmall-extract`)**: Fast seek-based Kongsberg `.kmall` reader extracting `#SVP` (`.asvp`/CTD), Primary/Secondary `#SPO` Position (UTM `.txt` + full CSV), Primary/Secondary `#SKM` Heading & Motion (1 Hz or native rate), `#IOP` MBS Runtime Parameters grouped by ping/UTC intervals (HTML + Markdown), interactive Leaflet vessel navigation track map HTML, and interactive WebGL Motion HTML (Roll/Pitch/Heave with Primary/Secondary visibility toggles).
- **CI & Portable Windows Distribution**:
  - Automated GitHub Actions pipeline running Ruff format/lint, Mypy, and headless Pytest on Linux + Windows PyInstaller portable bundle build (`FGMG-Survey-Toolkit.exe` + `fgmg-survey.exe`).
