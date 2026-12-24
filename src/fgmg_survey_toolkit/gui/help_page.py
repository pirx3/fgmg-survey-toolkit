"""Built-in Help & Workflow Guide page for the PySide6 desktop GUI."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from fgmg_survey_toolkit import __version__

SAMPLE_FOLDER_PATHS: tuple[str, ...] = (
    "01_GNSS_Raw/TRM-AL_Raw",
    "01_GNSS_Raw/TRM-AL_Rinex",
    "01_GNSS_Raw/TRM-AC_Raw",
    "01_GNSS_Raw/TRM-AC_Rinex",
    "02_GNSS_PPP/TRM-AL_PPP_NRCAN",
    "02_GNSS_PPP/TRM-AL_PPP_IE",
    "02_GNSS_PPP/TRM-AC_PPP_NRCAN",
    "02_GNSS_PPP/TRM-AC_PPP_IE",
    "03_Observed_GNSS",
    "04_Observed_HDG",
    "05_Logos",
    "06_Reports",
    "07_SVP",
    "08_Weather",
)

SAMPLE_FOLDER_STRUCTURE = """YYYYMMDD_VESSEL_DGNSS_HDG_VERIF/
├── YYYYMMDD_VESSEL_Project.toml          # FGMG Survey Toolkit project config (shared by GUI & CLI)
├── YYYYMMDD_VESSEL_DGNSS_HDG_VERIF_Setup.txt  # Optional mobilization setup note (importable)
├── 01_GNSS_Raw/                          # Raw GNSS logs & RINEX exports
│   ├── TRM-AL_Raw/      TRM-AL_Rinex/
│   └── TRM-AC_Raw/      TRM-AC_Rinex/
├── 02_GNSS_PPP/                          # Post-processed PPP reference files
│   ├── TRM-AL_PPP_NRCAN/                 # NRCAN CSRS-PPP (.pos)
│   ├── TRM-AL_PPP_IE/                    # Inertial Explorer epochs (.txt)
│   ├── TRM-AC_PPP_NRCAN/
│   └── TRM-AC_PPP_IE/
├── 03_Observed_GNSS/                     # Qinsy / POS MV observed GNSS exports (.txt)
│   └── UTM33N/
├── 04_Observed_HDG/                      # Qinsy / POS MV observed gyro/heading exports (.txt)
├── 05_Logos/                             # Company & client logo images (PNG/JPG)
│   ├── fugro_logo.png
│   └── client_logo.png
├── 06_Reports/                           # Default output folder (PDF, HTML, CSV, PNG)
│   ├── YYYYMMDD_VESSEL_DGNSS_VERIF_<Obs>_<Ref>/
│   └── YYYYMMDD_VESSEL_HDG_VERIF_<Obs>_<Baseline>/
├── 07_SVP/                               # Optional: SVP casts (.unb, .asvp, .s01, .m1, .kmall, .all)
└── 08_Weather/                           # Optional: BOL-Weather workbooks (.xlsx)
"""

SAMPLE_TOML_TEMPLATE = """schema_version = 1

[project]
name = "National Seagrass Mapping"
client = "ISPRA"
vessel = "Arctic"
location = "Trapani"
company_logo = "05_Logos/fugro_logo.png"
client_logo = "05_Logos/client_logo.png"
default_output_folder = "06_Reports"
leap_seconds = 18

[time_systems]
observed_gnss = "UTC"
observed_hdg = "UTC"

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
"""

SAMPLE_SETUP_TXT_TEMPLATE = """Alongside Verification Settings

Vessel:                                         Arctic
Location:                                       Trapani
Client:                                         ISPRA
Project Name:                                   National Seagrass Mapping

Vector Configuration
Baseline Trimble-Along HDG adjustment [deg]:    +0.556 (normal)
Baseline Trimble-Across HDG adjustment [deg]:   -89.833
Baseline POSMV HDG adjustment [deg]:            -90.703

Leap Seconds [sec]:                             18
Observed GNSS Time System: [UTC/GPS Time]:      UTC
Observed HDG Time System: [UTC/GPS Time]:       UTC

Observed Primary GNSS Name:                     POS MV GNSS Marinestar G4+
Observed Secondary GNSS Name:                   Seapath380 GNSS Starfix G4+
Observed Primary HDG Name:                      POS MV V5 WaveMaster
Observed Secondary HDG Name:                    Seapath 380-5+
"""

_HELP_HTML = f"""
<!DOCTYPE html>
<html>
<head>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 13px;
    line-height: 1.5;
    color: #1f2937;
    margin: 8px 14px 24px 14px;
  }}
  h1 {{
    color: #012f66;
    font-size: 20px;
    margin-bottom: 4px;
    border-bottom: 2px solid #012f66;
    padding-bottom: 6px;
  }}
  h2 {{
    color: #012f66;
    font-size: 15px;
    margin-top: 20px;
    margin-bottom: 6px;
  }}
  h3 {{
    color: #374151;
    font-size: 13px;
    margin-top: 12px;
    margin-bottom: 4px;
  }}
  pre {{
    background-color: #f3f4f6;
    border: 1px solid #d1d5db;
    border-radius: 4px;
    padding: 10px 12px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
    white-space: pre;
    overflow-x: auto;
  }}
  code {{
    background-color: #f3f4f6;
    padding: 1px 4px;
    border-radius: 3px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
  }}
  table {{
    border-collapse: collapse;
    width: 100%;
    margin-top: 8px;
    margin-bottom: 12px;
    font-size: 12px;
  }}
  th {{
    background-color: #012f66;
    color: white;
    text-align: left;
    padding: 6px 8px;
  }}
  td {{
    border: 1px solid #d1d5db;
    padding: 6px 8px;
    vertical-align: top;
  }}
  tr:nth-child(even) td {{
    background-color: #f9fafb;
  }}
  .tip {{
    background-color: #eff6ff;
    border-left: 4px solid #012f66;
    padding: 8px 12px;
    margin: 10px 0;
  }}
  .release-banner {{
    background-color: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 6px 10px;
    margin: 6px 0 12px 0;
    font-size: 12px;
    color: #334155;
  }}
</style>
</head>
<body>

<h1>FGMG Survey Toolkit v{__version__} — User Guide</h1>
<div class="release-banner">
  <b>Current Release:</b> <code>v{__version__}</code> &nbsp;&middot;&nbsp;
  See <code>CHANGELOG.md</code> for full version history and release notes.
</div>
<p>
  QGIS-independent desktop GUI and batch CLI for hydrographic QC, calibration verification,
  and report generation (A4 PDF, PNG, CSV, and offline interactive Plotly HTML).
</p>

<h2>1. Basic Vessel Workflow</h2>
<ol>
  <li><b>Set up your project once per mobilization:</b> Click <b>New Project…</b> (or <b>Import Setup TXT…</b> if you already have a <code>*_Setup.txt</code> note) in the top Project Bar, review Vessel, Client, Location, Logos, Leap Seconds, Sensors, and Antenna Baselines, and save <code>&lt;project&gt;.toml</code> inside the root of your mobilization folder.</li>
  <li><b>Automatic persistence:</b> FGMG Survey Toolkit remembers your last active project file and re-opens it automatically on restart. Every tool inherits shared project metadata, logos, sensors, and baselines automatically.</li>
  <li><b>Run any tool:</b> Pick a tool from the left sidebar, select your input file(s) or folder, adjust any optional settings under <b>Advanced Parameters</b>, and click <b>Run</b>.</li>
  <li><b>Inspect deliverables:</b> Use <b>Open PDF</b>, <b>Open Interactive HTML</b>, <b>Open Map HTML</b>, <b>Open Runtime Params</b>, or <b>Open Output Folder</b> directly from the action bar.</li>
  <li><b>Batch automate in the terminal:</b> Reuse the exact same <code>.toml</code> project file with <code>fgmg-survey</code> (see §6).</li>
</ol>

<div class="tip">
  <b>Tip — Relative Paths:</b> Store logos and default output folders relative to the <code>.toml</code> file
  (for example <code>05_Logos/fugro_logo.png</code> and <code>06_Reports</code>). When you copy the campaign
  folder to a NAS or another laptop, all paths continue working without edits.
</div>

<h2>2. Recommended Project Folder Structure</h2>
<p>
  Store the FGMG Survey Toolkit <code>.toml</code> project file (and optional legacy <code>*_Setup.txt</code>)
  at the root of your verification/campaign directory alongside the numbered subfolders:
</p>
<pre>{html.escape(SAMPLE_FOLDER_STRUCTURE.strip())}</pre>

<h2>3. Project Config File Format (<code>.toml</code>)</h2>
<p>
  Project files use standard <b>TOML</b> (human-readable, supports <code># comments</code>,
  editable in <b>Project Settings…</b> or in any text editor like Notepad):
</p>
<pre>{SAMPLE_TOML_TEMPLATE.strip()}</pre>
<ul>
  <li><b><code>[project]</code></b> — shared report header metadata, portable logo/output paths, and GPS−UTC leap seconds.</li>
  <li><b><code>[time_systems]</code></b> — default time systems (<code>"UTC"</code> or <code>"GPS"</code>) for observed GNSS and Heading files.</li>
  <li><b><code>[sensors]</code></b> — installed vessel GNSS and Heading system names; automatically populate the GUI dropdowns in DGNSS and Heading Verification.</li>
  <li><b><code>[[baselines]]</code></b> — named GNSS antenna baselines with fixed heading adjustments (degrees). Selecting a baseline in <b>Heading Verification</b> automatically fills <i>Antenna Heading Adjustment (°)</i>; in CLI use <code>--baseline "Trimble-Across"</code>.</li>
  <li><b><code>[tools.&lt;tool_id&gt;]</code></b> — per-tool toggles (e.g. <code>include_histogram</code>, <code>save_png</code>) auto-saved whenever you run a tool.</li>
</ul>

<h2>4. Legacy Mobilization Setup File Format (<code>*_Setup.txt</code>)</h2>
<p>
  If your mobilization package already includes a plain-text setup sheet, click
  <b>Import Setup TXT…</b> in the Project Bar (or run <code>fgmg-survey project import-setup</code>)
  to convert it into a <code>.toml</code> project file. Recognized fields:
</p>
<pre>{SAMPLE_SETUP_TXT_TEMPLATE.strip()}</pre>
<ul>
  <li>Keys are matched case-insensitively before the last <code>:</code> on each line.</li>
  <li>Any line starting with <code>Baseline &lt;Name&gt; HDG adjustment ...: &lt;angle&gt;</code> is imported as a selectable baseline entry (trailing notes like <code>(normal)</code> are ignored safely).</li>
  <li>Any key containing <code>GNSS Name</code> or <code>HDG Name</code> is appended to the vessel sensor catalog.</li>
</ul>

<h2>5. Supported Input Data Formats</h2>
<table>
  <tr>
    <th>Tool</th>
    <th>Supported Formats</th>
    <th>Notes</th>
  </tr>
  <tr>
    <td><b>SVP Report</b> &amp; <b>SVP Comparison</b></td>
    <td><code>.unb</code> (HYO2 SSM), <code>.asvp</code> (Kongsberg), <code>.s01</code> &amp; <code>.m1</code> (MVP), <code>.kmall</code> (Kongsberg SIS 5), <code>.all</code> (Kongsberg legacy EM)</td>
    <td>SVP Report accepts a single file or a folder searched recursively and exports A4 PDF, CSV, Plotly HTML, and an interactive Leaflet cast location map HTML. SVP Comparison compares any two formats on a 0.01 m overlapping depth grid.</td>
  </tr>
  <tr>
    <td><b>DGNSS Verification</b></td>
    <td>NRCAN <code>.pos</code>, Inertial Explorer <code>.txt</code>, POS MV tab-separated <code>.txt</code>, Qinsy 3-col CSV <code>.txt</code>, Kongsberg <code>.kmall</code> &amp; <code>.all</code></td>
    <td>Enable <i>Include Delta Histograms</i> for marginal dE/dN plots; choose Primary/Secondary or Position System 1–3 under <i>Advanced Parameters</i> for <code>.kmall</code> / <code>.all</code> inputs.</td>
  </tr>
  <tr>
    <td><b>Heading Verification</b></td>
    <td>Position &amp; Vector Antenna: <code>.pos</code> / IE <code>.txt</code> / POS MV <code>.txt</code>; Observed Heading: Qinsy 2-col CSV, POS MV <code>.txt</code>, or Kongsberg <code>.kmall</code> / <code>.all</code></td>
    <td>Meridian convergence is computed per epoch via <code>pyproj</code>; antenna adjustment auto-fills from the selected project baseline; choose Primary/Secondary Kongsberg heading sensor (<code>#SKM</code> or <code>.all</code> <code>A</code>/<code>n</code>/<code>H</code>) under <i>Advanced Parameters</i>.</td>
  </tr>
  <tr>
    <td><b>System Comparison</b></td>
    <td>Any delimited ASCII/CSV (<code>,</code>, tab, <code>;</code>, <code>|</code>, whitespace)</td>
    <td>Delimiter auto-detected; 1-based header row, data start row, datetime column, and value column configurable in <i>Advanced Parameters</i>.</td>
  </tr>
  <tr>
    <td><b>Time-Series QC</b></td>
    <td>Any delimited ASCII/CSV (<code>.csv</code>, <code>.txt</code>, <code>.log</code>, <code>.dat</code> — <code>,</code>, tab, <code>;</code>, <code>|</code>, whitespace) with a mandatory datetime column (or adjacent <code>Date</code> + <code>Time</code> columns) and one or more numeric data columns</td>
    <td>Auto-detects delimiter, headers, and datetime column; live multi-column checklist in GUI; generates Stacked or Overlay WebGL Plotly HTML with basic statistics table, Mean / ±1σ / ±2σ bands, custom lower/upper accuracy limits, red exceedance highlighting, time-gap line breaks, optional rolling mean, distribution histograms, and statistics CSV.</td>
  </tr>
  <tr>
    <td><b>Weather Plots</b></td>
    <td>BOL-Weather Excel <code>.xlsx</code> (<code>openpyxl</code>)</td>
    <td>Generates wind roses, 16-sector Wind Force Shares, Sea State (Douglas), Air Temp/Pressure, and Wind Speed (kn) as PDF, PNGs, CSV, and HTML.</td>
  </tr>
  <tr>
    <td><b>Kongsberg MBES Extractor</b><br />(<code>.kmall</code> / <code>.all</code>)</td>
    <td>Kongsberg <code>.kmall</code> (SIS 5) &amp; legacy <code>.all</code> (EM 120/122/300/302/710/712/1002/2000/2040/2040C/3000/3002; single file or mixed batch folder)</td>
    <td>Fast seek-based extraction with automatic little-/big-endian detection: SVP (<code>#SVP</code> / <code>U</code> &rarr; <code>.asvp</code> &amp; CTD), Primary/Secondary Position (<code>#SPO</code> / <code>P</code>+<code>h</code> &rarr; Qinsy UTM &amp; Full CSV), Primary/Secondary Heading &amp; Motion (<code>#SKM</code> / <code>A</code>+<code>n</code>+<code>H</code>, 1 Hz or native rate), MBS Runtime Parameters (<code>#IOP</code> / binary <code>R</code> &rarr; HTML + Markdown), Canvas-accelerated Leaflet track map HTML (with optional combined All-RX &amp; per-RX achieved swath coverage from <code>#MRZ</code> or <code>XYZ88</code>/<code>Depth D</code>), and WebGL Motion plot HTML.</td>
  </tr>
</table>

<h2>6. Batch CLI Quick Reference</h2>
<pre># Convert legacy Setup.txt to a TOML project config
fgmg-survey project import-setup 20260804_ARC_DGNSS_HDG_VERIF_Setup.txt -o Arctic_ISPRA.toml

# Batch SVP Report on a folder of .unb / .asvp / .s01 / .m1 / .kmall / .all casts
fgmg-survey svp-report 07_SVP --project-file Arctic_ISPRA.toml --out 06_Reports/SVP

# Compare two SVP casts (even across different formats)
fgmg-survey svp-compare cast1.unb cast2.m1 --project-file Arctic_ISPRA.toml

# DGNSS Verification with marginal histograms
fgmg-survey dgnss-verify obs_gnss.txt ref_ppp.pos --project-file Arctic_ISPRA.toml --histogram

# Heading Verification using a named project baseline
fgmg-survey heading-verify prim.pos sec.pos obs_hdg.txt \
  --project-file Arctic_ISPRA.toml --baseline "Trimble-Across"

# Generic two-file System Comparison
fgmg-survey system-compare main.txt ref.txt --project-file Arctic_ISPRA.toml

# Interactive Time-Series Data QC on any ASCII/CSV file with limits &amp; histograms
fgmg-survey timeseries-qc sensor_log.csv --columns "Roll,Pitch,Heave" \
  --lower-limit -0.5 --upper-limit 0.5 --histogram --out 06_Reports/DataQC

# BOL-Weather Plots from .xlsx
fgmg-survey weather-plots 08_Weather/VESSEL_BOL.xlsx --project-file Arctic_ISPRA.toml

# Extract SVP, Position, Heading, Motion, Runtime &amp; Coverage from .kmall / .all folder
# (legacy alias `kmall-extract` is also supported)
fgmg-survey mbes-extract ./raw_mbes_folder --out ./mbes_ascii --1hz --coverage</pre>

</body>
</html>
"""


def create_sample_folder_structure(target_dir: Path) -> list[Path]:
    """Create the recommended mobilization folder hierarchy and starter config templates."""
    root = Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    for rel in SAMPLE_FOLDER_PATHS:
        sub = root / rel
        sub.mkdir(parents=True, exist_ok=True)
        created.append(sub)

    sample_toml = root / "Sample_Project.toml"
    if not sample_toml.exists():
        sample_toml.write_text(SAMPLE_TOML_TEMPLATE, encoding="utf-8")
        created.append(sample_toml)

    sample_txt = root / "Sample_Setup.txt"
    if not sample_txt.exists():
        sample_txt.write_text(SAMPLE_SETUP_TXT_TEMPLATE, encoding="utf-8")
        created.append(sample_txt)

    return created


class HelpPageWidget(QWidget):
    """Scrollable rich-text Help & Workflow Guide with one-click template copy actions."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        header = QLabel(
            f"<b>Help &amp; Workflow Guide</b> "
            f"<span style='color:#475569; font-size:12px;'>(Release v{__version__})</span>",
            self,
        )
        header.setStyleSheet("font-size: 16px; color: #012f66;")
        toolbar.addWidget(header)
        toolbar.addStretch(1)

        self._status_label = QLabel("", self)
        self._status_label.setStyleSheet("color: #15803d; font-size: 12px;")
        toolbar.addWidget(self._status_label)

        self._add_copy_button(
            toolbar,
            "Copy Sample .toml",
            SAMPLE_TOML_TEMPLATE,
            "Sample .toml copied!",
        )
        self._add_copy_button(
            toolbar,
            "Copy Sample Setup .txt",
            SAMPLE_SETUP_TXT_TEMPLATE,
            "Sample Setup .txt copied!",
        )
        self._add_copy_button(
            toolbar,
            "Copy Sample Folder Structure",
            SAMPLE_FOLDER_STRUCTURE,
            "Sample folder structure copied!",
            tooltip=(
                "Copy the recommended mobilization folder structure text to clipboard."
            ),
        )
        btn_create_tree = QPushButton("Create Project Folders…", self)
        btn_create_tree.setToolTip(
            "Choose a destination folder and create the recommended 01_GNSS_Raw … 08_Weather folders and starter templates."
        )
        btn_create_tree.clicked.connect(self._create_folder_structure)

        toolbar.addWidget(btn_create_tree)
        layout.addLayout(toolbar)

        self.browser = QTextBrowser(self)
        self.browser.setOpenExternalLinks(True)
        self.browser.setHtml(_HELP_HTML)
        layout.addWidget(self.browser, 1)

    def _add_copy_button(
        self,
        toolbar: QHBoxLayout,
        label: str,
        text: str,
        confirmation: str,
        *,
        tooltip: str = "",
    ) -> QPushButton:
        btn = QPushButton(label, self)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(lambda: self._copy_text(text, confirmation))
        toolbar.addWidget(btn)
        return btn

    def _copy_text(self, text: str, confirmation: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
            self._status_label.setText(confirmation)

    def _create_folder_structure(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Destination Folder for Sample Project Structure",
            str(Path.home()),
        )
        if not folder:
            return
        try:
            create_sample_folder_structure(Path(folder))
            self._status_label.setText(f"Created folders in {Path(folder).name}!")
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Could Not Create Folders",
                f"Failed to create sample project folders:\n{exc}",
            )
