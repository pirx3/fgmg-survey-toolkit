"""Native PySide6 desktop GUI built from declarative ToolSpec definitions and TOML projects."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, QSettings, Qt, QThread, QUrl
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from fgmg_survey_toolkit import __version__
from fgmg_survey_toolkit.core.project import ProjectConfig
from fgmg_survey_toolkit.core.readers.timeseries import inspect_tabular_ascii
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command
from fgmg_survey_toolkit.gui.help_page import HelpPageWidget
from fgmg_survey_toolkit.gui.project_dialog import ProjectSettingsDialog
from fgmg_survey_toolkit.gui.tool_specs import (
    REGISTERED_TOOLS,
    ParamSpec,
    ToolRunOutput,
    ToolSpec,
)
from fgmg_survey_toolkit.gui.worker import ToolWorker

_LOG_COLORS: dict[str, str] = {
    "info": "#1f2937",
    "warning": "#b45309",
    "error": "#b91c1c",
    "success": "#15803d",
}

_SETTINGS_LAST_PROJECT = "project/last_path"
_SETTINGS_RECENT_PROJECTS = "project/recent_paths"
_MAX_RECENT_PROJECTS = 8
_HELP_ITEM_ID = "__help__"


class PathPickerWidget(QWidget):
    """Line edit + native Browse File / Browse Folder buttons with drag-and-drop support."""

    def __init__(
        self,
        *,
        allow_file: bool,
        allow_dir: bool,
        file_filter: str = "All Files (*)",
        placeholder: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._allow_file = allow_file
        self._allow_dir = allow_dir
        self._file_filter = file_filter
        self.setAcceptDrops(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.line_edit = QLineEdit(self)
        self.line_edit.setPlaceholderText(placeholder)
        self.line_edit.setAcceptDrops(False)
        layout.addWidget(self.line_edit, 1)

        if allow_file:
            btn_file = QPushButton("File…" if allow_dir else "Browse…", self)
            btn_file.clicked.connect(self._pick_file)
            layout.addWidget(btn_file)

        if allow_dir:
            btn_dir = QPushButton("Folder…" if allow_file else "Browse…", self)
            btn_dir.clicked.connect(self._pick_folder)
            layout.addWidget(btn_dir)

    def _accepts_path(self, path: Path) -> bool:
        if path.is_dir():
            return self._allow_dir
        if path.is_file():
            return self._allow_file
        return False

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and self._accepts_path(Path(url.toLocalFile())):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    candidate = Path(url.toLocalFile())
                    if self._accepts_path(candidate):
                        self.set_text(str(candidate))
                        event.acceptProposedAction()
                        return
        event.ignore()

    def text(self) -> str:
        return self.line_edit.text().strip()

    def set_text(self, value: str) -> None:
        self.line_edit.setText(value)

    def _start_dir(self) -> str:
        current = self.text()
        if current:
            p = Path(current)
            if p.is_dir():
                return str(p)
            if p.parent.is_dir():
                return str(p.parent)
        return str(Path.home())

    def _pick_file(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "Select File",
            self._start_dir(),
            self._file_filter,
        )
        if selected:
            self.line_edit.setText(selected)

    def _pick_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Select Folder",
            self._start_dir(),
        )
        if selected:
            self.line_edit.setText(selected)


class OptionalDateTimeWidget(QWidget):
    """Checkbox-gated UTC datetime selector (returns ISO string or None when unchecked)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.checkbox = QCheckBox("Enable", self)
        self.dt_edit = QDateTimeEdit(QDateTime.currentDateTimeUtc(), self)
        self.dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_edit.setCalendarPopup(True)
        self.dt_edit.setEnabled(False)

        self.checkbox.toggled.connect(self.dt_edit.setEnabled)
        layout.addWidget(self.checkbox)
        layout.addWidget(self.dt_edit, 1)

    def value(self) -> str | None:
        if not self.checkbox.isChecked():
            return None
        return self.dt_edit.dateTime().toString("yyyy-MM-ddTHH:mm:ss")

    def set_value(self, raw: str | datetime | None) -> None:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            self.checkbox.setChecked(False)
            return
        if isinstance(raw, datetime):
            text = raw.strftime("%Y-%m-%dT%H:%M:%S")
        else:
            text = str(raw).strip()
        parsed = QDateTime.fromString(text, Qt.DateFormat.ISODate)
        if parsed.isValid():
            self.dt_edit.setDateTime(parsed)
            self.checkbox.setChecked(True)


class OptionalFloatWidget(QLineEdit):
    """Line edit returning an optional float (None when blank; supports 0.0 and negatives)."""

    def __init__(self, placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)

    def value(self) -> float | None:
        text = self.text().strip().replace(",", ".")
        if not text:
            return None
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"Invalid numeric limit value: '{self.text()}'") from exc

    def set_value(self, raw: Any) -> None:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            self.setText("")
            return
        self.setText(str(raw).strip())


class ColumnMultiSelectWidget(QWidget):
    """Compact checkable multi-column picker populated dynamically from an input ASCII file."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pending_selection: list[str] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)

        self.btn_all = QPushButton("Select All", self)
        self.btn_clear = QPushButton("Clear", self)
        self.btn_reload = QPushButton("Reload Columns", self)
        self.status_label = QLabel("Select an input file to load columns", self)
        self.status_label.setStyleSheet("color: #6b7280; font-size: 11px;")

        self.btn_all.clicked.connect(self.select_all)
        self.btn_clear.clicked.connect(self.clear_selection)

        btn_row.addWidget(self.btn_all)
        btn_row.addWidget(self.btn_clear)
        btn_row.addWidget(self.btn_reload)
        btn_row.addWidget(self.status_label, 1)
        layout.addLayout(btn_row)

        self.list_widget = QListWidget(self)
        self.list_widget.setMaximumHeight(135)
        self.list_widget.setMinimumHeight(72)
        layout.addWidget(self.list_widget)

    def set_columns(
        self,
        columns: list[str],
        *,
        selected: list[str] | None = None,
        status_text: str = "",
    ) -> None:
        chosen = selected if selected is not None else self._pending_selection
        chosen_set = set(chosen) if chosen else None
        self.list_widget.clear()
        for col in columns:
            item = QListWidgetItem(col, self.list_widget)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            check = (
                Qt.CheckState.Checked
                if (chosen_set is None or col in chosen_set)
                else Qt.CheckState.Unchecked
            )
            item.setCheckState(check)
        self._pending_selection = None
        if status_text:
            self.status_label.setText(status_text)
        elif columns:
            self.status_label.setText(f"{len(columns)} numeric column(s) detected")
        else:
            self.status_label.setText("No numeric columns detected")

    def select_all(self) -> None:
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked)

    def clear_selection(self) -> None:
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is not None:
                item.setCheckState(Qt.CheckState.Unchecked)

    def value(self) -> list[str]:
        if self.list_widget.count() == 0 and self._pending_selection:
            return list(self._pending_selection)
        out: list[str] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                out.append(item.text())
        return out

    def set_value(self, raw: Any) -> None:
        if raw is None:
            return
        if isinstance(raw, (list, tuple)):
            cols = [str(c).strip() for c in raw if str(c).strip()]
        elif isinstance(raw, str):
            cols = [c.strip() for c in raw.split(",") if c.strip()]
        else:
            return
        if self.list_widget.count() == 0:
            self._pending_selection = cols
            return
        col_set = set(cols)
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked
                    if item.text() in col_set
                    else Qt.CheckState.Unchecked
                )


class DeclarativeToolForm(QWidget):
    """Auto-generated parameter form for a ToolSpec with collapsible Advanced options."""

    def __init__(
        self,
        tool: ToolSpec,
        settings: QSettings,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tool = tool
        self._settings = settings
        self._widgets: dict[str, QWidget] = {}
        self._active_project: ProjectConfig | None = None

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(10)

        main_form = QFormLayout()
        main_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        main_form.setSpacing(8)

        adv_form = QFormLayout()
        adv_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        adv_form.setSpacing(8)

        has_advanced = False
        for param in tool.params:
            widget = self._create_widget(param)
            self._widgets[param.name] = widget
            label_text = f"{param.label} *" if param.required else param.label
            if param.advanced:
                has_advanced = True
                adv_form.addRow(label_text, widget)
            else:
                main_form.addRow(label_text, widget)

        root_layout.addLayout(main_form)

        if has_advanced:
            self._adv_toggle = QToolButton(self)
            self._adv_toggle.setText("Advanced Parameters")
            self._adv_toggle.setCheckable(True)
            self._adv_toggle.setChecked(False)
            self._adv_toggle.setArrowType(Qt.ArrowType.RightArrow)
            self._adv_toggle.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            self._adv_toggle.setStyleSheet(
                "QToolButton { border: none; font-weight: 600; }"
            )

            self._adv_container = QFrame(self)
            self._adv_container.setFrameShape(QFrame.Shape.StyledPanel)
            self._adv_container.setLayout(adv_form)
            self._adv_container.setVisible(False)

            self._adv_toggle.toggled.connect(self._on_toggle_advanced)
            root_layout.addWidget(self._adv_toggle)
            root_layout.addWidget(self._adv_container)

        root_layout.addStretch(1)
        self._wire_file_column_bindings()
        self.restore_settings()
        self._refresh_all_bound_columns()

    def _wire_file_column_bindings(self) -> None:
        source_params = sorted(
            {p.source_file_param for p in self.tool.params if p.source_file_param}
        )
        for src_name in source_params:
            src_widget = self._widgets.get(src_name)
            if isinstance(src_widget, PathPickerWidget):
                src_widget.line_edit.textChanged.connect(
                    lambda _txt, s=src_name: self._refresh_file_columns(s)
                )
            for aux_name in ("header_row", "value_start_row", "separator"):
                aux_widget = self._widgets.get(aux_name)
                if isinstance(aux_widget, QSpinBox):
                    aux_widget.valueChanged.connect(
                        lambda _val, s=src_name: self._refresh_file_columns(s)
                    )
                elif isinstance(aux_widget, QLineEdit):
                    aux_widget.editingFinished.connect(
                        lambda s=src_name: self._refresh_file_columns(s)
                    )
            for param in self.tool.params:
                if param.source_file_param == src_name:
                    w = self._widgets.get(param.name)
                    if isinstance(w, ColumnMultiSelectWidget):
                        w.btn_reload.clicked.connect(
                            lambda _checked=False, s=src_name: (
                                self._refresh_file_columns(s)
                            )
                        )

    def _refresh_all_bound_columns(self) -> None:
        for src_name in sorted(
            {p.source_file_param for p in self.tool.params if p.source_file_param}
        ):
            self._refresh_file_columns(src_name)

    def _refresh_file_columns(self, source_param_name: str) -> None:
        src_widget = self._widgets.get(source_param_name)
        if not isinstance(src_widget, PathPickerWidget):
            return
        raw_path = src_widget.text().strip()
        if not raw_path:
            return
        file_path = Path(raw_path)
        if not file_path.is_file():
            return

        header_w = self._widgets.get("header_row")
        start_w = self._widgets.get("value_start_row")
        sep_w = self._widgets.get("separator")
        header_row = header_w.value() if isinstance(header_w, QSpinBox) else 1
        start_row = start_w.value() if isinstance(start_w, QSpinBox) else 2
        sep_override = sep_w.text().strip() if isinstance(sep_w, QLineEdit) else ""

        try:
            preview = inspect_tabular_ascii(
                file_path,
                header_row=header_row,
                value_start_row=start_row,
                separator=sep_override or None,
            )
        except Exception as exc:
            for param in self.tool.params:
                if param.source_file_param == source_param_name:
                    w = self._widgets.get(param.name)
                    if isinstance(w, ColumnMultiSelectWidget):
                        w.set_columns([], status_text=f"Could not inspect file: {exc}")
            return

        for param in self.tool.params:
            if param.source_file_param != source_param_name:
                continue
            widget = self._widgets.get(param.name)
            if param.kind == "column_select" and isinstance(widget, QComboBox):
                options = ["Auto-detect"]
                if (
                    preview.detected_datetime_col
                    and preview.detected_datetime_col not in preview.columns
                ):
                    options.append(preview.detected_datetime_col)
                options.extend(preview.columns)
                widget.blockSignals(True)
                widget.clear()
                widget.addItems(options)
                widget.setCurrentText(preview.detected_datetime_col or "Auto-detect")
                widget.blockSignals(False)
            elif param.kind == "column_multi_select" and isinstance(
                widget, ColumnMultiSelectWidget
            ):
                cols = preview.numeric_columns or [
                    c for c in preview.columns if c != preview.detected_datetime_col
                ]
                widget.set_columns(
                    cols,
                    status_text=(
                        f"{len(cols)} numeric column(s) · "
                        f"datetime: {preview.detected_datetime_col or 'manual'}"
                    ),
                )

    def _on_toggle_advanced(self, checked: bool) -> None:
        self._adv_container.setVisible(checked)
        self._adv_toggle.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
        )

    def _create_widget(self, param: ParamSpec) -> QWidget:
        widget: QWidget
        if param.kind == "path_file_or_dir":
            widget = PathPickerWidget(
                allow_file=True,
                allow_dir=True,
                file_filter=param.file_filter,
                placeholder=param.placeholder,
                parent=self,
            )
        elif param.kind == "file":
            widget = PathPickerWidget(
                allow_file=True,
                allow_dir=False,
                file_filter=param.file_filter,
                placeholder=param.placeholder,
                parent=self,
            )
        elif param.kind == "folder":
            widget = PathPickerWidget(
                allow_file=False,
                allow_dir=True,
                placeholder=param.placeholder,
                parent=self,
            )
        elif param.kind == "str":
            edit = QLineEdit(self)
            edit.setPlaceholderText(param.placeholder)
            if param.default:
                edit.setText(str(param.default))
            widget = edit
        elif param.kind == "enum":
            combo = QComboBox(self)
            combo.setEditable(True)
            combo.addItems(list(param.choices))
            if param.default:
                combo.setCurrentText(str(param.default))
            if param.baseline_target:
                target_name = param.baseline_target
                combo.currentTextChanged.connect(
                    lambda text, t=target_name: self._on_baseline_selected(text, t)
                )
            widget = combo
        elif param.kind == "int":
            int_spin = QSpinBox(self)
            int_spin.setRange(int(param.min_value), int(param.max_value))
            int_spin.setValue(int(param.default or 0))
            widget = int_spin
        elif param.kind == "float":
            float_spin = QDoubleSpinBox(self)
            float_spin.setRange(param.min_value, param.max_value)
            float_spin.setDecimals(param.decimals)
            float_spin.setValue(float(param.default or 0.0))
            widget = float_spin
        elif param.kind == "optional_float":
            opt_float = OptionalFloatWidget(placeholder=param.placeholder, parent=self)
            opt_float.set_value(param.default)
            widget = opt_float
        elif param.kind == "column_select":
            col_combo = QComboBox(self)
            col_combo.setEditable(True)
            col_combo.addItem(str(param.default or "Auto-detect"))
            widget = col_combo
        elif param.kind == "column_multi_select":
            col_multi = ColumnMultiSelectWidget(self)
            widget = col_multi
        elif param.kind == "bool":
            checkbox = QCheckBox(self)
            checkbox.setChecked(bool(param.default))
            widget = checkbox
        elif param.kind == "datetime":
            dt_widget = OptionalDateTimeWidget(self)
            dt_widget.set_value(param.default)
            widget = dt_widget
        else:
            raise ValueError(f"Unsupported parameter kind: {param.kind}")

        if param.help_text:
            widget.setToolTip(param.help_text)
        return widget

    def get_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for param in self.tool.params:
            widget = self._widgets[param.name]
            if isinstance(widget, PathPickerWidget):
                values[param.name] = widget.text()
            elif isinstance(widget, OptionalFloatWidget):
                values[param.name] = widget.value()
            elif isinstance(widget, ColumnMultiSelectWidget):
                values[param.name] = widget.value()
            elif isinstance(widget, QLineEdit):
                values[param.name] = widget.text().strip()
            elif isinstance(widget, QComboBox):
                values[param.name] = widget.currentText().strip()
            elif isinstance(widget, QSpinBox):
                values[param.name] = widget.value()
            elif isinstance(widget, QDoubleSpinBox):
                values[param.name] = widget.value()
            elif isinstance(widget, QCheckBox):
                values[param.name] = widget.isChecked()
            elif isinstance(widget, OptionalDateTimeWidget):
                values[param.name] = widget.value()
        return values

    def set_values(self, data: dict[str, Any]) -> None:
        for param in self.tool.params:
            if param.name not in data or data[param.name] is None:
                continue
            val = data[param.name]
            widget = self._widgets[param.name]
            if isinstance(widget, PathPickerWidget):
                widget.set_text(str(val))
            elif isinstance(widget, OptionalFloatWidget):
                widget.set_value(val)
            elif isinstance(widget, ColumnMultiSelectWidget):
                widget.set_value(val)
            elif isinstance(widget, QLineEdit):
                widget.setText(str(val))
            elif isinstance(widget, QComboBox):
                widget.setCurrentText(str(val))
            elif isinstance(widget, QSpinBox):
                try:
                    widget.setValue(int(float(val)))
                except (TypeError, ValueError):
                    pass
            elif isinstance(widget, QDoubleSpinBox):
                try:
                    widget.setValue(float(val))
                except (TypeError, ValueError):
                    pass
            elif isinstance(widget, QCheckBox):
                if isinstance(val, str):
                    widget.setChecked(val.lower() in {"1", "true", "yes"})
                else:
                    widget.setChecked(bool(val))
            elif isinstance(widget, OptionalDateTimeWidget):
                widget.set_value(val)

    def _on_baseline_selected(self, baseline_name: str, target_param: str) -> None:
        if self._active_project is None:
            return
        baseline = self._active_project.find_baseline(baseline_name)
        if baseline is None:
            return
        target_widget = self._widgets.get(target_param)
        if isinstance(target_widget, QDoubleSpinBox):
            target_widget.setValue(float(baseline.hdg_adjustment_deg))

    def apply_project(self, project: ProjectConfig) -> None:
        """Populate form values and project-bound dropdown choices from an active `ProjectConfig`."""
        self._active_project = project
        baseline_bindings: list[tuple[QComboBox, str]] = []
        for param in self.tool.params:
            if param.project_choices is None:
                continue
            widget = self._widgets[param.name]
            if not isinstance(widget, QComboBox):
                continue
            if param.project_choices == "gnss_systems":
                items = list(project.sensors.gnss_systems)
            elif param.project_choices == "hdg_systems":
                items = list(project.sensors.hdg_systems)
            elif param.project_choices == "baselines":
                items = [b.name for b in project.baselines]
            else:
                items = []
            if items:
                current = widget.currentText()
                widget.blockSignals(True)
                widget.clear()
                widget.addItems(items)
                if current in items:
                    widget.setCurrentText(current)
                widget.blockSignals(False)
                if param.baseline_target:
                    baseline_bindings.append((widget, param.baseline_target))

        self.set_values(project.get_tool_settings(self.tool.tool_id))

        # Sync baseline adjustment spinbox to active baseline if not explicitly overridden
        saved_tool = project.tool_settings.get(self.tool.tool_id, {})
        for combo, target_param in baseline_bindings:
            if target_param not in saved_tool:
                self._on_baseline_selected(combo.currentText(), target_param)

    def save_settings(self) -> None:
        values = self.get_values()
        self._settings.beginGroup(f"tools/{self.tool.tool_id}")
        for param in self.tool.params:
            if not param.persist:
                continue
            val = values[param.name]
            if val is None:
                self._settings.remove(param.name)
            else:
                self._settings.setValue(param.name, val)
        self._settings.endGroup()

    def restore_settings(self) -> None:
        self._settings.beginGroup(f"tools/{self.tool.tool_id}")
        restored: dict[str, Any] = {}
        for param in self.tool.params:
            if param.persist and self._settings.contains(param.name):
                restored[param.name] = self._settings.value(param.name)
        self._settings.endGroup()
        self.set_values(restored)


class MainWindow(QMainWindow):
    """Main desktop window hosting registered hydrographic processing tools."""

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"FGMG Survey Toolkit v{__version__}")
        self.resize(1080, 780)
        self.setAcceptDrops(True)

        self._settings = settings or QSettings("FGMG", "SurveyToolkit")
        self._tools: dict[str, ToolSpec] = {t.tool_id: t for t in REGISTERED_TOOLS}
        self._forms: dict[str, DeclarativeToolForm] = {}
        self._current_tool: ToolSpec = REGISTERED_TOOLS[0]
        self._project: ProjectConfig | None = None
        self._last_output: ToolRunOutput | None = None
        self._thread: QThread | None = None
        self._worker: ToolWorker | None = None

        self._build_ui()
        self._select_tool(REGISTERED_TOOLS[0].tool_id)
        self._restore_last_project()

    def _build_ui(self) -> None:
        container = QWidget(self)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(container)

        # Top Project Bar
        project_bar = QFrame(container)
        project_bar.setFrameShape(QFrame.Shape.StyledPanel)
        project_bar.setStyleSheet(
            "QFrame { background-color: #f3f4f6; border-bottom: 1px solid #d1d5db; }"
        )
        pb_layout = QHBoxLayout(project_bar)
        pb_layout.setContentsMargins(12, 8, 12, 8)
        pb_layout.setSpacing(8)

        self._project_label = QLabel("No active project (local settings)", project_bar)
        self._project_label.setStyleSheet("font-weight: 600; color: #111827;")
        pb_layout.addWidget(self._project_label, 1)

        btn_new = QPushButton("New Project…", project_bar)
        btn_new.clicked.connect(self._new_project)
        btn_open = QPushButton("Open Project…", project_bar)
        btn_open.clicked.connect(self._open_project)
        self._btn_recent = QToolButton(project_bar)
        self._btn_recent.setText("Recent ▾")
        self._btn_recent.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._recent_menu = QMenu(self._btn_recent)
        self._btn_recent.setMenu(self._recent_menu)
        btn_import = QPushButton("Import Setup TXT…", project_bar)
        btn_import.clicked.connect(self._import_setup_txt)
        btn_edit = QPushButton("Project Settings…", project_bar)
        btn_edit.clicked.connect(self._edit_project_settings)
        btn_save = QPushButton("Save Project", project_bar)
        btn_save.clicked.connect(self._save_project)
        btn_help = QPushButton("Help / Guide", project_bar)
        btn_help.clicked.connect(self.show_help_page)

        for widget in (
            btn_new,
            btn_open,
            self._btn_recent,
            btn_import,
            btn_edit,
            btn_save,
            btn_help,
        ):
            pb_layout.addWidget(widget)
        self._refresh_recent_menu()

        outer.addWidget(project_bar)

        # Main horizontal splitter
        splitter = QSplitter(Qt.Orientation.Horizontal, container)
        outer.addWidget(splitter, 1)

        # Left navigation sidebar
        sidebar = QWidget(splitter)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(10, 10, 6, 10)
        sidebar_layout.setSpacing(8)

        app_label = QLabel("<b>FGMG Survey Toolkit</b>", sidebar)
        app_label.setStyleSheet("font-size: 16px;")
        sidebar_layout.addWidget(app_label)

        sub_label = QLabel("Hydrographic QC & Reporting", sidebar)
        sub_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        sidebar_layout.addWidget(sub_label)

        self._tool_list = QListWidget(sidebar)
        self._tool_list.setMinimumWidth(190)
        for tool in REGISTERED_TOOLS:
            item = QListWidgetItem(f"{tool.name}\n  {tool.category}")
            item.setData(Qt.ItemDataRole.UserRole, tool.tool_id)
            self._tool_list.addItem(item)
        help_item = QListWidgetItem("Help & Guide\n  Workflow & Configs")
        help_item.setData(Qt.ItemDataRole.UserRole, _HELP_ITEM_ID)
        self._tool_list.addItem(help_item)
        self._tool_list.currentItemChanged.connect(self._on_tool_item_changed)
        sidebar_layout.addWidget(self._tool_list, 1)

        hint_label = QLabel(
            "Batch CLI available via:\nfgmg-survey svp-report <path> -p project.toml",
            sidebar,
        )
        hint_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        hint_label.setWordWrap(True)
        sidebar_layout.addWidget(hint_label)

        # Right stacked pages: index 0 = Tool workspace, index 1 = Help page
        self._right_stack = QStackedWidget(splitter)
        workspace = QWidget(self._right_stack)
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(12, 12, 12, 12)
        ws_layout.setSpacing(10)

        self._title_label = QLabel("", workspace)
        self._title_label.setStyleSheet("font-size: 18px; font-weight: 700;")
        self._desc_label = QLabel("", workspace)
        self._desc_label.setWordWrap(True)
        self._desc_label.setStyleSheet("color: #4b5563;")
        ws_layout.addWidget(self._title_label)
        ws_layout.addWidget(self._desc_label)

        # Scrollable declarative form area
        self._form_scroll = QScrollArea(workspace)
        self._form_scroll.setWidgetResizable(True)
        self._form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        ws_layout.addWidget(self._form_scroll, 3)

        # Action bar
        action_row = QHBoxLayout()
        self._btn_run = QPushButton("Run", workspace)
        self._btn_run.setMinimumHeight(34)
        self._btn_run.setStyleSheet(
            "QPushButton { background-color: #012f66; color: white; "
            "font-weight: 600; padding: 6px 20px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #9ca3af; }"
        )
        self._btn_run.clicked.connect(self._run_current_tool)

        self._btn_cancel = QPushButton("Cancel", workspace)
        self._btn_cancel.setMinimumHeight(34)
        self._btn_cancel.setEnabled(False)
        self._btn_cancel.clicked.connect(self._cancel_run)

        self._btn_open_folder = QPushButton("Open Output Folder", workspace)
        self._btn_open_folder.setEnabled(False)
        self._btn_open_folder.clicked.connect(self._open_output_folder)

        self._btn_open_pdf = QPushButton("Open PDF", workspace)
        self._btn_open_pdf.setEnabled(False)
        self._btn_open_pdf.clicked.connect(self._open_primary_pdf)

        self._btn_open_html = QPushButton("Open Interactive HTML", workspace)
        self._btn_open_html.setEnabled(False)
        self._btn_open_html.clicked.connect(self._open_primary_html)

        self._btn_open_map = QPushButton("Open Map HTML", workspace)
        self._btn_open_map.setEnabled(False)
        self._btn_open_map.clicked.connect(self._open_primary_map)

        self._btn_open_runtime = QPushButton("Open Runtime Params", workspace)
        self._btn_open_runtime.setEnabled(False)
        self._btn_open_runtime.setVisible(False)
        self._btn_open_runtime.clicked.connect(self._open_primary_runtime)

        self._btn_copy_cli = QPushButton("Copy CLI Command", workspace)
        self._btn_copy_cli.setToolTip(
            "Copy the equivalent fgmg-survey CLI command for the current form to clipboard."
        )
        self._btn_copy_cli.clicked.connect(self._copy_cli_command)

        self._btn_clear_log = QPushButton("Clear Log", workspace)
        self._btn_clear_log.clicked.connect(self._clear_log)

        action_row.addWidget(self._btn_run)
        action_row.addWidget(self._btn_cancel)
        action_row.addWidget(self._btn_open_folder)
        action_row.addWidget(self._btn_open_pdf)
        action_row.addWidget(self._btn_open_html)
        action_row.addWidget(self._btn_open_map)
        action_row.addWidget(self._btn_open_runtime)
        action_row.addStretch(1)
        action_row.addWidget(self._btn_copy_cli)
        action_row.addWidget(self._btn_clear_log)
        ws_layout.addLayout(action_row)

        # Progress bar + Log console
        self._progress = QProgressBar(workspace)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        ws_layout.addWidget(self._progress)

        self._log_view = QPlainTextEdit(workspace)
        self._log_view.setReadOnly(True)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        mono.setPointSize(9)
        self._log_view.setFont(mono)
        self._log_view.setMinimumHeight(170)
        ws_layout.addWidget(self._log_view, 2)

        self._help_page = HelpPageWidget(self._right_stack)
        self._right_stack.addWidget(workspace)
        self._right_stack.addWidget(self._help_page)
        self._right_stack.setCurrentIndex(0)

        splitter.setSizes([215, 865])
        self._tool_list.setCurrentRow(0)

    # --- Project Management ---

    @property
    def active_project(self) -> ProjectConfig | None:
        return self._project

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".toml"):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".toml"):
                    try:
                        cfg = ProjectConfig.load(Path(url.toLocalFile()))
                        self.set_active_project(cfg)
                        self.append_log(
                            "info", f"Opened dropped project: {cfg.source_path}"
                        )
                        event.acceptProposedAction()
                    except Exception as exc:
                        QMessageBox.warning(self, "Could Not Open Project", str(exc))
                    return
        event.ignore()

    def _get_recent_projects(self) -> list[str]:
        raw = self._settings.value(_SETTINGS_RECENT_PROJECTS)
        if isinstance(raw, list):
            return [str(p) for p in raw if str(p).strip()]
        if isinstance(raw, str) and raw.strip():
            return [raw.strip()]
        return []

    def _record_recent_project(self, path: Path) -> None:
        path_str = str(path.resolve())
        recent = [p for p in self._get_recent_projects() if p != path_str]
        recent.insert(0, path_str)
        self._settings.setValue(
            _SETTINGS_RECENT_PROJECTS, recent[:_MAX_RECENT_PROJECTS]
        )
        self._refresh_recent_menu()

    def _refresh_recent_menu(self) -> None:
        self._recent_menu.clear()
        recent = [p for p in self._get_recent_projects() if Path(p).is_file()]
        if not recent:
            empty = QAction("(No recent projects)", self._recent_menu)
            empty.setEnabled(False)
            self._recent_menu.addAction(empty)
            return
        for path_str in recent:
            p = Path(path_str)
            action = QAction(f"{p.name}  ({p.parent})", self._recent_menu)
            action.triggered.connect(
                lambda _checked=False, target=p: self._open_project_path(target)
            )
            self._recent_menu.addAction(action)

    def _open_project_path(self, path: Path) -> None:
        try:
            cfg = ProjectConfig.load(path)
            self.set_active_project(cfg)
            self.append_log("info", f"Opened project: {path}")
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Open Project", str(exc))

    def set_active_project(
        self, project: ProjectConfig, *, remember: bool = True
    ) -> None:
        """Apply a `ProjectConfig` across all loaded forms and update the Project Bar."""
        self._project = project
        if remember and project.source_path is not None:
            self._settings.setValue(_SETTINGS_LAST_PROJECT, str(project.source_path))
            self._record_recent_project(project.source_path)
        self._refresh_project_label()
        for form in self._forms.values():
            form.apply_project(project)

    def _refresh_project_label(self) -> None:
        if self._project is None:
            self._project_label.setText("No active project (local settings)")
            return
        name = self._project.name or "(Unnamed Project)"
        meta = " — ".join(
            part for part in (self._project.vessel, self._project.client) if part
        )
        file_tag = (
            f"  [{self._project.source_path.name}]"
            if self._project.source_path is not None
            else "  [unsaved]"
        )
        summary = f"Project: {name}" + (f" ({meta})" if meta else "") + file_tag
        self._project_label.setText(summary)

    def _restore_last_project(self) -> None:
        raw_path = self._settings.value(_SETTINGS_LAST_PROJECT)
        if not raw_path:
            return
        path = Path(str(raw_path))
        if not path.is_file():
            return
        try:
            project = ProjectConfig.load(path)
            self.set_active_project(project, remember=False)
            self.append_log("info", f"Restored project: {path}")
        except Exception as exc:
            self.append_log(
                "warning", f"Could not restore last project ({path}): {exc}"
            )

    def _new_project(self) -> None:
        dialog = ProjectSettingsDialog(ProjectConfig(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dialog.to_project_config()
        self.set_active_project(cfg, remember=False)
        self._save_project()

    def _open_project(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open FGMG Survey Project",
            str(Path.home()),
            "FGMG Survey Project (*.toml);;All Files (*)",
        )
        if not path_str:
            return
        try:
            cfg = ProjectConfig.load(Path(path_str))
            self.set_active_project(cfg)
            self.append_log("info", f"Opened project: {path_str}")
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Open Project", str(exc))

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
            dialog = ProjectSettingsDialog(imported, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                cfg = dialog.to_project_config()
                self.set_active_project(cfg, remember=False)
                self.append_log("success", f"Imported setup from {path_str}")
                self._save_project()
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _edit_project_settings(self) -> None:
        current = self._project or ProjectConfig()
        dialog = ProjectSettingsDialog(current, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dialog.to_project_config()
        self.set_active_project(updated)
        if updated.source_path is not None:
            updated.save()
            self.append_log("info", f"Updated project settings: {updated.source_path}")

    def closeEvent(self, event: QCloseEvent) -> None:
        """Cooperatively cancel and join any running worker thread before closing."""
        if self._thread is not None and self._thread.isRunning():
            if self._worker is not None:
                self._worker.request_cancel()
            self._thread.quit()
            if not self._thread.wait(5000):
                QMessageBox.warning(
                    self,
                    "Processing Still Running",
                    "A processing task is still shutting down. Please wait a moment and try closing again.",
                )
                event.ignore()
                return
        super().closeEvent(event)

    def _try_get_current_values(self) -> dict[str, Any] | None:
        try:
            return self.current_form.get_values()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Parameter", str(exc))
            return None

    def _save_project(self) -> None:
        values = self._try_get_current_values()
        if values is None:
            return
        if self._project is None:
            self._project = ProjectConfig()
        # Capture current form tool settings before saving
        self._project.update_tool_settings(
            self._current_tool.tool_id,
            values,
            exclude=self._current_tool.project_exclude,
        )
        target = self._project.source_path
        if target is None:
            default_name = (
                f"{self._project.vessel}_{self._project.client or 'project'}.toml"
            ).replace(" ", "_")
            path_str, _ = QFileDialog.getSaveFileName(
                self,
                "Save FGMG Survey Project",
                str(Path.home() / default_name),
                "FGMG Survey Project (*.toml)",
            )
            if not path_str:
                return
            target = Path(path_str)
            if target.suffix.lower() != ".toml":
                target = target.with_suffix(".toml")
        saved = self._project.save(target)
        self._settings.setValue(_SETTINGS_LAST_PROJECT, str(saved))
        self._record_recent_project(saved)
        self._refresh_project_label()
        self.append_log("info", f"Saved project to {saved}")

    def current_cli_command(self) -> str:
        """Build the equivalent CLI command for the currently selected tool form."""
        proj_path = self._project.source_path if self._project is not None else None
        return build_cli_command(
            self._current_tool.tool_id,
            self.current_form.get_values(),
            project_path=proj_path,
        )

    def _copy_cli_command(self) -> None:
        values = self._try_get_current_values()
        if values is None:
            return
        proj_path = self._project.source_path if self._project is not None else None
        cmd = build_cli_command(
            self._current_tool.tool_id,
            values,
            project_path=proj_path,
        )
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(cmd)
        self.append_log("info", f"Copied CLI command:\n  {cmd}")

    # --- Tool Selection & Execution ---

    def show_help_page(self) -> None:
        """Display the built-in Help & Workflow Guide page."""
        self._right_stack.setCurrentWidget(self._help_page)
        for row in range(self._tool_list.count()):
            item = self._tool_list.item(row)
            if (
                item is not None
                and item.data(Qt.ItemDataRole.UserRole) == _HELP_ITEM_ID
            ):
                self._tool_list.blockSignals(True)
                self._tool_list.setCurrentRow(row)
                self._tool_list.blockSignals(False)
                break

    def _on_tool_item_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            return
        tool_id = str(current.data(Qt.ItemDataRole.UserRole))
        if tool_id == _HELP_ITEM_ID:
            self._right_stack.setCurrentWidget(self._help_page)
            return
        self._select_tool(tool_id)

    def _select_tool(self, tool_id: str) -> None:
        tool = self._tools[tool_id]
        self._current_tool = tool
        self._title_label.setText(tool.name)
        self._desc_label.setText(tool.description)

        if tool_id not in self._forms:
            form = DeclarativeToolForm(tool, self._settings, self)
            if self._project is not None:
                form.apply_project(self._project)
            self._forms[tool_id] = form

        self._form_scroll.takeWidget()
        self._form_scroll.setWidget(self._forms[tool_id])
        self._right_stack.setCurrentIndex(0)

    @property
    def current_form(self) -> DeclarativeToolForm:
        return self._forms[self._current_tool.tool_id]

    def append_log(self, level: str, message: str) -> None:
        cursor = self._log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(Qt.GlobalColor.black)
        color_hex = _LOG_COLORS.get(level)
        if color_hex:
            fmt.setForeground(QColor(color_hex))
        cursor.insertText(f"[{level.upper():7s}] {message}\n", fmt)
        self._log_view.setTextCursor(cursor)
        self._log_view.ensureCursorVisible()

    def _clear_log(self) -> None:
        self._log_view.clear()

    def _set_running_state(self, running: bool) -> None:
        self._btn_run.setEnabled(not running)
        self._btn_run.setText("Running…" if running else "Run")
        self._btn_cancel.setEnabled(running)
        self._tool_list.setEnabled(not running)

    def _run_current_tool(self) -> None:
        form = self.current_form
        values = self._try_get_current_values()
        if values is None:
            return

        missing = [
            p.label
            for p in self._current_tool.params
            if p.required and not str(values.get(p.name, "")).strip()
        ]
        if missing:
            QMessageBox.warning(
                self,
                "Missing Required Fields",
                "Please fill in:\n- " + "\n- ".join(missing),
            )
            return

        form.save_settings()
        if self._project is not None and self._project.source_path is not None:
            self._project.update_tool_settings(
                self._current_tool.tool_id,
                values,
                exclude=self._current_tool.project_exclude,
            )
            try:
                self._project.save()
            except Exception as exc:
                self.append_log("warning", f"Could not auto-save project: {exc}")

        self._progress.setValue(0)
        self._last_output = None
        self._update_output_buttons()
        self.append_log("info", f"Starting {self._current_tool.name}…")
        self._set_running_state(True)

        self._thread = QThread(self)
        self._worker = ToolWorker(self._current_tool, values)
        self._worker.moveToThread(self._thread)

        self._thread.started.connect(self._worker.run)
        self._worker.log_received.connect(self.append_log)
        self._worker.progress_changed.connect(self._progress.setValue)
        self._worker.succeeded.connect(self._on_run_succeeded)
        self._worker.cancelled.connect(self._on_run_cancelled)
        self._worker.failed.connect(self._on_run_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)

        self._thread.start()

    def _cancel_run(self) -> None:
        if self._worker is not None:
            self._worker.request_cancel()
            self._btn_cancel.setEnabled(False)
            self.append_log("warning", "Cancellation requested…")

    def _on_run_succeeded(self, output: ToolRunOutput) -> None:
        self._last_output = output
        self._progress.setValue(100)
        self.append_log("success", output.summary)
        self._update_output_buttons()

    def _on_run_cancelled(self) -> None:
        self.append_log("warning", "Run cancelled by user.")

    def _on_run_failed(self, error_msg: str) -> None:
        self.append_log("error", f"Run failed: {error_msg}")
        QMessageBox.critical(self, "Processing Error", error_msg)

    def _on_thread_finished(self) -> None:
        self._set_running_state(False)
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = None
        self._worker = None

    def _update_output_buttons(self) -> None:
        out = self._last_output
        self._btn_open_folder.setEnabled(out is not None and out.output_folder.exists())
        self._btn_open_pdf.setEnabled(
            out is not None and out.primary_pdf is not None and out.primary_pdf.exists()
        )
        self._btn_open_html.setEnabled(
            out is not None
            and out.primary_html is not None
            and out.primary_html.exists()
        )
        self._btn_open_map.setEnabled(
            out is not None and out.primary_map is not None and out.primary_map.exists()
        )
        has_runtime = (
            out is not None
            and out.primary_runtime_html is not None
            and out.primary_runtime_html.exists()
        )
        self._btn_open_runtime.setVisible(has_runtime)
        self._btn_open_runtime.setEnabled(has_runtime)

    def _open_local_path(self, path: Path | None) -> None:
        if path is not None and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_output_folder(self) -> None:
        if self._last_output:
            self._open_local_path(self._last_output.output_folder)

    def _open_primary_pdf(self) -> None:
        if self._last_output:
            self._open_local_path(self._last_output.primary_pdf)

    def _open_primary_html(self) -> None:
        if self._last_output:
            self._open_local_path(self._last_output.primary_html)

    def _open_primary_map(self) -> None:
        if self._last_output:
            self._open_local_path(self._last_output.primary_map)

    def _open_primary_runtime(self) -> None:
        if self._last_output:
            self._open_local_path(self._last_output.primary_runtime_html)


def main() -> int:
    """Launch the FGMG Survey Toolkit desktop application."""
    app = QApplication(sys.argv)
    app.setApplicationName("FGMG Survey Toolkit")
    app.setOrganizationName("FGMG")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
