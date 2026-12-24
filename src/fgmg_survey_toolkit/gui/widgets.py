"""Reusable native PySide6 input widgets shared across the desktop GUI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDateTimeEdit,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

_COLUMN_LIST_HEIGHT_RANGE: tuple[int, int] = (72, 135)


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
        self.list_widget.setMaximumHeight(_COLUMN_LIST_HEIGHT_RANGE[1])
        self.list_widget.setMinimumHeight(_COLUMN_LIST_HEIGHT_RANGE[0])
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

    def _set_all_check_state(self, state: Qt.CheckState) -> None:
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item is not None:
                item.setCheckState(state)

    def select_all(self) -> None:
        self._set_all_check_state(Qt.CheckState.Checked)

    def clear_selection(self) -> None:
        self._set_all_check_state(Qt.CheckState.Unchecked)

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
