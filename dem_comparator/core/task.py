"""Background task that runs the orchestrator without blocking the UI."""
from __future__ import annotations

from typing import List, Optional, Tuple

from qgis.core import (
    Qgis,
    QgsMessageLog,
    QgsProcessingFeedback,
    QgsTask,
)

from .compare import ComparisonResult
from .orchestrator import Orchestrator, OrchestratorCancelled, OrchestratorError
from ..sources.base import BaseDEMSource

_LOG_TAG = "DEM Comparator"


def _log_message(message: str, level: Qgis.MessageLevel = Qgis.Info) -> None:
    """Write ``message`` to the QGIS message log (thread-safe)."""
    QgsMessageLog.logMessage(str(message), _LOG_TAG, level=level)


class _ProgressForwarder(QgsProcessingFeedback):
    """Pipes orchestrator feedback into a :class:`QgsTask`.

    ``pushInfo`` becomes task messages, ``setProgress`` drives the task's
    ``progressChanged`` signal (the dialog listens to it), and warnings /
    errors are labelled so they stand out in the log panel.
    """

    def __init__(self, task: "DemComparatorTask") -> None:
        super().__init__()
        self._task = task

    def pushInfo(self, msg: str) -> None:  # noqa: N802 - QGIS API
        _log_message(msg, Qgis.Info)

    def pushWarning(self, msg: str) -> None:  # noqa: N802 - QGIS API
        _log_message(f"WARNING: {msg}", Qgis.Warning)

    def reportError(self, msg: str, fatal: bool = False) -> None:  # noqa: N802
        _log_message(f"ERROR: {msg}", Qgis.Critical)

    def setProgress(self, percent: float) -> None:  # noqa: N802 - QGIS API
        self._task.setProgress(percent)


class DemComparatorTask(QgsTask):
    """Long-running task: download → align → compare → report."""

    def __init__(
        self,
        description: str,
        output_dir: str,
        sources: List[BaseDEMSource],
        extent,
        resolution_m: float,
        resampling: str,
        comparison_mode: str,
        reference_id: Optional[str],
    ) -> None:
        super().__init__(description, QgsTask.CanCancel)
        self.output_dir = output_dir
        self.sources = sources
        self.extent = extent
        self.resolution_m = resolution_m
        self.resampling = resampling
        self.comparison_mode = comparison_mode
        self.reference_id = reference_id

        self._feedback = _ProgressForwarder(self)
        # (path, layer_name) pairs; QgsRasterLayer objects are created by
        # the plugin on the main thread when the task finishes.
        self.aligned_rasters: List[Tuple[str, str]] = []
        self.comparison: Optional[ComparisonResult] = None
        self.report_path: Optional[str] = None
        self.exception: Optional[BaseException] = None
        self.cancelled: bool = False

    # ------------------------------------------------------ Qt threading
    def run(self) -> bool:  # noqa: D401 - QGIS task API
        try:
            orch = Orchestrator(self.output_dir, feedback=self._feedback)
            rasters, stats, report = orch.run(
                sources=self.sources,
                extent=self.extent,
                resolution_m=self.resolution_m,
                resampling=self.resampling,
                comparison_mode=self.comparison_mode,
                reference_id=self.reference_id,
            )
        except OrchestratorCancelled as exc:
            self.cancelled = True
            self.exception = exc
            return False
        except OrchestratorError as exc:
            self.exception = exc
            return False
        except Exception as exc:  # pragma: no cover - defensive
            self.exception = exc
            return False

        self.aligned_rasters = rasters
        self.comparison = stats
        self.report_path = report
        return True

    def cancel(self) -> None:
        self._feedback.cancel()
        super().cancel()

    def finished(self, result: bool) -> None:
        # Bridge back to the main thread via the taskManagerCompleted signal.
        # The plugin subscribes to it and updates the UI.
        if self.exception is not None:
            _log_message(f"Error: {self.exception}", Qgis.Critical)
        elif not result:
            _log_message("Task did not complete.", Qgis.Warning)

        if result:
            summary = (
                f"Run complete. {len(self.aligned_rasters)} DEMs aligned, "
                f"{len(self.comparison.pairs) if self.comparison else 0} pairs, "
                f"report: {self.report_path}"
            )
            _log_message(summary, Qgis.Info)
        else:
            _log_message("Run failed", Qgis.Critical)


__all__ = ["DemComparatorTask"]
