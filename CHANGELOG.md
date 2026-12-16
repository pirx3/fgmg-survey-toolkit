# Changelog

All notable user-facing changes to **FGMG Survey Toolkit** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
