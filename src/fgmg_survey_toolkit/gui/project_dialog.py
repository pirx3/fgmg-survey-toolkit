"""Native PySide6 Project Settings dialog for editing shared TOML project configs."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from fgmg_survey_toolkit.core.models import VESSEL_LIST
from fgmg_survey_toolkit.core.project import (
    BaselineSpec,
    ProjectConfig,
    SensorCatalog,
    TimeSystemDefaults,
)


class _SimplePathRow(QWidget):
    def __init__(
        self,
        *,
        is_folder: bool = False,
        file_filter: str = "Images (*.png *.jpg *.jpeg);;All Files (*)",
        placeholder: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._is_folder = is_folder
        self._file_filter = file_filter

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText(placeholder)
        btn = QPushButton("Browse…", self)
        btn.clicked.connect(self._browse)
        layout.addWidget(self.edit, 1)
        layout.addWidget(btn)

    def text(self) -> str:
        return self.edit.text().strip()

    def set_text(self, value: str) -> None:
        self.edit.setText(value)

    def _browse(self) -> None:
        start = self.text() or str(Path.home())
        if self._is_folder:
            selected = QFileDialog.getExistingDirectory(self, "Select Folder", start)
        else:
            selected, _ = QFileDialog.getOpenFileName(
                self, "Select File", start, self._file_filter
            )
        if selected:
            self.edit.setText(selected)


class ProjectSettingsDialog(QDialog):
    """Modal dialog for viewing and editing a `ProjectConfig`."""

    def __init__(
        self,
        project: ProjectConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Project Settings")
        self.resize(620, 480)
        self._project = deepcopy(project)

        root = QVBoxLayout(self)
        self._tabs = QTabWidget(self)
        root.addWidget(self._tabs, 1)

        self._build_general_tab()
        self._build_sensors_tab()
        self._build_baselines_tab()

        footer_row = QHBoxLayout()
        btn_import = QPushButton("Import Setup TXT…", self)
        btn_import.setToolTip(
            "Populate fields from a mobilization *_Setup.txt configuration note."
        )
        btn_import.clicked.connect(self._import_setup_txt)
        footer_row.addWidget(btn_import)
        footer_row.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer_row.addWidget(buttons)
        root.addLayout(footer_row)

        self._populate_from(self._project)

    def _build_general_tab(self) -> None:
        tab = QWidget(self)
        form = QFormLayout(tab)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._name_edit = QLineEdit(tab)
        self._name_edit.setPlaceholderText("e.g. National Seagrass Mapping")
        self._client_edit = QLineEdit(tab)
        self._client_edit.setPlaceholderText("e.g. ISPRA")

        self._vessel_combo = QComboBox(tab)
        self._vessel_combo.setEditable(True)
        self._vessel_combo.addItems(list(VESSEL_LIST))

        self._location_edit = QLineEdit(tab)
        self._location_edit.setPlaceholderText("e.g. Trapani")

        self._company_logo = _SimplePathRow(
            placeholder="Path to company logo (relative or absolute)...",
            parent=tab,
        )
        self._client_logo = _SimplePathRow(
            placeholder="Path to client logo (relative or absolute)...",
            parent=tab,
        )
        self._default_out = _SimplePathRow(
            is_folder=True,
            placeholder="Optional default output folder...",
            parent=tab,
        )

        self._leap_spin = QSpinBox(tab)
        self._leap_spin.setRange(0, 60)
        self._leap_spin.setSuffix(" s")

        form.addRow("Project Name", self._name_edit)
        form.addRow("Client", self._client_edit)
        form.addRow("Vessel", self._vessel_combo)
        form.addRow("Location", self._location_edit)
        form.addRow("Company Logo", self._company_logo)
        form.addRow("Client Logo", self._client_logo)
        form.addRow("Default Output Folder", self._default_out)
        form.addRow("GPS/UTC Leap Seconds", self._leap_spin)

        self._tabs.addTab(tab, "General")

    def _build_sensors_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)

        ts_form = QFormLayout()
        ts_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._gnss_ts = QComboBox(tab)
        self._gnss_ts.addItems(["UTC", "GPS"])
        self._hdg_ts = QComboBox(tab)
        self._hdg_ts.addItems(["UTC", "GPS"])
        ts_form.addRow("Observed GNSS Time System", self._gnss_ts)
        ts_form.addRow("Observed Heading Time System", self._hdg_ts)
        layout.addLayout(ts_form)

        layout.addWidget(QLabel("Installed GNSS Systems (one per line):", tab))
        self._gnss_systems = QPlainTextEdit(tab)
        self._gnss_systems.setPlaceholderText(
            "POS MV GNSS Marinestar G4+\nSeapath380 GNSS Starfix G4+"
        )
        layout.addWidget(self._gnss_systems, 1)

        layout.addWidget(
            QLabel("Installed Heading / Gyro Systems (one per line):", tab)
        )
        self._hdg_systems = QPlainTextEdit(tab)
        self._hdg_systems.setPlaceholderText("POS MV V5 WaveMaster\nSeapath 380-5+")
        layout.addWidget(self._hdg_systems, 1)

        self._tabs.addTab(tab, "Sensors & Time")

    def _build_baselines_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                "Named vessel antenna baselines & heading adjustments "
                "(selectable in Heading Verification):",
                tab,
            )
        )

        self._baseline_table = QTableWidget(0, 2, tab)
        self._baseline_table.setHorizontalHeaderLabels(
            ["Baseline Name", "HDG Adjustment [deg]"]
        )
        header = self._baseline_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self._baseline_table, 1)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("Add Baseline", tab)
        btn_add.clicked.connect(self._add_baseline_row)
        btn_remove = QPushButton("Remove Selected", tab)
        btn_remove.clicked.connect(self._remove_selected_baseline)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_remove)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self._tabs.addTab(tab, "Antenna Baselines")

    def _populate_from(self, cfg: ProjectConfig) -> None:
        self._name_edit.setText(cfg.name)
        self._client_edit.setText(cfg.client)
        self._vessel_combo.setCurrentText(cfg.vessel)
        self._location_edit.setText(cfg.location)
        self._company_logo.set_text(cfg.company_logo)
        self._client_logo.set_text(cfg.client_logo)
        self._default_out.set_text(cfg.default_output_folder)
        self._leap_spin.setValue(int(cfg.leap_seconds))

        self._gnss_ts.setCurrentText(cfg.time_systems.observed_gnss)
        self._hdg_ts.setCurrentText(cfg.time_systems.observed_hdg)
        self._gnss_systems.setPlainText("\n".join(cfg.sensors.gnss_systems))
        self._hdg_systems.setPlainText("\n".join(cfg.sensors.hdg_systems))

        self._baseline_table.setRowCount(0)
        for baseline in cfg.baselines:
            self._append_baseline(baseline.name, baseline.hdg_adjustment_deg)

    def _append_baseline(self, name: str = "", adjustment: float = 0.0) -> None:
        row = self._baseline_table.rowCount()
        self._baseline_table.insertRow(row)
        self._baseline_table.setItem(row, 0, QTableWidgetItem(name))
        self._baseline_table.setItem(row, 1, QTableWidgetItem(f"{adjustment:.3f}"))

    def _add_baseline_row(self) -> None:
        self._append_baseline("New Baseline", 0.0)

    def _remove_selected_baseline(self) -> None:
        row = self._baseline_table.currentRow()
        if row >= 0:
            self._baseline_table.removeRow(row)

    def _import_setup_txt(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Import Mobilization Setup TXT",
            str(Path.home()),
            "Text Files (*.txt);;All Files (*)",
        )
        if not path_str:
            return
        try:
            imported = ProjectConfig.import_setup_txt(Path(path_str))
            # Preserve existing logos/output folder/source_path/tool_settings
            imported.company_logo = self._company_logo.text()
            imported.client_logo = self._client_logo.text()
            imported.default_output_folder = self._default_out.text()
            imported.source_path = self._project.source_path
            imported.tool_settings = self._project.tool_settings
            self._project = imported
            self._populate_from(imported)
        except Exception as exc:
            QMessageBox.warning(self, "Import Error", str(exc))

    def to_project_config(self) -> ProjectConfig:
        """Build an updated `ProjectConfig` from the dialog fields."""
        baselines: list[BaselineSpec] = []
        for row in range(self._baseline_table.rowCount()):
            name_item = self._baseline_table.item(row, 0)
            adj_item = self._baseline_table.item(row, 1)
            name = name_item.text().strip() if name_item else ""
            if not name:
                continue
            try:
                adj = float(adj_item.text().strip()) if adj_item else 0.0
            except ValueError:
                adj = 0.0
            baselines.append(BaselineSpec(name=name, hdg_adjustment_deg=adj))

        gnss_list = [
            ln.strip()
            for ln in self._gnss_systems.toPlainText().splitlines()
            if ln.strip()
        ]
        hdg_list = [
            ln.strip()
            for ln in self._hdg_systems.toPlainText().splitlines()
            if ln.strip()
        ]

        cfg = ProjectConfig(
            name=self._name_edit.text().strip(),
            client=self._client_edit.text().strip(),
            vessel=self._vessel_combo.currentText().strip() or VESSEL_LIST[0],
            location=self._location_edit.text().strip(),
            company_logo=self._company_logo.text(),
            client_logo=self._client_logo.text(),
            default_output_folder=self._default_out.text(),
            leap_seconds=self._leap_spin.value(),
            time_systems=TimeSystemDefaults(
                observed_gnss=self._gnss_ts.currentText(),
                observed_hdg=self._hdg_ts.currentText(),
            ),
            sensors=SensorCatalog(gnss_systems=gnss_list, hdg_systems=hdg_list),
            baselines=baselines,
            tool_settings=deepcopy(self._project.tool_settings),
            source_path=self._project.source_path,
        )
        cfg.company_logo = cfg.make_portable_path(cfg.company_logo)
        cfg.client_logo = cfg.make_portable_path(cfg.client_logo)
        cfg.default_output_folder = cfg.make_portable_path(cfg.default_output_folder)
        return cfg
