"""Native PySide6 desktop GUI built from declarative ToolSpec definitions and TOML projects."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings, Qt, QThread, QUrl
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
from fgmg_survey_toolkit.core.readers.timeseries import (
    TabularAsciiPreview,
    inspect_tabular_ascii,
)
from fgmg_survey_toolkit.gui.cli_builder import build_cli_command
from fgmg_survey_toolkit.gui.help_page import HelpPageWidget
from fgmg_survey_toolkit.gui.project_dialog import ProjectSettingsDialog
from fgmg_survey_toolkit.gui.tool_specs import (
    REGISTERED_TOOLS,
    ParamKind,
    ParamSpec,
    ToolRunOutput,
    ToolSpec,
)
from fgmg_survey_toolkit.gui.widgets import (
    ColumnMultiSelectWidget,
    OptionalDateTimeWidget,
    OptionalFloatWidget,
    PathPickerWidget,
)
from fgmg_survey_toolkit.gui.worker import ToolWorker

__all__ = [
    "DeclarativeToolForm",
    "MainWindow",
    "PathPickerWidget",
    "RecentProjectsStore",
    "main",
]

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
_DEFAULT_WINDOW_SIZE: tuple[int, int] = (1080, 780)
_SIDEBAR_SPLITTER_SIZES: list[int] = [215, 865]
_WORKER_SHUTDOWN_TIMEOUT_MS = 5000


def _path_exists(path: Path | None) -> bool:
    return path is not None and path.exists()


class RecentProjectsStore:
    """QSettings-backed persistence for the active and recently opened TOML projects."""

    def __init__(
        self,
        settings: QSettings,
        *,
        max_items: int = _MAX_RECENT_PROJECTS,
    ) -> None:
        self._settings = settings
        self._max_items = max_items

    def get_recent(self) -> list[str]:
        raw = self._settings.value(_SETTINGS_RECENT_PROJECTS)
        if isinstance(raw, list):
            return [str(p) for p in raw if str(p).strip()]
        if isinstance(raw, str) and raw.strip():
            return [raw.strip()]
        return []

    def get_existing_recent(self) -> list[Path]:
        return [Path(p) for p in self.get_recent() if Path(p).is_file()]

    def record(self, path: Path) -> None:
        path_str = str(path.resolve())
        recent = [p for p in self.get_recent() if p != path_str]
        recent.insert(0, path_str)
        self._settings.setValue(_SETTINGS_RECENT_PROJECTS, recent[: self._max_items])

    def get_last(self) -> Path | None:
        raw_path = self._settings.value(_SETTINGS_LAST_PROJECT)
        if not raw_path:
            return None
        path = Path(str(raw_path))
        return path if path.is_file() else None

    def set_last(self, path: Path) -> None:
        self._settings.setValue(_SETTINGS_LAST_PROJECT, str(path))


@dataclass(frozen=True, slots=True)
class _ParamWidgetAdapter:
    create: Callable[[DeclarativeToolForm, ParamSpec], QWidget]
    get_value: Callable[[Any], Any]
    set_value: Callable[[Any, Any], None]


def _make_path_picker_factory(
    *, allow_file: bool, allow_dir: bool
) -> Callable[[DeclarativeToolForm, ParamSpec], QWidget]:
    def _create(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
        kwargs: dict[str, Any] = {
            "allow_file": allow_file,
            "allow_dir": allow_dir,
            "placeholder": param.placeholder,
            "parent": form,
        }
        if allow_file:
            kwargs["file_filter"] = param.file_filter
        return PathPickerWidget(**kwargs)

    return _create


def _create_str_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    edit = QLineEdit(form)
    edit.setPlaceholderText(param.placeholder)
    if param.default:
        edit.setText(str(param.default))
    return edit


def _create_enum_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    combo = QComboBox(form)
    combo.setEditable(True)
    combo.addItems(list(param.choices))
    if param.default:
        combo.setCurrentText(str(param.default))
    if param.baseline_target:
        target_name = param.baseline_target
        combo.currentTextChanged.connect(
            lambda text, t=target_name: form._on_baseline_selected(text, t)
        )
    return combo


def _create_int_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    spin = QSpinBox(form)
    spin.setRange(int(param.min_value), int(param.max_value))
    spin.setValue(int(param.default or 0))
    return spin


def _create_float_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    spin = QDoubleSpinBox(form)
    spin.setRange(param.min_value, param.max_value)
    spin.setDecimals(param.decimals)
    spin.setValue(float(param.default or 0.0))
    return spin


def _create_optional_float_widget(
    form: DeclarativeToolForm, param: ParamSpec
) -> QWidget:
    widget = OptionalFloatWidget(placeholder=param.placeholder, parent=form)
    widget.set_value(param.default)
    return widget


def _create_column_select_widget(
    form: DeclarativeToolForm, param: ParamSpec
) -> QWidget:
    combo = QComboBox(form)
    combo.setEditable(True)
    combo.addItem(str(param.default or "Auto-detect"))
    return combo


def _create_column_multi_select_widget(
    form: DeclarativeToolForm, param: ParamSpec
) -> QWidget:
    del param
    return ColumnMultiSelectWidget(form)


def _create_bool_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    checkbox = QCheckBox(form)
    checkbox.setChecked(bool(param.default))
    return checkbox


def _create_datetime_widget(form: DeclarativeToolForm, param: ParamSpec) -> QWidget:
    widget = OptionalDateTimeWidget(form)
    widget.set_value(param.default)
    return widget


def _set_spin_int(widget: QSpinBox, val: Any) -> None:
    try:
        widget.setValue(int(float(val)))
    except (TypeError, ValueError):
        pass


def _set_spin_float(widget: QDoubleSpinBox, val: Any) -> None:
    try:
        widget.setValue(float(val))
    except (TypeError, ValueError):
        pass


def _set_checkbox_bool(widget: QCheckBox, val: Any) -> None:
    if isinstance(val, str):
        widget.setChecked(val.lower() in {"1", "true", "yes"})
    else:
        widget.setChecked(bool(val))


def _get_path_value(widget: PathPickerWidget) -> str:
    return widget.text()


def _set_path_value(widget: PathPickerWidget, val: Any) -> None:
    widget.set_text(str(val))


def _get_combo_value(widget: QComboBox) -> str:
    return widget.currentText().strip()


def _set_combo_value(widget: QComboBox, val: Any) -> None:
    widget.setCurrentText(str(val))


_PARAM_WIDGET_ADAPTERS: dict[ParamKind, _ParamWidgetAdapter] = {
    "path_file_or_dir": _ParamWidgetAdapter(
        create=_make_path_picker_factory(allow_file=True, allow_dir=True),
        get_value=_get_path_value,
        set_value=_set_path_value,
    ),
    "file": _ParamWidgetAdapter(
        create=_make_path_picker_factory(allow_file=True, allow_dir=False),
        get_value=_get_path_value,
        set_value=_set_path_value,
    ),
    "folder": _ParamWidgetAdapter(
        create=_make_path_picker_factory(allow_file=False, allow_dir=True),
        get_value=_get_path_value,
        set_value=_set_path_value,
    ),
    "str": _ParamWidgetAdapter(
        create=_create_str_widget,
        get_value=lambda w: w.text().strip(),
        set_value=lambda w, v: w.setText(str(v)),
    ),
    "enum": _ParamWidgetAdapter(
        create=_create_enum_widget,
        get_value=_get_combo_value,
        set_value=_set_combo_value,
    ),
    "int": _ParamWidgetAdapter(
        create=_create_int_widget,
        get_value=lambda w: w.value(),
        set_value=_set_spin_int,
    ),
    "float": _ParamWidgetAdapter(
        create=_create_float_widget,
        get_value=lambda w: w.value(),
        set_value=_set_spin_float,
    ),
    "optional_float": _ParamWidgetAdapter(
        create=_create_optional_float_widget,
        get_value=lambda w: w.value(),
        set_value=lambda w, v: w.set_value(v),
    ),
    "column_select": _ParamWidgetAdapter(
        create=_create_column_select_widget,
        get_value=_get_combo_value,
        set_value=_set_combo_value,
    ),
    "column_multi_select": _ParamWidgetAdapter(
        create=_create_column_multi_select_widget,
        get_value=lambda w: w.value(),
        set_value=lambda w, v: w.set_value(v),
    ),
    "bool": _ParamWidgetAdapter(
        create=_create_bool_widget,
        get_value=lambda w: w.isChecked(),
        set_value=_set_checkbox_bool,
    ),
    "datetime": _ParamWidgetAdapter(
        create=_create_datetime_widget,
        get_value=lambda w: w.value(),
        set_value=lambda w, v: w.set_value(v),
    ),
}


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

    def _read_parse_options(self) -> tuple[int, int, str | None]:
        header_w = self._widgets.get("header_row")
        start_w = self._widgets.get("value_start_row")
        sep_w = self._widgets.get("separator")
        header_row = header_w.value() if isinstance(header_w, QSpinBox) else 1
        start_row = start_w.value() if isinstance(start_w, QSpinBox) else 2
        sep_override = sep_w.text().strip() if isinstance(sep_w, QLineEdit) else ""
        return header_row, start_row, sep_override or None

    def _show_column_inspect_error(
        self, source_param_name: str, exc: Exception
    ) -> None:
        for param in self.tool.params:
            if param.source_file_param != source_param_name:
                continue
            widget = self._widgets.get(param.name)
            if isinstance(widget, ColumnMultiSelectWidget):
                widget.set_columns([], status_text=f"Could not inspect file: {exc}")

    def _apply_column_preview(
        self, source_param_name: str, preview: TabularAsciiPreview
    ) -> None:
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

        header_row, start_row, separator = self._read_parse_options()
        try:
            preview = inspect_tabular_ascii(
                file_path,
                header_row=header_row,
                value_start_row=start_row,
                separator=separator,
            )
        except Exception as exc:
            self._show_column_inspect_error(source_param_name, exc)
            return

        self._apply_column_preview(source_param_name, preview)

    def _on_toggle_advanced(self, checked: bool) -> None:
        self._adv_container.setVisible(checked)
        self._adv_toggle.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
        )

    def _create_widget(self, param: ParamSpec) -> QWidget:
        adapter = _PARAM_WIDGET_ADAPTERS.get(param.kind)
        if adapter is None:
            raise ValueError(f"Unsupported parameter kind: {param.kind}")
        widget = adapter.create(self, param)
        if param.help_text:
            widget.setToolTip(param.help_text)
        return widget

    def get_values(self) -> dict[str, Any]:
        return {
            param.name: _PARAM_WIDGET_ADAPTERS[param.kind].get_value(
                self._widgets[param.name]
            )
            for param in self.tool.params
        }

    def set_values(self, data: dict[str, Any]) -> None:
        for param in self.tool.params:
            if param.name not in data or data[param.name] is None:
                continue
            _PARAM_WIDGET_ADAPTERS[param.kind].set_value(
                self._widgets[param.name], data[param.name]
            )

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
        self.resize(*_DEFAULT_WINDOW_SIZE)
        self.setAcceptDrops(True)

        self._settings = settings or QSettings("FGMG", "SurveyToolkit")
        self._recent_store = RecentProjectsStore(self._settings)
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

        outer.addWidget(self._build_project_bar(container))

        splitter = QSplitter(Qt.Orientation.Horizontal, container)
        outer.addWidget(splitter, 1)

        self._build_sidebar(splitter)

        self._right_stack = QStackedWidget(splitter)
        workspace = self._build_workspace(self._right_stack)
        self._help_page = HelpPageWidget(self._right_stack)
        self._right_stack.addWidget(workspace)
        self._right_stack.addWidget(self._help_page)
        self._right_stack.setCurrentIndex(0)

        splitter.setSizes(_SIDEBAR_SPLITTER_SIZES)
        self._tool_list.setCurrentRow(0)

    def _build_project_bar(self, parent: QWidget) -> QFrame:
        project_bar = QFrame(parent)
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
        return project_bar

    def _build_sidebar(self, parent: QWidget) -> QWidget:
        sidebar = QWidget(parent)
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
        return sidebar

    def _build_workspace(self, parent: QWidget) -> QWidget:
        workspace = QWidget(parent)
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

        self._form_scroll = QScrollArea(workspace)
        self._form_scroll.setWidgetResizable(True)
        self._form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        ws_layout.addWidget(self._form_scroll, 3)

        ws_layout.addLayout(self._build_action_bar(workspace))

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
        return workspace

    def _build_action_bar(self, parent: QWidget) -> QHBoxLayout:
        action_row = QHBoxLayout()
        self._btn_run = QPushButton("Run", parent)
        self._btn_run.setMinimumHeight(34)
        self._btn_run.setStyleSheet(
            "QPushButton { background-color: #012f66; color: white; "
            "font-weight: 600; padding: 6px 20px; border-radius: 4px; }"
            "QPushButton:disabled { background-color: #9ca3af; }"
        )
        self._btn_run.clicked.connect(self._run_current_tool)

        self._btn_cancel = QPushButton("Cancel", parent)
        self._btn_cancel.setMinimumHeight(34)
        self._btn_cancel.setEnabled(False)
        self._btn_cancel.clicked.connect(self._cancel_run)

        self._btn_open_folder = QPushButton("Open Output Folder", parent)
        self._btn_open_folder.setEnabled(False)
        self._btn_open_folder.clicked.connect(
            lambda: self._open_output_attr("output_folder")
        )

        self._btn_open_pdf = QPushButton("Open PDF", parent)
        self._btn_open_pdf.setEnabled(False)
        self._btn_open_pdf.clicked.connect(
            lambda: self._open_output_attr("primary_pdf")
        )

        self._btn_open_html = QPushButton("Open Interactive HTML", parent)
        self._btn_open_html.setEnabled(False)
        self._btn_open_html.clicked.connect(
            lambda: self._open_output_attr("primary_html")
        )

        self._btn_open_map = QPushButton("Open Map HTML", parent)
        self._btn_open_map.setEnabled(False)
        self._btn_open_map.clicked.connect(
            lambda: self._open_output_attr("primary_map")
        )

        self._btn_open_runtime = QPushButton("Open Runtime Params", parent)
        self._btn_open_runtime.setEnabled(False)
        self._btn_open_runtime.setVisible(False)
        self._btn_open_runtime.clicked.connect(
            lambda: self._open_output_attr("primary_runtime_html")
        )

        self._btn_copy_cli = QPushButton("Copy CLI Command", parent)
        self._btn_copy_cli.setToolTip(
            "Copy the equivalent fgmg-survey CLI command for the current form to clipboard."
        )
        self._btn_copy_cli.clicked.connect(self._copy_cli_command)

        self._btn_clear_log = QPushButton("Clear Log", parent)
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
        return action_row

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
                    if self._open_project_path(
                        Path(url.toLocalFile()),
                        log_prefix="Opened dropped project",
                    ):
                        event.acceptProposedAction()
                    return
        event.ignore()

    def _get_recent_projects(self) -> list[str]:
        return self._recent_store.get_recent()

    def _record_recent_project(self, path: Path) -> None:
        self._recent_store.record(path)
        self._refresh_recent_menu()

    def _refresh_recent_menu(self) -> None:
        self._recent_menu.clear()
        recent = self._recent_store.get_existing_recent()
        if not recent:
            empty = QAction("(No recent projects)", self._recent_menu)
            empty.setEnabled(False)
            self._recent_menu.addAction(empty)
            return
        for p in recent:
            action = QAction(f"{p.name}  ({p.parent})", self._recent_menu)
            action.triggered.connect(
                lambda _checked=False, target=p: self._open_project_path(target)
            )
            self._recent_menu.addAction(action)

    def _open_project_path(
        self, path: Path, *, log_prefix: str = "Opened project"
    ) -> bool:
        try:
            cfg = ProjectConfig.load(path)
            self.set_active_project(cfg)
            self.append_log("info", f"{log_prefix}: {cfg.source_path or path}")
            return True
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Open Project", str(exc))
            return False

    def set_active_project(
        self, project: ProjectConfig, *, remember: bool = True
    ) -> None:
        """Apply a `ProjectConfig` across all loaded forms and update the Project Bar."""
        self._project = project
        if remember and project.source_path is not None:
            self._recent_store.set_last(project.source_path)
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
        path = self._recent_store.get_last()
        if path is None:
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
        self._open_project_path(Path(path_str))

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
            if not self._thread.wait(_WORKER_SHUTDOWN_TIMEOUT_MS):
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
        self._recent_store.set_last(saved)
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
        self._btn_open_folder.setEnabled(
            out is not None and _path_exists(out.output_folder)
        )
        self._btn_open_pdf.setEnabled(out is not None and _path_exists(out.primary_pdf))
        self._btn_open_html.setEnabled(
            out is not None and _path_exists(out.primary_html)
        )
        self._btn_open_map.setEnabled(out is not None and _path_exists(out.primary_map))
        has_runtime = out is not None and _path_exists(out.primary_runtime_html)
        self._btn_open_runtime.setVisible(has_runtime)
        self._btn_open_runtime.setEnabled(has_runtime)

    def _open_local_path(self, path: Path | None) -> None:
        if _path_exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_output_attr(self, attr_name: str) -> None:
        if self._last_output is not None:
            self._open_local_path(getattr(self._last_output, attr_name))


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
