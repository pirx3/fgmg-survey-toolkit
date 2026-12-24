# AGENTS.md — Instructions for AI Coding Agents

"Everything should be made as simple as possible, but not simpler."

## Project Overview

`fgmg-survey-toolkit` (**FGMG Survey Toolkit**) is a QGIS-independent native desktop GUI and batch CLI application for hydrographic QC, calibration verification, Kongsberg `.kmall` extraction, and report generation.
It migrates the standalone Fugro QGIS Processing scripts from `../QGIS-Processing-Scripts/` (excluding QGIS map-layer tools like `QAlg_seacat_mission_checker.py`) and ports all data readers from `../Dataplotter/src/dataplotter/dataio/readers/` into a fast, offline-capable toolkit for local Windows PCs and terminal batch workflows.

- **Legacy reference scripts:** `../QGIS-Processing-Scripts/`
- **Legacy NiceGUI prototype (reference for readers & domain logic):** `../Dataplotter/`
- **Real test datasets:** `../QGIS-Processing-Scripts/test-data/` and `../Dataplotter/test-data/`
- **Migration roadmap:** `docs/MIGRATION_PLAN.md`

### Related Projects & References

- [Kongsberg Discovery KMALL Format Specification](https://www.kongsbergdiscovery.online/sis/kmall/html/index.html) *(official Kongsberg SIS `.kmall` binary datagram & struct documentation)*
- Kongsberg EM Datagram Formats Manual (`docs/160692_em_datagram_formats.pdf`, Rev. W) *(official Kongsberg legacy `.all` binary specification)*
- [Sound Speed Manager](https://github.com/hydroffice/hyo2_soundspeed)
- [Kongsberg KMALL File Reader](https://github.com/valschmidt/kmall)
- [pyall](https://github.com/reachsubseaau/pyall) *(reference for Kongsberg legacy `.all` binary datagram parsing)*
- [NOAA Kluster / HSTB-drivers](https://github.com/noaa-ocs-hydrography/kluster) *(reference for Kongsberg `.all` `par3` and `.kmall` parsing)*
- [MB-System](https://github.com/dwcaress/MB-System) *(reference for MBES `.kmall` & `.all` parsing in `src/mbio/mbsys_kmbes.c`, `mbr_kemkmall.c`, `mbsys_simrad3.c`, `mbr_em710raw.c`, dual-swath sub-ping consolidation, beam flagging, `.fnv` swath bounds, and `src/mbview/` visualization)*

---

## Recommended Tech Stack

| Layer | Technology | Rationale |
| --- | --- | --- |
| **Language** | Python 3.13+ | Modern typing (`X | Y`, `slots=True`), stdlib `tomllib`, wide Windows wheel support |
| **Package Manager** | `uv` | Deterministic `uv.lock`, fast installs, reproducible environments |
| **Desktop GUI** | `PySide6-Essentials` (LGPL) | Native Windows look & file dialogs, direct local/NAS paths, commercial-friendly LGPL, ~80 MB (no Chromium WebEngine bloat) |
| **Batch CLI** | `Typer` | Minimal boilerplate, typed flags, `--help`, seamless `--project-file` batch scripting |
| **Project Config** | TOML (`tomllib`) | Human-readable, comment-friendly `.toml` project files editable in GUI or Notepad |
| **Data & Numerics** | `pandas`, `numpy` | Vectorized tabular/time-series processing |
| **Geodesy** | `pyproj` *(Phase 2)* | Pure-Python WGS84/UTM transforms and meridian convergence without QGIS/GDAL |
| **Print Reports** | `matplotlib` + `Pillow` | Pixel-accurate A4 multi-page PDF and high-DPI PNG deliverables matching Fugro templates |
| **Interactive Plots** | `plotly` | Standalone offline (`include_plotlyjs=True`) or CDN-linked `.html` deliverables opened in the system browser |
| **Excel I/O** | `openpyxl` *(Phase 5)* | Modern `.xlsx` weather workbook ingestion (no legacy `.xls` / `xlrd`) |
| **Windows Packaging** | `PyInstaller` (`onedir` → portable `.zip`) | Unzip-and-run offline folder (`FGMG-Survey-Toolkit.exe` + `fgmg-survey.exe`), no admin rights required |
| **Quality Gates** | `ruff`, `mypy`, `complexipy`, `pytest` | Formatting, linting, static typing, cognitive complexity ratchet, and automated regression tests |

---

## Architecture

### Core Separation Rule (Strict)

```text
fgmg-survey-toolkit/
├── Agents.md
├── pyproject.toml
├── docs/
│   ├── DEPLOYMENT.md
│   ├── KMALL.md
│   └── MIGRATION_PLAN.md
├── packaging/
│   ├── fgmg_survey_toolkit.spec
│   └── build_portable.py
├── src/
│   └── fgmg_survey_toolkit/
│       ├── core/               # PURE PYTHON ONLY — zero PySide6, Typer, or QGIS imports
│       │   ├── models.py       # Shared typed dataclasses, callbacks
│       │   ├── project.py      # ProjectConfig (.toml), baselines, sensor catalog, per-tool defaults
│       │   ├── reporting.py    # Shared A4 Matplotlib helpers, logos, PDF/PNG/CSV writers
│       │   ├── geodesy.py      # UTM zone selection, WGS84->UTM, meridian convergence (pyproj)
│       │   ├── timeseries.py   # UTC/GPS conversion, median-interval frequency, gap checks, outlier filter
│       │   ├── readers/        # All ported readers: .unb, .asvp, .s01, .m1, .pos, ASCII/CSV, IE
│       │   └── tools/          # One module per tool (svp_report, svp_comparison, dgnss, heading, system, weather)
│       ├── cli.py              # Thin Typer wrapper mapping CLI flags + --project-file -> core/
│       └── gui/                # Declarative PySide6 runner — zero domain/math logic
│           ├── tool_specs.py   # Declarative ToolSpec & ParamSpec registry
│           ├── project_dialog.py # Project Settings editor (metadata, logos, baselines, sensors)
│           ├── worker.py       # QThread background executor (logs + progress + cancel)
│           └── app.py          # MainWindow, Project Bar, auto-generated forms, QSettings
└── tests/                      # pytest unit, CLI (CliRunner), and headless Qt tests
```

### Architectural Principles

1. **Zero UI/CLI imports in `core/`.**
   All parsing, math, statistics, project config I/O, Matplotlib plotting, and Plotly HTML generation live in `core/` and report progress via `LogCallback = Callable[[str, str], None]` and `ProgressCallback = Callable[[int], None]`.
2. **Project-centric persistence (`.toml`).**
   On board a vessel, one active project file holds shared metadata (`vessel`, `project`, `client`, `location`, `logos`, `leap_seconds`, `time_systems`), vessel catalogs (`baselines` with heading adjustments, `gnss_systems`, `hdg_systems`), and per-tool saved defaults (`[tools.<tool_id>]`).
   The GUI auto-loads the last active project on startup; the CLI accepts `--project-file <path.toml>` with explicit flags overriding project defaults.
3. **Declarative GUI via `ToolSpec` / `ParamSpec`.**
   Adding a new tool to the desktop app must only require registering a `ToolSpec` in `gui/tool_specs.py`.
   Never write bespoke per-tool Qt dialog classes unless a tool requires a fundamentally different interaction model.
4. **No duplicate scripts for display variants.**
   Variants like `QAlg_dgnss_verification.py` and `QAlg_dgnss_verification_hist.py` must be unified into a single tool controlled by a boolean parameter (`include_histogram`).
5. **Lightweight Qt footprint.**
   Depend on `pyside6-essentials`, not the full `pyside6` metapackage.
   Open interactive Plotly HTML outputs with `QDesktopServices.openUrl` in the user's native browser.

---

## Domain Invariants (Lessons Carried Over from Legacy Scripts)

Always preserve these invariants when migrating or modifying tools:

- **Matplotlib backend & cleanup:** Always use non-interactive `Agg` backend in `core/` and close every figure via `plt.close(fig)` inside a `finally:` block to prevent memory leaks during batch runs.
- **Pillow + Matplotlib `OffsetImage`:** Open images with `with Image.open(path) as img:` and pass `np.asarray(img)` to `OffsetImage`.
- **Logos are optional:** Missing logo paths must log a warning and continue rather than crashing batch runs.
- **Upcast-safe SVP surface/bottom values:** Always compute `Surface SV` via `df.loc[df["Depth"].idxmin(), "SV"]` and `Bottom SV` via `idxmax()`, never `iloc[0]` / `iloc[-1]`.
- **Profile numbers:** Parse `"000_..."` as `0` (`int(parts[0])`), never `lstrip("0")` which fails on `"000"`.
- **SVP readers:** Support `.unb` (dynamic `#` header detection + `sep=r"\s+"`), `.asvp` (integer or decimal lat/lon), `.s01` (MVP `$MVS12`), and `.m1` (MVP).
- **Time-series sampling frequency:** Calculate effective frequency from the **median consecutive timestamp interval** (`1.0 / median_dt`), not `count / total_span`. Log a warning whenever any gap exceeds `5 * median_dt`.
- **Input validation:** Validate required TXT column counts and non-empty filtered DataFrames with clear user-facing `ValueError` messages instead of opaque `KeyError` / `IndexError` tracebacks.

---

## Development Workflow

All commands run via `uv` from the `fgmg-survey-toolkit/` project directory:

```bash
# Sync environment
uv sync

# Format & lint
uv run ruff format .
uv run ruff check .

# Static type check
uv run mypy src/

# Cognitive complexity check (against committed complexipy-snapshot.json ratchet)
uv run complexipy src/
# Show only failing functions sorted highest first
uv run complexipy src/ -f --sort desc

# Run full test suite (headless Qt on Linux/CI)
QT_QPA_PLATFORM=offscreen uv run pytest

# Launch desktop GUI
uv run fgmg-survey-toolkit

# Run CLI help
uv run fgmg-survey --help
```

### Quality Gates Before Finishing Any Task

1. `uv run ruff format --check .` passes with zero diffs.
2. `uv run ruff check .` passes with zero errors.
3. `uv run mypy src/` reports zero issues.
4. `uv run complexipy src/` passes against `complexipy-snapshot.json` (zero new or regressed functions above complexity `15`).
5. `QT_QPA_PLATFORM=offscreen uv run pytest` passes completely.
6. Update `README.md` or `docs/MIGRATION_PLAN.md` when adding tools or changing public CLI/GUI behavior.

*(Local git pre-commit hooks mirroring gates 1–4 are defined in `.pre-commit-config.yaml` and run offline against the `uv.lock` environment.)*

### Handling Complexipy Results

`complexipy` enforces a cognitive complexity threshold of **15** across `src/` (configured in `[tool.complexipy]` in `pyproject.toml`) using a committed snapshot baseline (`complexipy-snapshot.json`) as a one-way ratchet:

1. **Diagnose failures:** When `uv run complexipy src/` fails, run `uv run complexipy src/ -f --sort desc` (and optionally `uv run complexipy src/ --suggest-refactors`) to locate the exact functions and scores exceeding the threshold or regressing above their snapshot baseline.
2. **Refactor first (in scope):** Decompose any newly added or modified function that exceeds `15`—extract cohesive private helpers, flatten nesting with guard clauses, or replace repeated `if`/`elif` chains with dispatch tables—before committing.
3. **No scope creep on untouched legacy code:** Do not silently refactor unrelated baselined functions outside the current task; report them if noticed and leave them for a dedicated refactoring pass.
4. **Strict suppression policy:** Never add `# complexipy: ignore` blindly to make a check pass. Inline suppression is allowed only when a flatter structure is genuinely clearer (e.g., a flat binary datagram dispatcher), must include a brief inline reason comment, and requires explicit user approval.
5. **Snapshot ratchet hygiene:** Never re-run `complexipy --snapshot-create` or manually edit `complexipy-snapshot.json` to raise scores or silence failures. When a refactor reduces a baselined function's complexity and `complexipy` automatically tightens `complexipy-snapshot.json`, stage and commit the tightened snapshot alongside the refactor.
6. **Whole-repo complexity audits:** For read-only technical debt audits (such as `/refactor-plan`), run `uv run complexipy src/ --snapshot-ignore -f --sort desc` to inspect all functions exceeding `15` regardless of the baseline.

---

## Refactoring Rules

- Preserve behavior: same inputs, same outputs. The tests define what "same" means.
- Leave `tests/` untouched. The tests are the reference for every change. The one exception: when you move a function or class to another module, move its tests to the matching test file and change only the module they call.
- Report anything outside the current refactoring instead of fixing it.
- Apply one refactoring per turn. Then run the tests, Ruff, mypy, and complexipy, and fix your change until the tests pass and the checks report nothing new. Stop when they do, so I can review the diff.
- If you can't make the checks pass without editing tests or changing behavior, stop and explain why.
- Use only the installed packages. Ask before adding any import, even from the standard library.

---

## Coding Conventions

- **Principles:**
  - Prefer simple, direct solutions; avoid premature abstractions.
  - Check existing modules before adding helpers so logic is not duplicated across tools.
  - Keep functions small and focused with clear names.
  - Add type annotations to all functions and public classes.
  - Use Google-style docstrings for public functions and modules.
- **Style:**
  - Prefer f-strings over `.format()` or `%`.
  - No mutable default arguments (`[]`, `{}`); use `None` or `dataclasses.field(default_factory=...)`.
  - Put high-level orchestration near the top of modules and small private helpers below.
  - Keep `tests/` asserting observable outputs (generated files, parsed stats, CLI exit codes, GUI form state) rather than internal private implementation details.
- **Pair Programming:**
  - Think from first principles and confirm ambiguous requirements before implementing.
  - Research existing code in `core/`, `../QGIS-Processing-Scripts/`, and `../Dataplotter/` before guessing formats or defaults.
  - Discuss trade-offs when an architectural choice affects multiple tools.
- **Boundaries:**
  - Never hard-code secrets or user-specific machine paths in `src/`.
  - Never modify `../Dataplotter` or `../QGIS-Processing-Scripts` unless explicitly asked.
  - Never suggest `pip install` inside library code.

### Commit Message Format

`PREFIX: scope: short description`

Examples:
- `feat: project: add TOML project config manager and GUI project bar`
- `feat: readers: port MVP S01 and M1 readers from Dataplotter`
- `feat: svp-comparison: add dual-cast delta engine, CLI, and GUI spec`
- `fix: svp-report: prevent overlapping top x-axis labels in Plotly HTML`
- `chore: build: add portable Windows PyInstaller zip build`
