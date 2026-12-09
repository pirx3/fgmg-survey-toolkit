"""Background QThread worker for running processing tools with cooperative cancellation."""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from fgmg_survey_toolkit.core.models import OperationCancelledError
from fgmg_survey_toolkit.gui.tool_specs import ToolSpec


class ToolWorker(QObject):
    """Executes a ToolSpec runner in a background thread and emits progress/logs."""

    log_received = Signal(str, str)
    progress_changed = Signal(int)
    succeeded = Signal(object)
    cancelled = Signal()
    failed = Signal(str)
    finished = Signal()

    def __init__(self, tool: ToolSpec, values: dict[str, Any]) -> None:
        super().__init__()
        self._tool = tool
        self._values = values
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        """Signal the running tool to stop cooperatively."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        try:
            output = self._tool.runner(
                self._values,
                self._emit_log,
                self._emit_progress,
                self._cancel_event,
            )
            self.succeeded.emit(output)
        except OperationCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()

    def _emit_log(self, level: str, message: str) -> None:
        self.log_received.emit(level, message)

    def _emit_progress(self, percent: int) -> None:
        self.progress_changed.emit(max(0, min(100, int(percent))))
