# Deploying DataPlotter Qt

This guide explains how to distribute, install, and release **DataPlotter Qt** on vessel or office PCs (Windows portable `.zip` or from source).

---

## 1. End-User Installation (Windows Portable ZIP — Recommended)

No Python installation, QGIS, or administrator privileges are required.

1. Download **`DataPlotter-win64-portable`** (`DataPlotter-vX.Y.Z-win64.zip`) from:
   - **GitHub Actions:** Repo → **Actions** → latest green **CI & Portable Windows Build** run → **Artifacts**, or
   - **GitHub Releases** (when tagged).
2. Extract the `.zip` archive to any writable folder (e.g., `C:\Tools\DataPlotter\`).
3. Keep all extracted files together in that folder:
   ```text
   DataPlotter/
   ├── DataPlotter.exe          # Desktop GUI (no console window)
   ├── dataplotter-cli.exe      # Batch CLI for PowerShell / CMD scripts
   ├── open_cli_shell.bat       # Opens a terminal with dataplotter-cli on PATH
   ├── README_PORTABLE.txt
   └── _internal/               # Shared runtime & libraries (do not move/delete)
   ```
4. Launch the app:
   - **GUI:** Double-click `DataPlotter.exe`.
   - **CLI:** Double-click `open_cli_shell.bat` and run `dataplotter-cli --help`.
   - *First run on Windows:* If Windows SmartScreen warns about an unsigned internal binary, click **More info → Run anyway**.
5. **Upgrading:** Simply delete or rename the old `DataPlotter/` folder and unzip the new version. Your `.toml` project configs and GUI recent-project settings are stored outside the app folder and remain intact.

> **Tip:** Inside the GUI, click **Help / Guide** in the top bar for the recommended mobilization folder structure (`01_GNSS_Raw` … `06_Reports`), `.toml` config examples, and legacy `*_Setup.txt` import steps.

---

## 2. Building the Portable Windows ZIP via GitHub Actions

Because PyInstaller bundles OS-native binaries (it cannot cross-compile Windows `.exe` files from Linux), the easiest way to produce Windows builds is the built-in workflow in [`.github/workflows/ci-and-release.yml`](../.github/workflows/ci-and-release.yml).

The workflow runs automatically on:
- Every push to `main`
- Every version tag (`v*`)
- Manual trigger (**Actions → CI & Portable Windows Build → Run workflow**)

### Pipeline Steps
1. **`lint-type-test` (`ubuntu-latest`):** Installs headless Qt6 libraries, runs `ruff format --check`, `ruff check`, `mypy src/`, and `pytest`.
2. **`build-windows-portable` (`windows-latest`):** Runs `pytest` on Windows, builds `dist/DataPlotter-vX.Y.Z-win64.zip` via [`packaging/build_portable.py`](../packaging/build_portable.py), smoke-tests `dataplotter-cli.exe --help` and `dataplotter-cli.exe version`, and uploads `DataPlotter-win64-portable`.

---

## 3. Manual Local Build (Windows or Linux)

Run these steps on the target OS (**Windows** for `.exe` builds, **Linux** for Linux portable builds).

### Prerequisites
- [uv](https://docs.astral.sh/uv/) installed (`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` on Windows)
- Git

### Build Steps
```bash
git clone https://github.com/pirx3/dataplotter-qt.git
cd dataplotter-qt
uv sync --group packaging
uv run python packaging/build_portable.py
```

Outputs are written to `dist/`:
- `dist/DataPlotter/` — runnable portable directory
- `dist/DataPlotter-v<version>-<platform>.zip` — ready-to-distribute archive

### Smoke Test
```powershell
# Windows PowerShell
.\dist\DataPlotter\dataplotter-cli.exe version
.\dist\DataPlotter\dataplotter-cli.exe --help
```

---

## 4. Running Directly from Source (Developers / Linux / macOS)

```bash
git clone https://github.com/pirx3/dataplotter-qt.git
cd dataplotter-qt
uv sync

# Launch GUI
uv run dataplotter

# Run CLI
uv run dataplotter-cli --help
```

To update an existing source checkout:
```bash
git pull
uv sync
```

---

## 5. Cutting a New Versioned Release

1. Bump the version string in **both**:
   - [`pyproject.toml`](../pyproject.toml) (`version = "X.Y.Z"`)
   - [`src/dataplotter_qt/__init__.py`](../src/dataplotter_qt/__init__.py) (`__version__ = "X.Y.Z"`)
2. Run quality gates locally:
   ```bash
   uv run ruff format --check .
   uv run ruff check .
   uv run mypy src/
   QT_QPA_PLATFORM=offscreen uv run pytest
   ```
3. Commit, tag, and push:
   ```bash
   git add pyproject.toml src/dataplotter_qt/__init__.py
   git commit -m "chore: release vX.Y.Z"
   git tag vX.Y.Z
   git push origin main --tags
   ```
4. Wait for the GitHub Actions run on tag `vX.Y.Z` to finish, download `DataPlotter-win64-portable`, and attach `DataPlotter-vX.Y.Z-win64.zip` to a new GitHub Release if distributing outside Actions.
