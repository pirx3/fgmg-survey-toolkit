# FGMG Survey Toolkit

QGIS-independent native desktop GUI (**PySide6-Essentials**) and batch CLI (**Typer**) for hydrographic QC, calibration verification, Kongsberg `.kmall` extraction & reporting, with shared **TOML project configuration** files.

## Features (All 8 Tools Ready + Portable Windows Packaging)

- **TOML Project Management** (`*.toml`) — shared vessel, project, client, location, logos (portable relative paths), leap seconds, time systems, installed GNSS/Heading sensors, and named antenna baselines (`+0.556°`, `-89.833°`, etc.), auto-restored on GUI restart with a **Recent ▾** dropdown and reusable via `--project-file` in CLI.
- **Setup TXT Importer** — converts legacy mobilization `*_Setup.txt` notes into a `.toml` project config in one click (GUI) or one command (`fgmg-survey project import-setup`).
- **GUI Productivity UX** — built-in **Help & Workflow Guide** page (TOML/`Setup.txt` format reference, one-click sample folder creation), **drag-and-drop** files/folders onto input pickers (or drop a `.toml` project anywhere on the window), and a **Copy CLI Command** button that generates the exact reproducible `fgmg-survey` command for the current form.
- **SVP Report** (`svp-report`) — supports `.unb`, `.asvp`, MVP `.s01`, MVP `.m1`, Kongsberg `.kmall`, and legacy Kongsberg `.all` (single file or recursive batch folder), generating A4 PDFs, optional PNGs, CSV summary statistics, interactive Plotly HTML plots, and an interactive **Leaflet + OpenSeaMap** cast location map HTML (`--map/--no-map`) with metadata popups, inline mini SV profiles, and companion file links.
- **SVP Comparison** (`svp-compare`) — compares any two `.unb`/`.asvp`/`.s01`/`.m1`/`.kmall`/`.all` casts on a 0.01 m overlapping depth grid, generating A4 PDFs, optional PNGs, depth/residual CSV, and side-by-side linked interactive Plotly HTML plots.
- **DGNSS Verification** (`dgnss-verify`) — unified static/dynamic verification with optional marginal histograms (`--histogram`), supporting NRCAN `.pos`, Inertial Explorer, POS MV, Qinsy `.txt`, and direct Kongsberg `.kmall`/`.all` input, generating A4 PDF, PNG, CSV, and WebGL-accelerated interactive HTML.
- **Heading Verification** (`heading-verify`) — dual-antenna GNSS PPP True Heading vs Observed Gyro/Heading with `pyproj` meridian convergence, circular stats, direct Kongsberg `.kmall`/`.all` input, and automatic baseline heading adjustment lookup from TOML projects (`--baseline`).
- **System Comparison** (`system-compare`) — compares any two delimited ASCII/CSV time-series files (auto-detected delimiter, configurable header/data rows & column indices, offsets, UTC/GPS alignment, outlier filter, A4 PDF/PNG, CSV, and WebGL HTML).
- **Time-Series QC** (`timeseries-qc`) — quick interactive Data QC for any delimited ASCII/CSV time-series file with live multi-column selection, auto-detected datetime/delimiter, Stacked or Overlay WebGL Plotly HTML plots, formatted basic statistics table, Mean / ±1σ / ±2σ bands, custom Lower/Upper accuracy limits, red exceedance highlighting & % in-spec, time-gap line breaks, optional rolling mean, distribution histograms, and statistics CSV export.
- **Weather Plots** (`weather-plots`) — BOL-Weather `.xlsx` (`openpyxl`) wind roses, corrected 16-sector Wind Force Shares, Sea State (Douglas), Air Temperature/Pressure, and Wind Speed (kn) exported as combined PDF, PNGs, CSV, and interactive HTML dashboard.
- **Kongsberg MBES Reader & Extractor** (`mbes-extract`, alias `kmall-extract`) — fast seek-based binary `.kmall` (SIS 5) and legacy `.all` (EM 120/122/300/302/710/712/1002/2000/2040/2040C/3000/3002) parser extracting SVP (`#SVP` / `U` → `.asvp` & CTD), Primary/Secondary Position (`#SPO` / `P`+`h` → Qinsy UTM + Full CSV), Primary/Secondary Heading & Motion (`#SKM` / `A`+`n`+`H` → 1 Hz or native rate), **MBS Runtime Parameters** (`#IOP` / `R` grouped by ping/UTC intervals → HTML + Markdown, `--runtime/--no-runtime`), an interactive Canvas-accelerated **Leaflet vessel navigation track map HTML** (`--map/--no-map`) with optional combined & per-RX **achieved MBES swath coverage limits** (`#MRZ` / `XYZ88` & legacy `Depth D`, `--coverage`), and an interactive **WebGL Plotly Motion HTML plot** of Roll, Pitch, and Heave (`--motion-html/--no-motion-html`), plus direct `.kmall` / `.all` input in SVP Report, SVP Comparison, DGNSS Verification, and Heading Verification. See [docs/KMALL.md](docs/KMALL.md).

## Quick Start

### Launch Desktop GUI
```bash
cd ~/Developer/fgmg-survey-toolkit
uv run fgmg-survey-toolkit
```

### Convert a Setup TXT into a Project Config
```bash
cd ~/Developer/fgmg-survey-toolkit
uv run fgmg-survey project import-setup \
  docs/20260804_ARC_DGPS_HDG_VERIF/20260804_ARC_DGPS_HDG_VERIF_Setup.txt \
  --out /tmp/Arctic_ISPRA.toml
```

### Run Batch CLI with a Project Config
```bash
cd ~/Developer/fgmg-survey-toolkit
uv run fgmg-survey svp-report /path/to/svp_folder \
  --project-file /tmp/Arctic_ISPRA.toml \
  --out /tmp/svp_demo
```

### Run Checks & Tests
```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src/
QT_QPA_PLATFORM=offscreen uv run pytest
```

### Build Portable Distribution ZIP (Windows / Linux)
Requires the `packaging` dependency group (`PyInstaller`):
```bash
uv sync --group packaging
uv run python packaging/build_portable.py
```
This creates `dist/FGMG-Survey-Toolkit/` (containing `FGMG-Survey-Toolkit.exe`, `fgmg-survey.exe`, `open_cli_shell.bat`, `README_PORTABLE.txt`, and `CHANGELOG.md` sharing one `_internal/` folder) and packages it into `dist/FGMG-Survey-Toolkit-v<version>-win64.zip` (e.g. `FGMG-Survey-Toolkit-v0.2.0-win64.zip`). A GitHub Actions workflow (`.github/workflows/ci-and-release.yml`) also builds and uploads the versioned portable Windows `.zip` automatically on push/tag/manual dispatch. See [CHANGELOG.md](CHANGELOG.md) for release notes.

For full end-user installation, GitHub Actions artifact downloads, and release instructions, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
