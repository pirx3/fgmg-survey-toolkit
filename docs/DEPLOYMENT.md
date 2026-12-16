# Deploying FGMG Survey Toolkit

This guide explains how to distribute, install, and release **FGMG Survey Toolkit** on vessel or office PCs (Windows portable `.zip` or from source).

---

## 1. End-User Installation (Windows Portable ZIP — Recommended)

No Python installation, QGIS, or administrator privileges are required.

1. Download **`FGMG-Survey-Toolkit-vX.Y.Z-win64-portable`** (`FGMG-Survey-Toolkit-vX.Y.Z-win64.zip`) from:
   - **GitHub Actions:** Repo → **Actions** → latest green **CI & Portable Windows Build** run → **Artifacts**, or
   - **GitHub Releases** (when tagged).
2. Extract the `.zip` archive to any writable folder (e.g., `C:\Tools\FGMG-Survey-Toolkit\`).
3. Keep all extracted files together in that folder:
   ```text
   FGMG-Survey-Toolkit/
   ├── FGMG-Survey-Toolkit.exe  # Desktop GUI (no console window)
   ├── fgmg-survey.exe          # Batch CLI for PowerShell / CMD scripts
   ├── open_cli_shell.bat       # Opens a terminal with fgmg-survey on PATH
   ├── README_PORTABLE.txt
   ├── CHANGELOG.md
   └── _internal/               # Shared runtime & libraries (do not move/delete)
   ```
4. Launch the app:
   - **GUI:** Double-click `FGMG-Survey-Toolkit.exe`.
   - **CLI:** Double-click `open_cli_shell.bat` and run `fgmg-survey --help`.
   - *First run on Windows:* If Windows SmartScreen warns about an unsigned internal binary, click **More info → Run anyway**.
5. **Upgrading:** Simply delete or rename the old `FGMG-Survey-Toolkit/` folder and unzip the new version. Your `.toml` project configs and GUI recent-project settings are stored outside the app folder and remain intact.

> **Tip:** Inside the GUI, click **Help / Guide** in the top bar for the recommended mobilization folder structure (`01_GNSS_Raw` … `08_Weather`), one-click folder creation, `.toml` config examples, and legacy `*_Setup.txt` import steps.

---

## 2. Building the Portable Windows ZIP via GitHub Actions

Because PyInstaller bundles OS-native binaries (it cannot cross-compile Windows `.exe` files from Linux), the easiest way to produce Windows builds is the built-in workflow in [`.github/workflows/ci-and-release.yml`](../.github/workflows/ci-and-release.yml).

The workflow runs automatically on:
- Every push to `main`
- Every version tag (`v*`)
- Manual trigger (**Actions → CI & Portable Windows Build → Run workflow**)

### Pipeline Steps
1. **`lint-type-test` (`ubuntu-latest`):** Installs headless Qt6 libraries, runs `ruff format --check`, `ruff check`, `mypy src/`, and `pytest`.
2. **`build-windows-portable` (`windows-latest`):** Runs `pytest` on Windows, builds `dist/FGMG-Survey-Toolkit-vX.Y.Z-win64.zip` via [`packaging/build_portable.py`](../packaging/build_portable.py), smoke-tests `fgmg-survey.exe --help` and `fgmg-survey.exe version`, and uploads `FGMG-Survey-Toolkit-win64-portable`.

---

## 3. Manual Local Build (Windows or Linux)

Run these steps on the target OS (**Windows** for `.exe` builds, **Linux** for Linux portable builds).

### Prerequisites
- [uv](https://docs.astral.sh/uv/) installed (`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` on Windows)
- Git

### Build Steps
```bash
git clone https://github.com/pirx3/fgmg-survey-toolkit.git
cd fgmg-survey-toolkit
uv sync --group packaging
uv run python packaging/build_portable.py
```

Outputs are written to `dist/`:
- `dist/FGMG-Survey-Toolkit/` — runnable portable directory
- `dist/FGMG-Survey-Toolkit-v<version>-<platform>.zip` — ready-to-distribute archive

### Smoke Test
```powershell
# Windows PowerShell
.\dist\FGMG-Survey-Toolkit\fgmg-survey.exe version
.\dist\FGMG-Survey-Toolkit\fgmg-survey.exe --help
```

---

## 4. Running Directly from Source (Developers / Linux / macOS)

```bash
git clone https://github.com/pirx3/fgmg-survey-toolkit.git
cd fgmg-survey-toolkit
uv sync

# Launch GUI
uv run fgmg-survey-toolkit

# Run CLI
uv run fgmg-survey --help
```

To update an existing source checkout:
```bash
git pull
uv sync
```

---

## 5. Cutting a New Versioned Release

1. Bump the version string in **both** and update the changelog:
   - [`pyproject.toml`](../pyproject.toml) (`version = "X.Y.Z"`)
   - [`src/fgmg_survey_toolkit/__init__.py`](../src/fgmg_survey_toolkit/__init__.py) (`__version__ = "X.Y.Z"`)
   - [`CHANGELOG.md`](../CHANGELOG.md) (move `[Unreleased]` entries under `## [X.Y.Z] - YYYY-MM-DD`)
   - Run `uv lock` so `uv.lock` matches the new version (`uv sync --frozen` in CI requires it).
2. Run quality gates locally:
   ```bash
   uv run ruff format --check .
   uv run ruff check .
   uv run mypy src/
   QT_QPA_PLATFORM=offscreen uv run pytest
   ```
3. Commit, tag, and push:
   ```bash
   git add pyproject.toml uv.lock src/fgmg_survey_toolkit/__init__.py CHANGELOG.md
   git commit -m "chore: release vX.Y.Z"
   git tag vX.Y.Z
   git push origin main --tags
   ```
4. Wait for the GitHub Actions run on tag `vX.Y.Z` to finish, download `FGMG-Survey-Toolkit-vX.Y.Z-win64-portable`, and attach `FGMG-Survey-Toolkit-vX.Y.Z-win64.zip` to a new GitHub Release if distributing outside Actions.
