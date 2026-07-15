from __future__ import annotations

import sys
import threading
import traceback
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPointF,
    QRectF,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QCloseEvent, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .command_builder import (
    CommandBuildError,
    SOFTWARE_ENCODERS,
    SVT_AV1_ENCODERS,
    build_ffmpeg_command,
    command_for_display,
    plan_output,
    validate_compression_settings,
)
from .media_tools import (
    MediaToolError,
    build_audio_extraction_command,
    build_audio_merge_command,
    execute_audio_extraction,
    execute_audio_merge,
    plan_audio_extraction,
    plan_audio_merge,
)
from .models import (
    AppSettings,
    AudioExtractionSettings,
    AudioMergeSettings,
    CompressionSettings,
    DEFAULT_PRESETS,
    DEFAULT_QUALITIES,
    JobResult,
    JobStatus,
    MediaInfo,
    SuitabilityLevel,
    SuitabilityResult,
    SuitabilityRules,
    Toolchain,
)
from .probe import ProbeCancelled, ProbeError, probe_file, probe_media, scan_video_files
from .presets import (
    CUSTOM_PROFILE_ID,
    CombinationPreset,
    PresetCatalogError,
    load_preset_catalog,
    parse_manual_arguments,
)
from .settings import load_settings, save_settings
from .suitability import assess_suitability
from .tools import find_toolchain
from .worker import execute_and_replace


ENCODER_LABELS = {
    "libx265": "H.265 / x265（CPU，推荐）",
    "libsvtav1": "AV1 10-bit / SVT-AV1（CPU，最省空间）",
    "libx264": "H.264 / x264（CPU，兼容）",
    "hevc_nvenc": "H.265 / NVENC（GPU）",
    "h264_nvenc": "H.264 / NVENC（GPU）",
}
VIDEO_FILE_FILTER = "视频文件 (*.mp4 *.mkv *.mov *.m4v *.avi *.wmv *.flv *.webm *.ts *.mts *.m2ts);;所有文件 (*)"
AUDIO_FILE_FILTER = "音频文件 (*.mp3 *.m4a *.aac *.flac *.wav *.ogg *.opus *.wma *.mka);;所有文件 (*)"


def format_bytes(value: int) -> str:
    number = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"
        number /= 1024
    return f"{value} B"


def format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_bitrate(value: int | None, estimated: bool = False) -> str:
    if not value:
        return "未知"
    prefix = "约 " if estimated else ""
    return f"{prefix}{value / 1_000_000:.2f} Mbps"


@dataclass
class MediaRow:
    path: Path
    media: MediaInfo | None = None
    suitability: SuitabilityResult | None = None
    checked: bool = False
    status: str = "已扫描"
    progress: int = 0
    error: str = ""


class HighContrastCheckDelegate(QStyledItemDelegate):
    """绘制不受系统深浅主题影响的高对比度复选框。"""

    CHECKED_FILL = QColor("#0b63ce")
    CHECKED_BORDER = QColor("#084a9e")
    UNCHECKED_FILL = QColor("#ffffff")
    UNCHECKED_BORDER = QColor("#3f3f3f")

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        check_state = index.data(Qt.ItemDataRole.CheckStateRole)
        if check_state is None:
            super().paint(painter, option, index)
            return

        cell_option = QStyleOptionViewItem(option)
        self.initStyleOption(cell_option, index)
        cell_option.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        cell_option.text = ""
        style = cell_option.widget.style() if cell_option.widget else QApplication.style()
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            cell_option,
            painter,
            cell_option.widget,
        )

        side = max(12.0, min(18.0, option.rect.width() - 6.0, option.rect.height() - 6.0))
        indicator = QRectF(
            option.rect.center().x() - side / 2,
            option.rect.center().y() - side / 2,
            side,
            side,
        )
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        checked = check_state in {
            Qt.CheckState.Checked,
            Qt.CheckState.Checked.value,
            2,
        }
        if not enabled:
            fill = QColor("#d5d5d5")
            border = QColor("#888888")
        elif checked:
            fill = self.CHECKED_FILL
            border = self.CHECKED_BORDER
        else:
            fill = self.UNCHECKED_FILL
            border = self.UNCHECKED_BORDER

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(border, 1.5))
        painter.setBrush(fill)
        painter.drawRoundedRect(indicator, 3.0, 3.0)
        if checked:
            painter.setPen(QPen(QColor("#ffffff"), 2.4))
            painter.drawLine(
                QPointF(indicator.left() + side * 0.23, indicator.top() + side * 0.52),
                QPointF(indicator.left() + side * 0.43, indicator.top() + side * 0.72),
            )
            painter.drawLine(
                QPointF(indicator.left() + side * 0.43, indicator.top() + side * 0.72),
                QPointF(indicator.left() + side * 0.79, indicator.top() + side * 0.29),
            )
        painter.restore()


class MediaTableModel(QAbstractTableModel):
    HEADERS = (
        "选择",
        "文件名",
        "大小",
        "时长",
        "分辨率",
        "帧率",
        "编码",
        "源视频码率",
        "目标码率",
        "比值",
        "建议",
        "状态",
        "进度",
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[MediaRow] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = 0):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return self.HEADERS[section]
            return section + 1
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        row = self.rows[index.row()]
        if index.column() == 0 and row.media is not None and not row.error:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index: QModelIndex, role: int = 0):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.CheckStateRole and column == 0 and row.media:
            return Qt.CheckState.Checked if row.checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ToolTipRole:
            if row.error:
                return row.error
            if row.suitability:
                return row.suitability.reason
            return str(row.path)
        if role == Qt.ItemDataRole.BackgroundRole:
            if row.error:
                return QColor("#ffe6e6")
            if row.suitability:
                return {
                    SuitabilityLevel.RECOMMENDED: QColor("#e7f7e7"),
                    SuitabilityLevel.POSSIBLE: QColor("#fff6d8"),
                    SuitabilityLevel.NOT_RECOMMENDED: QColor("#f3f3f3"),
                    SuitabilityLevel.UNKNOWN: QColor("#f3f3f3"),
                }[row.suitability.level]
        if role == Qt.ItemDataRole.ForegroundRole and (row.error or row.suitability):
            # Fusion 会继承系统深色主题的白色前景；建议行使用浅色背景时需明确深色文字。
            return QColor("#202020")
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if column == 0:
            return ""
        if column == 1:
            return row.path.name
        if row.media is None:
            return row.error if column == 11 else "—"
        media = row.media
        video = media.primary_video
        suitability = row.suitability
        values = {
            2: format_bytes(media.size_bytes),
            3: format_duration(media.duration_s),
            4: f"{video.width}×{video.height}",
            5: f"{video.frame_rate:.2f}",
            6: video.codec_name,
            7: format_bitrate(media.video_bit_rate_bps, media.bit_rate_estimated),
            8: format_bitrate(
                suitability.target_bit_rate_bps if suitability else None
            ),
            9: f"{suitability.ratio:.2f}×" if suitability and suitability.ratio else "—",
            10: suitability.level.value if suitability else "未知",
            11: row.status,
            12: (
                f"{row.progress}%"
                if row.status.startswith((JobStatus.RUNNING.value, JobStatus.SUCCESS.value))
                else "—"
            ),
        }
        return values.get(column, "")

    def setData(self, index: QModelIndex, value, role: int = 0) -> bool:
        if (
            index.isValid()
            and index.column() == 0
            and role == Qt.ItemDataRole.CheckStateRole
            and self.rows[index.row()].media is not None
        ):
            self.rows[index.row()].checked = value in {
                Qt.CheckState.Checked,
                Qt.CheckState.Checked.value,
                2,
            }
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            return True
        return False

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        def key(row: MediaRow):
            media = row.media
            suitability = row.suitability
            keys = {
                0: row.checked,
                1: row.path.name.casefold(),
                2: media.size_bytes if media else -1,
                3: media.duration_s if media else -1,
                4: media.primary_video.width * media.primary_video.height if media else -1,
                5: media.primary_video.frame_rate if media else -1,
                6: media.primary_video.codec_name if media else "",
                7: media.video_bit_rate_bps or -1 if media else -1,
                8: suitability.target_bit_rate_bps or -1 if suitability else -1,
                9: suitability.ratio or -1 if suitability else -1,
                10: suitability.level.value if suitability else "",
                11: row.status,
                12: row.progress,
            }
            return keys.get(column, row.path.name.casefold())

        self.layoutAboutToBeChanged.emit()
        self.rows.sort(key=key, reverse=order == Qt.SortOrder.DescendingOrder)
        self.layoutChanged.emit()

    def clear(self) -> None:
        self.beginResetModel()
        self.rows.clear()
        self.endResetModel()

    def add_media(self, media: MediaInfo, result: SuitabilityResult) -> None:
        position = len(self.rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self.rows.append(
            MediaRow(
                path=media.path,
                media=media,
                suitability=result,
                checked=result.default_selected,
            )
        )
        self.endInsertRows()

    def add_error(self, path: Path, error: str) -> None:
        position = len(self.rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self.rows.append(
            MediaRow(path=path, status="探测失败", error=error, checked=False)
        )
        self.endInsertRows()

    def set_checked(self, mode: str) -> None:
        if not self.rows:
            return
        for row in self.rows:
            if row.media is None:
                continue
            if mode == "all":
                row.checked = True
            elif mode == "none":
                row.checked = False
            elif mode == "recommended":
                row.checked = bool(
                    row.suitability
                    and row.suitability.level is SuitabilityLevel.RECOMMENDED
                )
            elif mode == "invert":
                row.checked = not row.checked
        self.dataChanged.emit(
            self.index(0, 0),
            self.index(len(self.rows) - 1, 0),
            [Qt.ItemDataRole.CheckStateRole],
        )

    def selected_media(self) -> list[MediaInfo]:
        return [row.media for row in self.rows if row.checked and row.media is not None]

    def rescore(self, rules: SuitabilityRules) -> None:
        if not self.rows:
            return
        for row in self.rows:
            if row.media is not None:
                was_recommended = bool(
                    row.suitability
                    and row.suitability.level is SuitabilityLevel.RECOMMENDED
                )
                row.suitability = assess_suitability(row.media, rules)
                if was_recommended and not row.suitability.default_selected:
                    row.checked = False
        self.dataChanged.emit(
            self.index(0, 0), self.index(len(self.rows) - 1, len(self.HEADERS) - 1)
        )

    def _row_for_path(self, path: Path) -> MediaRow | None:
        return next((row for row in self.rows if row.path == path), None)

    def set_job_started(self, path: Path) -> None:
        row = self._row_for_path(path)
        if row:
            row.status = JobStatus.RUNNING.value
            row.progress = 0
            self._emit_row(row)

    def set_progress(self, path: Path, progress: int) -> None:
        row = self._row_for_path(path)
        if row:
            row.progress = progress
            self._emit_row(row)

    def set_job_result(self, result: JobResult) -> None:
        row = self._row_for_path(result.source_path)
        if row:
            row.status = f"{result.status.value}：{result.message}"
            if result.status is JobStatus.SUCCESS:
                row.progress = 100
            row.checked = False
            self._emit_row(row)

    def _emit_row(self, row: MediaRow) -> None:
        position = self.rows.index(row)
        self.dataChanged.emit(
            self.index(position, 0), self.index(position, len(self.HEADERS) - 1)
        )


class DependencyWorker(QThread):
    toolchain_ready = Signal(object)

    def __init__(self, ffmpeg_dir: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ffmpeg_dir = ffmpeg_dir

    def run(self) -> None:
        self.toolchain_ready.emit(find_toolchain(self.ffmpeg_dir))


class ScanWorker(QThread):
    media_ready = Signal(object)
    media_failed = Signal(str, str)
    scan_progress = Signal(int, int)
    scan_completed = Signal(bool)

    def __init__(self, directory: Path, ffprobe_path: Path, parent=None) -> None:
        super().__init__(parent)
        self.directory = directory
        self.ffprobe_path = ffprobe_path
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        cancelled = False
        try:
            files = scan_video_files(self.directory)
        except (OSError, NotADirectoryError) as exc:
            self.media_failed.emit(str(self.directory), str(exc))
            self.scan_completed.emit(False)
            return
        total = len(files)
        self.scan_progress.emit(0, total)
        for index, path in enumerate(files, start=1):
            if self.cancel_event.is_set():
                cancelled = True
                break
            try:
                media = probe_media(path, self.ffprobe_path, self.cancel_event)
                self.media_ready.emit(media)
            except ProbeCancelled:
                cancelled = True
                break
            except (ProbeError, OSError) as exc:
                self.media_failed.emit(str(path), str(exc))
            self.scan_progress.emit(index, total)
        self.scan_completed.emit(cancelled)


class CompressionQueueWorker(QThread):
    job_started = Signal(str)
    job_progress = Signal(str, int)
    job_log = Signal(str, str)
    job_completed = Signal(object)
    queue_progress = Signal(int, int)
    queue_completed = Signal(object)

    def __init__(
        self,
        media_items: list[MediaInfo],
        settings: CompressionSettings,
        toolchain: Toolchain,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.media_items = media_items
        self.settings = settings
        self.toolchain = toolchain
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        results: list[JobResult] = []
        total = len(self.media_items)
        for position, media in enumerate(self.media_items, start=1):
            if self.cancel_event.is_set():
                result = JobResult(
                    source_path=media.path,
                    status=JobStatus.CANCELLED,
                    message="队列已取消，任务未启动",
                )
            else:
                self.job_started.emit(str(media.path))
                result = execute_and_replace(
                    media,
                    self.settings,
                    ffmpeg_path=self.toolchain.ffmpeg_path or "ffmpeg",
                    ffprobe_path=self.toolchain.ffprobe_path or "ffprobe",
                    cancel_event=self.cancel_event,
                    progress_callback=lambda value, path=media.path: self.job_progress.emit(
                        str(path), value
                    ),
                    log_callback=lambda line, path=media.path: self.job_log.emit(
                        str(path), line
                    ),
                )
            results.append(result)
            self.job_completed.emit(result)
            self.queue_progress.emit(position, total)
        self.queue_completed.emit(results)


class AudioExtractionQueueWorker(QThread):
    job_started = Signal(str)
    job_progress = Signal(str, int)
    job_log = Signal(str, str)
    job_completed = Signal(object)
    queue_progress = Signal(int, int)
    queue_completed = Signal(object)

    def __init__(
        self,
        source_paths: list[Path],
        settings: AudioExtractionSettings,
        toolchain: Toolchain,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.source_paths = source_paths
        self.settings = settings
        self.toolchain = toolchain
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        results: list[JobResult] = []
        total = len(self.source_paths)
        for position, path in enumerate(self.source_paths, start=1):
            if self.cancel_event.is_set():
                result = JobResult(path, JobStatus.CANCELLED, "队列已取消，任务未启动")
            else:
                self.job_started.emit(str(path))
                result = execute_audio_extraction(
                    path,
                    self.settings,
                    ffmpeg_path=self.toolchain.ffmpeg_path or "ffmpeg",
                    ffprobe_path=self.toolchain.ffprobe_path or "ffprobe",
                    cancel_event=self.cancel_event,
                    progress_callback=lambda value, item=path: self.job_progress.emit(
                        str(item), value
                    ),
                    log_callback=lambda line, item=path: self.job_log.emit(
                        str(item), line
                    ),
                )
            results.append(result)
            self.job_completed.emit(result)
            self.queue_progress.emit(position, total)
        self.queue_completed.emit(results)


class AudioMergeWorker(QThread):
    job_progress = Signal(int)
    job_log = Signal(str)
    job_completed = Signal(object)

    def __init__(
        self,
        video_path: Path,
        audio_paths: list[Path],
        settings: AudioMergeSettings,
        toolchain: Toolchain,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.video_path = video_path
        self.audio_paths = audio_paths
        self.settings = settings
        self.toolchain = toolchain
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        result = execute_audio_merge(
            self.video_path,
            self.audio_paths,
            self.settings,
            ffmpeg_path=self.toolchain.ffmpeg_path or "ffmpeg",
            ffprobe_path=self.toolchain.ffprobe_path or "ffprobe",
            cancel_event=self.cancel_event,
            progress_callback=self.job_progress.emit,
            log_callback=self.job_log.emit,
        )
        self.job_completed.emit(result)


class RulesDialog(QDialog):
    def __init__(self, rules: SuitabilityRules, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("推荐规则")
        self._target_inputs: dict[str, QSpinBox] = {}
        layout = QFormLayout(self)
        for key, label in (
            ("480p", "480p 目标码率"),
            ("720p", "720p 目标码率"),
            ("1080p", "1080p 目标码率"),
            ("1440p", "1440p 目标码率"),
            ("2160p", "2160p 目标码率"),
        ):
            spin = QSpinBox()
            spin.setRange(100, 200_000)
            spin.setSuffix(" kbps")
            spin.setValue(rules.target_bitrates_kbps[key])
            self._target_inputs[key] = spin
            layout.addRow(label, spin)
        self.possible_input = QDoubleSpinBox()
        self.possible_input.setRange(1.0, 5.0)
        self.possible_input.setDecimals(2)
        self.possible_input.setValue(rules.possible_ratio)
        self.recommend_input = QDoubleSpinBox()
        self.recommend_input.setRange(1.0, 8.0)
        self.recommend_input.setDecimals(2)
        self.recommend_input.setValue(rules.recommend_ratio)
        self.efficient_input = QDoubleSpinBox()
        self.efficient_input.setRange(1.0, 10.0)
        self.efficient_input.setDecimals(2)
        self.efficient_input.setValue(rules.efficient_codec_ratio)
        layout.addRow("可尝试倍率", self.possible_input)
        layout.addRow("普通编码推荐倍率", self.recommend_input)
        layout.addRow("HEVC/AV1 推荐倍率", self.efficient_input)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _validate_and_accept(self) -> None:
        if not (
            self.possible_input.value()
            <= self.recommend_input.value()
            <= self.efficient_input.value()
        ):
            QMessageBox.warning(self, "规则无效", "倍率必须满足：可尝试 ≤ 普通推荐 ≤ HEVC/AV1 推荐。")
            return
        self.accept()

    def rules(self) -> SuitabilityRules:
        return SuitabilityRules(
            target_bitrates_kbps={
                key: spin.value() for key, spin in self._target_inputs.items()
            },
            possible_ratio=self.possible_input.value(),
            recommend_ratio=self.recommend_input.value(),
            efficient_codec_ratio=self.efficient_input.value(),
        )


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = load_settings()
        self.preset_catalog = load_preset_catalog()
        self._synchronizing_controls = True
        self._controls_loaded = False
        self.toolchain = Toolchain(None, None, error="正在检查 FFmpeg…")
        self.dependency_worker: DependencyWorker | None = None
        self.scan_worker: ScanWorker | None = None
        self.compression_worker: CompressionQueueWorker | None = None
        self.extraction_worker: AudioExtractionQueueWorker | None = None
        self.merge_worker: AudioMergeWorker | None = None
        self.scan_busy = False
        self.compression_busy = False
        self.extraction_busy = False
        self.merge_busy = False
        self.current_encoder = ""
        self.model = MediaTableModel(self)
        self._build_ui()
        self._load_controls()
        self._synchronizing_controls = False
        self._controls_loaded = True
        self._update_preset_description()
        self._update_manual_arguments_status()
        self._update_summary()
        if self.preset_catalog.warning:
            self.append_log(self.preset_catalog.warning)
        self._sync_buttons()
        QTimer.singleShot(0, self.check_dependencies)

    def _build_ui(self) -> None:
        self.setWindowTitle("大丸工具箱")
        self.resize(1480, 860)
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        dependency_row = QHBoxLayout()
        self.dependency_label = QLabel("正在检查 FFmpeg…")
        self.dependency_label.setWordWrap(True)
        self.ffmpeg_button = QPushButton("设置 FFmpeg…")
        self.ffmpeg_button.clicked.connect(self.choose_ffmpeg_directory)
        self.recheck_button = QPushButton("重新检查")
        self.recheck_button.clicked.connect(self.check_dependencies)
        dependency_row.addWidget(QLabel("依赖："))
        dependency_row.addWidget(self.dependency_label, 1)
        dependency_row.addWidget(self.ffmpeg_button)
        dependency_row.addWidget(self.recheck_button)
        root.addLayout(dependency_row)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        compression_page = QWidget()
        self.tabs.addTab(compression_page, "视频压缩")
        root = QVBoxLayout(compression_page)

        directory_row = QHBoxLayout()
        self.directory_edit = QLineEdit()
        self.directory_edit.setPlaceholderText("请选择只扫描当前层的视频目录")
        self.directory_edit.textChanged.connect(self._sync_buttons)
        self.browse_button = QPushButton("浏览…")
        self.browse_button.clicked.connect(self.choose_directory)
        self.scan_button = QPushButton("扫描")
        self.scan_button.clicked.connect(self.start_scan)
        self.cancel_scan_button = QPushButton("取消扫描")
        self.cancel_scan_button.clicked.connect(self.cancel_scan)
        directory_row.addWidget(QLabel("目录："))
        directory_row.addWidget(self.directory_edit, 1)
        directory_row.addWidget(self.browse_button)
        directory_row.addWidget(self.scan_button)
        directory_row.addWidget(self.cancel_scan_button)
        root.addLayout(directory_row)

        batch_row = QHBoxLayout()
        for text, mode in (
            ("全选", "all"),
            ("全不选", "none"),
            ("只选推荐", "recommended"),
            ("反选", "invert"),
        ):
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, value=mode: self.model.set_checked(value))
            batch_row.addWidget(button)
        self.rules_button = QPushButton("推荐规则…")
        self.rules_button.clicked.connect(self.edit_rules)
        batch_row.addWidget(self.rules_button)
        batch_row.addStretch(1)
        self.scan_progress_label = QLabel("尚未扫描")
        batch_row.addWidget(self.scan_progress_label)
        root.addLayout(batch_row)

        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(0, HighContrastCheckDelegate(self.table))
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(11, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(320)
        root.addWidget(self.table, 1)

        self.profile_group = QGroupBox("组合预设")
        profile_layout = QGridLayout(self.profile_group)
        self.profile_combo = QComboBox()
        for profile in self.preset_catalog.combinations:
            self.profile_combo.addItem(profile.name, profile.identifier)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        self.profile_description_label = QLabel()
        self.profile_description_label.setWordWrap(True)
        self.profile_description_label.setStyleSheet("color: #555;")
        profile_layout.addWidget(QLabel("方案"), 0, 0)
        profile_layout.addWidget(self.profile_combo, 0, 1)
        profile_layout.addWidget(self.profile_description_label, 0, 2, 1, 4)
        profile_layout.setColumnStretch(2, 1)
        root.addWidget(self.profile_group)

        self.parameters_group = QGroupBox("压缩参数")
        parameter_layout = QGridLayout(self.parameters_group)
        self.encoder_combo = QComboBox()
        self.encoder_combo.currentIndexChanged.connect(self.encoder_changed)
        self.quality_label = QLabel("CRF")
        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(18, 35)
        self.quality_spin.valueChanged.connect(self.parameters_changed)
        self.preset_combo = QComboBox()
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.audio_combo = QComboBox()
        for label, value in (("自动", "auto"), ("复制", "copy"), ("AAC", "aac")):
            self.audio_combo.addItem(label, value)
        self.audio_combo.currentIndexChanged.connect(self.parameters_changed)
        self.audio_bitrate_spin = QSpinBox()
        self.audio_bitrate_spin.setRange(64, 512)
        self.audio_bitrate_spin.setSuffix(" kbps")
        self.audio_bitrate_spin.valueChanged.connect(self.parameters_changed)
        self.container_combo = QComboBox()
        for label, value in (
            ("自动", "auto"),
            ("保持原容器", "keep"),
            ("MP4", "mp4"),
            ("MKV", "mkv"),
        ):
            self.container_combo.addItem(label, value)
        self.container_combo.currentIndexChanged.connect(self.parameters_changed)
        self.max_dimension_spin = QSpinBox()
        self.max_dimension_spin.setRange(0, 8192)
        self.max_dimension_spin.setSingleStep(2)
        self.max_dimension_spin.setSpecialValueText("保持原分辨率")
        self.max_dimension_spin.setSuffix(" px")
        self.max_dimension_spin.valueChanged.connect(self.parameters_changed)
        self.saving_spin = QDoubleSpinBox()
        self.saving_spin.setRange(0, 95)
        self.saving_spin.setDecimals(1)
        self.saving_spin.setSuffix(" %")
        self.saving_spin.valueChanged.connect(self.parameters_changed)
        self.extreme_size_check = QCheckBox("极致体积（帧率上限 30 / 短边上限 720）")
        self.extreme_size_check.setToolTip(
            "仅降低超过 30 fps 或短边超过 720 的视频，不补帧，也不放大画面。"
        )
        self.extreme_size_check.toggled.connect(self.parameters_changed)

        controls = (
            (0, 0, "编码器", self.encoder_combo),
            (0, 2, self.quality_label, self.quality_spin),
            (0, 4, "预设", self.preset_combo),
            (1, 0, "音频", self.audio_combo),
            (1, 2, "AAC 码率", self.audio_bitrate_spin),
            (1, 4, "输出容器", self.container_combo),
            (2, 0, "最大长边", self.max_dimension_spin),
            (2, 2, "最小节省", self.saving_spin),
        )
        for row, column, label, control in controls:
            if isinstance(label, QLabel):
                label_widget = label
            else:
                label_widget = QLabel(label)
            parameter_layout.addWidget(label_widget, row, column)
            parameter_layout.addWidget(control, row, column + 1)
        parameter_layout.addWidget(self.extreme_size_check, 2, 4, 1, 2)
        self.preset_description_label = QLabel()
        self.preset_description_label.setWordWrap(True)
        self.preset_description_label.setStyleSheet("color: #555;")
        parameter_layout.addWidget(QLabel("速度说明"), 3, 0)
        parameter_layout.addWidget(self.preset_description_label, 3, 1, 1, 5)
        parameter_layout.setColumnStretch(1, 1)
        parameter_layout.setColumnStretch(3, 1)
        parameter_layout.setColumnStretch(5, 1)
        root.addWidget(self.parameters_group)

        self.advanced_group = QGroupBox("高级自定义与附加 FFmpeg 参数")
        self.advanced_group.setCheckable(True)
        self.advanced_group.setChecked(False)
        advanced_layout = QGridLayout(self.advanced_group)
        advanced_hint = QLabel(
            "这里输入的是附加参数，不是完整命令。参数会按安全白名单解析为参数数组，"
            "不能增加输入、映射、覆盖选项或输出路径。"
        )
        advanced_hint.setWordWrap(True)
        self.manual_args_edit = QLineEdit()
        self.manual_args_edit.setPlaceholderText('例如：-g 240 -tune film -metadata "comment=归档版"')
        self.manual_args_edit.setMaxLength(2000)
        self.manual_args_edit.textChanged.connect(self._manual_arguments_changed)
        self.manual_args_button = QPushButton("可用参数…")
        self.manual_args_button.clicked.connect(self._show_manual_arguments)
        self.manual_args_status_label = QLabel("未添加附加参数")
        self.manual_args_status_label.setWordWrap(True)
        advanced_layout.addWidget(advanced_hint, 0, 0, 1, 3)
        advanced_layout.addWidget(QLabel("附加参数"), 1, 0)
        advanced_layout.addWidget(self.manual_args_edit, 1, 1)
        advanced_layout.addWidget(self.manual_args_button, 1, 2)
        advanced_layout.addWidget(self.manual_args_status_label, 2, 1, 1, 2)
        advanced_layout.setColumnStretch(1, 1)
        self.advanced_group.toggled.connect(self._advanced_toggled)
        root.addWidget(self.advanced_group)

        action_row = QHBoxLayout()
        self.summary_label = QLabel("等待选择参数")
        self.summary_label.setWordWrap(True)
        self.preview_button = QPushButton("查看命令")
        self.preview_button.clicked.connect(self.show_command_preview)
        self.start_button = QPushButton("开始压缩")
        self.start_button.clicked.connect(self.start_compression)
        self.cancel_button = QPushButton("取消队列")
        self.cancel_button.clicked.connect(self.cancel_compression)
        action_row.addWidget(self.summary_label, 1)
        action_row.addWidget(self.preview_button)
        action_row.addWidget(self.start_button)
        action_row.addWidget(self.cancel_button)
        root.addLayout(action_row)

        self.queue_progress = QProgressBar()
        self.queue_progress.setRange(0, 1)
        self.queue_progress.setValue(0)
        self.queue_progress.setFormat("队列：%v / %m")
        root.addWidget(self.queue_progress)

        self.log_group = QGroupBox("运行日志")
        self.log_group.setCheckable(True)
        self.log_group.setChecked(False)
        log_layout = QVBoxLayout(self.log_group)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumBlockCount(3000)
        log_layout.addWidget(self.log_edit)
        self.log_group.toggled.connect(self.log_edit.setVisible)
        self.log_edit.setVisible(False)
        root.addWidget(self.log_group)

        self.model.dataChanged.connect(self._sync_buttons)
        self.model.rowsInserted.connect(self._sync_buttons)
        self.model.modelReset.connect(self._sync_buttons)

        self._build_extraction_page()
        self._build_merge_page()

    def _build_extraction_page(self) -> None:
        page = QWidget()
        self.tabs.addTab(page, "音频提取")
        root = QVBoxLayout(page)
        hint = QLabel(
            "从一个或多个视频中提取指定音轨。输出不会覆盖已有文件，源视频不会移动或删除。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        files_group = QGroupBox("待处理视频")
        files_layout = QVBoxLayout(files_group)
        self.extract_file_list = QListWidget()
        self.extract_file_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        files_layout.addWidget(self.extract_file_list, 1)
        files_buttons = QHBoxLayout()
        self.extract_add_button = QPushButton("添加视频…")
        self.extract_add_button.clicked.connect(self.add_extraction_files)
        self.extract_remove_button = QPushButton("移除选中")
        self.extract_remove_button.clicked.connect(self.remove_extraction_files)
        self.extract_clear_button = QPushButton("清空列表")
        self.extract_clear_button.clicked.connect(self.clear_extraction_files)
        files_buttons.addWidget(self.extract_add_button)
        files_buttons.addWidget(self.extract_remove_button)
        files_buttons.addWidget(self.extract_clear_button)
        files_buttons.addStretch(1)
        files_layout.addLayout(files_buttons)
        root.addWidget(files_group, 1)

        self.extract_options_group = QGroupBox("提取参数")
        grid = QGridLayout(self.extract_options_group)
        self.extract_track_spin = QSpinBox()
        self.extract_track_spin.setRange(1, 99)
        self.extract_track_spin.setToolTip("按视频中的音频流顺序计数，从 1 开始")
        self.extract_format_combo = QComboBox()
        for label, value in (
            ("MP3", "mp3"),
            ("AAC / M4A", "aac"),
            ("FLAC", "flac"),
            ("WAV（PCM 16-bit）", "wav"),
            ("原始音频（复制到 MKA）", "original"),
        ):
            self.extract_format_combo.addItem(label, value)
        self.extract_bitrate_spin = QSpinBox()
        self.extract_bitrate_spin.setRange(64, 512)
        self.extract_bitrate_spin.setSuffix(" kbps")
        self.extract_output_edit = QLineEdit()
        self.extract_output_edit.setPlaceholderText("留空则输出到每个源视频所在目录")
        self.extract_output_button = QPushButton("浏览…")
        self.extract_output_button.clicked.connect(self.choose_extraction_output)
        grid.addWidget(QLabel("音轨编号"), 0, 0)
        grid.addWidget(self.extract_track_spin, 0, 1)
        grid.addWidget(QLabel("输出格式"), 0, 2)
        grid.addWidget(self.extract_format_combo, 0, 3)
        grid.addWidget(QLabel("有损码率"), 0, 4)
        grid.addWidget(self.extract_bitrate_spin, 0, 5)
        grid.addWidget(QLabel("输出目录"), 1, 0)
        grid.addWidget(self.extract_output_edit, 1, 1, 1, 4)
        grid.addWidget(self.extract_output_button, 1, 5)
        grid.setColumnStretch(3, 1)
        root.addWidget(self.extract_options_group)

        actions = QHBoxLayout()
        self.extract_status_label = QLabel("尚未开始")
        self.extract_preview_button = QPushButton("查看命令")
        self.extract_preview_button.clicked.connect(self.show_extraction_preview)
        self.extract_open_button = QPushButton("打开输出目录")
        self.extract_open_button.clicked.connect(self.open_extraction_output)
        self.extract_start_button = QPushButton("开始提取")
        self.extract_start_button.clicked.connect(self.start_extraction)
        self.extract_cancel_button = QPushButton("取消队列")
        self.extract_cancel_button.clicked.connect(self.cancel_extraction)
        actions.addWidget(self.extract_status_label, 1)
        actions.addWidget(self.extract_preview_button)
        actions.addWidget(self.extract_open_button)
        actions.addWidget(self.extract_start_button)
        actions.addWidget(self.extract_cancel_button)
        root.addLayout(actions)
        self.extract_progress = QProgressBar()
        self.extract_progress.setRange(0, 100)
        self.extract_progress.setValue(0)
        root.addWidget(self.extract_progress)

        log_group = QGroupBox("提取日志")
        log_layout = QVBoxLayout(log_group)
        self.extract_log_edit = QPlainTextEdit()
        self.extract_log_edit.setReadOnly(True)
        self.extract_log_edit.setMaximumBlockCount(2000)
        self.extract_clear_log_button = QPushButton("清空日志")
        self.extract_clear_log_button.clicked.connect(self.extract_log_edit.clear)
        log_layout.addWidget(self.extract_log_edit, 1)
        log_layout.addWidget(self.extract_clear_log_button, 0, Qt.AlignmentFlag.AlignRight)
        root.addWidget(log_group, 1)

        self.extract_file_list.itemSelectionChanged.connect(self._sync_buttons)
        self.extract_format_combo.currentIndexChanged.connect(self._extraction_format_changed)
        self.extract_output_edit.textChanged.connect(self._sync_buttons)

    def _build_merge_page(self) -> None:
        page = QWidget()
        self.tabs.addTab(page, "音轨合并")
        root = QVBoxLayout(page)
        hint = QLabel(
            "把外部音频追加到一个视频中。视频流默认直接复制；自动容器会在不兼容时改用 MKV。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        source_group = QGroupBox("源视频与外部音频")
        source_layout = QVBoxLayout(source_group)
        video_row = QHBoxLayout()
        self.merge_video_edit = QLineEdit()
        self.merge_video_edit.setPlaceholderText("选择一个源视频")
        self.merge_video_button = QPushButton("选择视频…")
        self.merge_video_button.clicked.connect(self.choose_merge_video)
        video_row.addWidget(QLabel("源视频"))
        video_row.addWidget(self.merge_video_edit, 1)
        video_row.addWidget(self.merge_video_button)
        source_layout.addLayout(video_row)
        self.merge_audio_list = QListWidget()
        self.merge_audio_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        source_layout.addWidget(self.merge_audio_list, 1)
        audio_buttons = QHBoxLayout()
        self.merge_add_button = QPushButton("添加音频…")
        self.merge_add_button.clicked.connect(self.add_merge_audio_files)
        self.merge_remove_button = QPushButton("移除选中")
        self.merge_remove_button.clicked.connect(self.remove_merge_audio_files)
        self.merge_clear_button = QPushButton("清空音频")
        self.merge_clear_button.clicked.connect(self.clear_merge_audio_files)
        audio_buttons.addWidget(self.merge_add_button)
        audio_buttons.addWidget(self.merge_remove_button)
        audio_buttons.addWidget(self.merge_clear_button)
        audio_buttons.addStretch(1)
        source_layout.addLayout(audio_buttons)
        root.addWidget(source_group, 1)

        self.merge_options_group = QGroupBox("合并参数")
        grid = QGridLayout(self.merge_options_group)
        self.merge_preserve_check = QCheckBox("保留源视频的原有音轨")
        self.merge_preserve_check.setChecked(True)
        self.merge_container_combo = QComboBox()
        for label, value in (("自动", "auto"), ("MP4", "mp4"), ("MKV", "mkv")):
            self.merge_container_combo.addItem(label, value)
        self.merge_bitrate_spin = QSpinBox()
        self.merge_bitrate_spin.setRange(64, 512)
        self.merge_bitrate_spin.setSuffix(" kbps")
        self.merge_language_edit = QLineEdit()
        self.merge_language_edit.setPlaceholderText("und")
        self.merge_title_edit = QLineEdit()
        self.merge_title_edit.setPlaceholderText("可选，例如：外部-")
        self.merge_output_edit = QLineEdit()
        self.merge_output_edit.setPlaceholderText("留空则输出到源视频所在目录")
        self.merge_output_button = QPushButton("浏览…")
        self.merge_output_button.clicked.connect(self.choose_merge_output)
        grid.addWidget(self.merge_preserve_check, 0, 0, 1, 2)
        grid.addWidget(QLabel("输出容器"), 0, 2)
        grid.addWidget(self.merge_container_combo, 0, 3)
        grid.addWidget(QLabel("AAC 码率"), 0, 4)
        grid.addWidget(self.merge_bitrate_spin, 0, 5)
        grid.addWidget(QLabel("新增音轨语言"), 1, 0)
        grid.addWidget(self.merge_language_edit, 1, 1)
        grid.addWidget(QLabel("标题前缀"), 1, 2)
        grid.addWidget(self.merge_title_edit, 1, 3, 1, 3)
        grid.addWidget(QLabel("输出目录"), 2, 0)
        grid.addWidget(self.merge_output_edit, 2, 1, 1, 4)
        grid.addWidget(self.merge_output_button, 2, 5)
        grid.setColumnStretch(3, 1)
        root.addWidget(self.merge_options_group)

        actions = QHBoxLayout()
        self.merge_status_label = QLabel("尚未开始")
        self.merge_preview_button = QPushButton("查看命令")
        self.merge_preview_button.clicked.connect(self.show_merge_preview)
        self.merge_open_button = QPushButton("打开输出目录")
        self.merge_open_button.clicked.connect(self.open_merge_output)
        self.merge_start_button = QPushButton("开始合并")
        self.merge_start_button.clicked.connect(self.start_merge)
        self.merge_cancel_button = QPushButton("取消")
        self.merge_cancel_button.clicked.connect(self.cancel_merge)
        actions.addWidget(self.merge_status_label, 1)
        actions.addWidget(self.merge_preview_button)
        actions.addWidget(self.merge_open_button)
        actions.addWidget(self.merge_start_button)
        actions.addWidget(self.merge_cancel_button)
        root.addLayout(actions)
        self.merge_progress = QProgressBar()
        self.merge_progress.setRange(0, 100)
        self.merge_progress.setValue(0)
        root.addWidget(self.merge_progress)

        log_group = QGroupBox("合并日志")
        log_layout = QVBoxLayout(log_group)
        self.merge_log_edit = QPlainTextEdit()
        self.merge_log_edit.setReadOnly(True)
        self.merge_log_edit.setMaximumBlockCount(2000)
        self.merge_clear_log_button = QPushButton("清空日志")
        self.merge_clear_log_button.clicked.connect(self.merge_log_edit.clear)
        log_layout.addWidget(self.merge_log_edit, 1)
        log_layout.addWidget(self.merge_clear_log_button, 0, Qt.AlignmentFlag.AlignRight)
        root.addWidget(log_group, 1)

        self.merge_video_edit.textChanged.connect(self._sync_buttons)
        self.merge_audio_list.itemSelectionChanged.connect(self._sync_buttons)
        self.merge_output_edit.textChanged.connect(self._sync_buttons)

    def _load_controls(self) -> None:
        self.directory_edit.setText(self.settings.last_directory)
        profile_index = self.profile_combo.findData(self.settings.compression.profile_id)
        self.profile_combo.setCurrentIndex(profile_index if profile_index >= 0 else 0)
        loaded_profile = self.preset_catalog.combination(
            str(self.profile_combo.currentData() or CUSTOM_PROFILE_ID)
        )
        self.profile_description_label.setText(
            loaded_profile.description if loaded_profile else "组合预设不可用。"
        )
        self.manual_args_edit.setText(self.settings.compression.manual_ffmpeg_args)
        self.audio_combo.setCurrentIndex(
            max(0, self.audio_combo.findData(self.settings.compression.audio_mode))
        )
        self.audio_bitrate_spin.setValue(self.settings.compression.audio_bitrate_kbps)
        self.container_combo.setCurrentIndex(
            max(0, self.container_combo.findData(self.settings.compression.container))
        )
        self.max_dimension_spin.setValue(self.settings.compression.max_dimension)
        self.extreme_size_check.setChecked(self.settings.compression.extreme_size)
        self.saving_spin.setValue(self.settings.compression.min_saving_percent)
        self.quality_spin.setValue(self.settings.compression.quality)
        self.extract_track_spin.setValue(self.settings.extraction.track_number)
        self.extract_format_combo.setCurrentIndex(
            max(0, self.extract_format_combo.findData(self.settings.extraction.output_format))
        )
        self.extract_bitrate_spin.setValue(self.settings.extraction.bitrate_kbps)
        self.extract_output_edit.setText(self.settings.extraction.output_directory)
        self.merge_preserve_check.setChecked(self.settings.merge.preserve_original_audio)
        self.merge_container_combo.setCurrentIndex(
            max(0, self.merge_container_combo.findData(self.settings.merge.container))
        )
        self.merge_bitrate_spin.setValue(self.settings.merge.bitrate_kbps)
        self.merge_language_edit.setText(self.settings.merge.language)
        self.merge_title_edit.setText(self.settings.merge.title_prefix)
        self.merge_output_edit.setText(self.settings.merge.output_directory)
        self.advanced_group.setChecked(
            self.settings.compression.profile_id == CUSTOM_PROFILE_ID
            or bool(self.settings.compression.manual_ffmpeg_args.strip())
        )
        self._extraction_format_changed()
        self._update_summary()

    def append_log(self, text: str) -> None:
        self.log_edit.appendPlainText(text)

    def check_dependencies(self) -> None:
        if self.dependency_worker and self.dependency_worker.isRunning():
            return
        self.dependency_label.setText("正在检查 FFmpeg 与编码器…")
        self.recheck_button.setEnabled(False)
        self.dependency_worker = DependencyWorker(self.settings.ffmpeg_dir, self)
        self.dependency_worker.toolchain_ready.connect(self.dependencies_ready)
        self.dependency_worker.finished.connect(self._dependency_thread_finished)
        self.dependency_worker.start()
        self._sync_buttons()

    def _dependency_thread_finished(self) -> None:
        if self.dependency_worker:
            self.dependency_worker.deleteLater()
        self.dependency_worker = None
        self.recheck_button.setEnabled(True)

    def dependencies_ready(self, toolchain: Toolchain) -> None:
        self.toolchain = toolchain
        was_synchronizing = self._synchronizing_controls
        self._synchronizing_controls = True
        self.encoder_combo.blockSignals(True)
        self.encoder_combo.clear()
        for encoder in toolchain.available_encoders:
            self.encoder_combo.addItem(ENCODER_LABELS.get(encoder, encoder), encoder)
        preferred = self.settings.compression.encoder
        preferred_index = self.encoder_combo.findData(preferred)
        if preferred_index < 0:
            preferred_index = self.encoder_combo.findData("libx265")
        if preferred_index >= 0:
            self.encoder_combo.setCurrentIndex(preferred_index)
        self.encoder_combo.blockSignals(False)
        if toolchain.ready:
            encoder_text = "、".join(toolchain.available_encoders)
            self.dependency_label.setText(
                f"就绪：{toolchain.ffmpeg_version}；可用编码器：{encoder_text}"
            )
            self.append_log(f"FFmpeg：{toolchain.ffmpeg_path}")
            self.append_log(f"FFprobe：{toolchain.ffprobe_path}")
        else:
            self.dependency_label.setText(toolchain.error)
            self.append_log(toolchain.error)
        self.current_encoder = ""
        self.encoder_changed()
        self._synchronizing_controls = was_synchronizing
        self._sync_profile_availability()
        self._sync_buttons()

    def choose_ffmpeg_directory(self) -> None:
        start = self.settings.ffmpeg_dir or str(Path.home())
        directory = QFileDialog.getExistingDirectory(self, "选择 FFmpeg bin 目录", start)
        if directory:
            self.settings.ffmpeg_dir = directory
            self._save_settings()
            self.check_dependencies()

    def choose_directory(self) -> None:
        start = self.directory_edit.text().strip() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(self, "选择视频目录", start)
        if directory:
            self.directory_edit.setText(directory)

    @staticmethod
    def _list_paths(widget: QListWidget) -> list[Path]:
        return [Path(widget.item(index).text()) for index in range(widget.count())]

    def _add_unique_paths(self, widget: QListWidget, paths: list[str]) -> None:
        existing = {str(path.resolve()).casefold() for path in self._list_paths(widget)}
        for value in paths:
            path = Path(value)
            key = str(path.resolve()).casefold()
            if key not in existing:
                widget.addItem(str(path))
                existing.add(key)
        self._sync_buttons()

    def add_extraction_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "选择待提取音频的视频",
            self.settings.last_directory or str(Path.home()),
            VIDEO_FILE_FILTER,
        )
        if paths:
            self._add_unique_paths(self.extract_file_list, paths)

    def remove_extraction_files(self) -> None:
        for item in self.extract_file_list.selectedItems():
            self.extract_file_list.takeItem(self.extract_file_list.row(item))
        self._sync_buttons()

    def clear_extraction_files(self) -> None:
        self.extract_file_list.clear()
        self._sync_buttons()

    def choose_extraction_output(self) -> None:
        start = self.extract_output_edit.text().strip() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(self, "选择音频输出目录", start)
        if directory:
            self.extract_output_edit.setText(directory)

    def choose_merge_video(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "选择源视频",
            self.settings.last_directory or str(Path.home()),
            VIDEO_FILE_FILTER,
        )
        if path:
            self.merge_video_edit.setText(path)

    def add_merge_audio_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "选择要追加的音频",
            str(Path.home()),
            AUDIO_FILE_FILTER,
        )
        if paths:
            self._add_unique_paths(self.merge_audio_list, paths)

    def remove_merge_audio_files(self) -> None:
        for item in self.merge_audio_list.selectedItems():
            self.merge_audio_list.takeItem(self.merge_audio_list.row(item))
        self._sync_buttons()

    def clear_merge_audio_files(self) -> None:
        self.merge_audio_list.clear()
        self._sync_buttons()

    def choose_merge_output(self) -> None:
        start = self.merge_output_edit.text().strip() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(self, "选择合并输出目录", start)
        if directory:
            self.merge_output_edit.setText(directory)

    def _extraction_format_changed(self) -> None:
        self.extract_bitrate_spin.setEnabled(
            self.extract_format_combo.currentData() in {"mp3", "aac"}
        )
        self._sync_buttons()

    def _open_output_directory(self, configured: str, fallback: Path | None) -> None:
        directory = Path(configured) if configured.strip() else fallback
        if directory is None or not directory.is_dir():
            QMessageBox.information(self, "没有输出目录", "请先选择文件或指定有效的输出目录。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory.resolve())))

    def open_extraction_output(self) -> None:
        paths = self._list_paths(self.extract_file_list)
        self._open_output_directory(
            self.extract_output_edit.text(), paths[0].parent if paths else None
        )

    def open_merge_output(self) -> None:
        video_text = self.merge_video_edit.text().strip()
        fallback = Path(video_text).parent if video_text else None
        self._open_output_directory(self.merge_output_edit.text(), fallback)

    def _show_command_dialog(self, title: str, command: list[str]) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(920, 320)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(command_for_display(command))
        editor.setReadOnly(True)
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def start_scan(self) -> None:
        if not self.toolchain.ready or self.toolchain.ffprobe_path is None:
            QMessageBox.warning(self, "无法扫描", self.toolchain.error or "FFprobe 不可用")
            return
        directory = Path(self.directory_edit.text().strip())
        if not directory.is_dir():
            QMessageBox.warning(self, "目录无效", "请选择存在的视频目录。")
            return
        self.settings.last_directory = str(directory)
        self._save_settings()
        self.model.clear()
        self.scan_busy = True
        self.scan_progress_label.setText("正在扫描…")
        self.scan_worker = ScanWorker(directory, self.toolchain.ffprobe_path, self)
        self.scan_worker.media_ready.connect(self.scan_media_ready)
        self.scan_worker.media_failed.connect(self.scan_media_failed)
        self.scan_worker.scan_progress.connect(self.scan_progress_changed)
        self.scan_worker.scan_completed.connect(self.scan_completed)
        self.scan_worker.finished.connect(self._scan_thread_finished)
        self.scan_worker.start()
        self._sync_buttons()

    def cancel_scan(self) -> None:
        if self.scan_worker:
            self.scan_worker.cancel()
            self.scan_progress_label.setText("正在取消扫描…")

    def scan_media_ready(self, media: MediaInfo) -> None:
        self.model.add_media(media, assess_suitability(media, self.settings.suitability))

    def scan_media_failed(self, path: str, message: str) -> None:
        self.model.add_error(Path(path), message)
        self.append_log(f"探测失败 [{path}]：{message}")

    def scan_progress_changed(self, current: int, total: int) -> None:
        self.scan_progress_label.setText(f"扫描：{current} / {total}")

    def scan_completed(self, cancelled: bool) -> None:
        successful = len([row for row in self.model.rows if row.media])
        failed = len(self.model.rows) - successful
        prefix = "扫描已取消" if cancelled else "扫描完成"
        self.scan_progress_label.setText(f"{prefix}：成功 {successful}，失败 {failed}")

    def _scan_thread_finished(self) -> None:
        self.scan_busy = False
        if self.scan_worker:
            self.scan_worker.deleteLater()
        self.scan_worker = None
        self._sync_buttons()

    def edit_rules(self) -> None:
        dialog = RulesDialog(self.settings.suitability, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.settings.suitability = dialog.rules()
            self.model.rescore(self.settings.suitability)
            self._save_settings()
            self.append_log("推荐规则已更新，现有扫描结果已重新计算。")

    def _profile_changed(self) -> None:
        profile = self.preset_catalog.combination(
            str(self.profile_combo.currentData() or CUSTOM_PROFILE_ID)
        )
        if profile is None:
            self.profile_description_label.setText("组合预设不可用。")
            return
        self.profile_description_label.setText(profile.description)
        if self._synchronizing_controls:
            return
        if profile.settings is None:
            self.advanced_group.setChecked(True)
        elif (
            self.toolchain.ready
            and profile.settings.encoder not in self.toolchain.available_encoders
        ):
            self.append_log(
                f"组合预设“{profile.name}”需要当前不可用的编码器："
                f"{profile.settings.encoder}。已切换到高级自定义。"
            )
            self._select_custom_profile()
        else:
            self._apply_combination_profile(profile)
        self._update_summary()

    def _apply_combination_profile(self, profile: CombinationPreset) -> None:
        if profile.settings is None:
            return
        values = replace(profile.settings)
        was_synchronizing = self._synchronizing_controls
        self._synchronizing_controls = True
        try:
            encoder_index = self.encoder_combo.findData(values.encoder)
            if encoder_index >= 0:
                self.encoder_combo.setCurrentIndex(encoder_index)
            self.quality_spin.setValue(values.quality)
            preset_index = self.preset_combo.findData(values.preset)
            if preset_index >= 0:
                self.preset_combo.setCurrentIndex(preset_index)
            self.audio_combo.setCurrentIndex(
                max(0, self.audio_combo.findData(values.audio_mode))
            )
            self.audio_bitrate_spin.setValue(values.audio_bitrate_kbps)
            self.container_combo.setCurrentIndex(
                max(0, self.container_combo.findData(values.container))
            )
            self.max_dimension_spin.setValue(values.max_dimension)
            self.extreme_size_check.setChecked(values.extreme_size)
            self.saving_spin.setValue(values.min_saving_percent)
            self.manual_args_edit.clear()
            self.advanced_group.setChecked(False)
            self.settings.compression = replace(values)
            self.settings.qualities[values.encoder] = values.quality
            self.settings.presets[values.encoder] = values.preset
        finally:
            self._synchronizing_controls = was_synchronizing
        self.audio_bitrate_spin.setEnabled(values.audio_mode != "copy")
        self._update_preset_description()
        self._update_manual_arguments_status()

    def _select_custom_profile(self) -> None:
        index = self.profile_combo.findData(CUSTOM_PROFILE_ID)
        if index >= 0 and self.profile_combo.currentIndex() != index:
            self.profile_combo.setCurrentIndex(index)
        elif index >= 0:
            profile = self.preset_catalog.combination(CUSTOM_PROFILE_ID)
            if profile:
                self.profile_description_label.setText(profile.description)
        self.advanced_group.setChecked(True)

    def _sync_profile_availability(self) -> None:
        available = set(self.toolchain.available_encoders)
        for index in range(self.profile_combo.count()):
            profile = self.preset_catalog.combination(
                str(self.profile_combo.itemData(index))
            )
            required = profile.settings.encoder if profile and profile.settings else ""
            enabled = not self.toolchain.ready or not required or required in available
            item = self.profile_combo.model().item(index)
            if item is not None:
                item.setEnabled(enabled)
                item.setToolTip(
                    profile.description
                    if enabled and profile
                    else f"需要当前不可用的编码器：{required}"
                )
        current = self.preset_catalog.combination(
            str(self.profile_combo.currentData() or CUSTOM_PROFILE_ID)
        )
        if (
            self.toolchain.ready
            and current
            and current.settings
            and current.settings.encoder not in available
        ):
            unavailable_name = current.name
            required = current.settings.encoder
            self._select_custom_profile()
            self.append_log(
                f"组合预设“{unavailable_name}”需要 {required}，当前不可用；"
                "已保留可用参数并切换到高级自定义。"
            )

    def _advanced_toggled(self, checked: bool) -> None:
        if checked and not self._synchronizing_controls:
            self._select_custom_profile()

    def _preset_changed(self) -> None:
        self._update_preset_description()
        self.parameters_changed()

    def _update_preset_description(self) -> None:
        if not hasattr(self, "preset_description_label"):
            return
        encoder = self.encoder_combo.currentData()
        preset = self.preset_combo.currentData()
        description = next(
            (
                item.description
                for item in self.preset_catalog.presets_for_encoder(str(encoder or ""))
                if item.value == preset
            ),
            "当前编码器没有可用的速度预设说明。",
        )
        self.preset_description_label.setText(description)

    def _manual_arguments_changed(self, _text: str) -> None:
        self._update_manual_arguments_status()
        self.parameters_changed()

    def _update_manual_arguments_status(self) -> None:
        if not hasattr(self, "manual_args_status_label"):
            return
        value = self.manual_args_edit.text().strip()
        if not value:
            self.manual_args_status_label.setText("未添加附加参数")
            self.manual_args_status_label.setStyleSheet("color: #555;")
            return
        try:
            parsed = parse_manual_arguments(value, self.preset_catalog)
        except PresetCatalogError as exc:
            self.manual_args_status_label.setText(f"参数无效：{exc}")
            self.manual_args_status_label.setStyleSheet("color: #b00020;")
            return
        option_count = sum(
            1 for token in parsed if token in self.preset_catalog.manual_arguments
        )
        self.manual_args_status_label.setText(
            f"校验通过：{option_count} 个安全附加参数"
        )
        self.manual_args_status_label.setStyleSheet("color: #166534;")

    def _show_manual_arguments(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("可用的安全 FFmpeg 附加参数")
        dialog.resize(820, 560)
        layout = QVBoxLayout(dialog)
        intro = QLabel(
            "每个参数必须带前导短横线，并按说明提供值。输入会解析为参数数组，"
            "不支持 -i、-map、-y、输出路径或完整 shell 命令。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        lines = [
            f"{item.option} <{item.value_hint}>\n    {item.description}"
            for item in self.preset_catalog.manual_arguments.values()
        ]
        editor.setPlainText("\n\n".join(lines) or "预设文件未提供可用参数。")
        layout.addWidget(editor, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def encoder_changed(self) -> None:
        new_encoder = self.encoder_combo.currentData()
        if not new_encoder:
            return
        if self.current_encoder:
            self.settings.qualities[self.current_encoder] = self.quality_spin.value()
            current_preset = self.preset_combo.currentData()
            if current_preset:
                self.settings.presets[self.current_encoder] = str(current_preset)
        self.current_encoder = new_encoder
        self.quality_label.setText("CRF" if new_encoder in SOFTWARE_ENCODERS else "CQ")
        self.quality_spin.blockSignals(True)
        self.quality_spin.setValue(
            self.settings.qualities.get(new_encoder, DEFAULT_QUALITIES[new_encoder])
        )
        self.quality_spin.blockSignals(False)
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        presets = self.preset_catalog.presets_for_encoder(str(new_encoder))
        for item in presets:
            self.preset_combo.addItem(item.value, item.value)
        preset = self.settings.presets.get(new_encoder, DEFAULT_PRESETS[new_encoder])
        index = self.preset_combo.findData(preset)
        self.preset_combo.setCurrentIndex(index if index >= 0 else 0)
        self.preset_combo.blockSignals(False)
        self._update_preset_description()
        self.parameters_changed()

    def parameters_changed(self) -> None:
        self.audio_bitrate_spin.setEnabled(self.audio_combo.currentData() != "copy")
        if self._controls_loaded and not self._synchronizing_controls:
            self._select_custom_profile()
        self._update_summary()

    def current_compression_settings(self) -> CompressionSettings:
        return CompressionSettings(
            encoder=self.encoder_combo.currentData() or "libx265",
            quality=self.quality_spin.value(),
            preset=str(self.preset_combo.currentData() or "medium"),
            audio_mode=self.audio_combo.currentData() or "auto",
            audio_bitrate_kbps=self.audio_bitrate_spin.value(),
            container=self.container_combo.currentData() or "auto",
            max_dimension=self.max_dimension_spin.value(),
            extreme_size=self.extreme_size_check.isChecked(),
            min_saving_percent=self.saving_spin.value(),
            profile_id=str(self.profile_combo.currentData() or CUSTOM_PROFILE_ID),
            manual_ffmpeg_args=self.manual_args_edit.text().strip(),
        )

    def current_extraction_settings(self) -> AudioExtractionSettings:
        return AudioExtractionSettings(
            track_number=self.extract_track_spin.value(),
            output_format=self.extract_format_combo.currentData() or "mp3",
            bitrate_kbps=self.extract_bitrate_spin.value(),
            output_directory=self.extract_output_edit.text().strip(),
        )

    def current_merge_settings(self) -> AudioMergeSettings:
        return AudioMergeSettings(
            preserve_original_audio=self.merge_preserve_check.isChecked(),
            container=self.merge_container_combo.currentData() or "auto",
            bitrate_kbps=self.merge_bitrate_spin.value(),
            language=self.merge_language_edit.text().strip() or "und",
            title_prefix=self.merge_title_edit.text(),
            output_directory=self.merge_output_edit.text().strip(),
        )

    def _update_summary(self) -> None:
        if not hasattr(self, "summary_label"):
            return
        settings = self.current_compression_settings()
        quality_name = "CRF" if settings.encoder in SOFTWARE_ENCODERS else "CQ"
        dimension = str(settings.max_dimension) if settings.max_dimension else "保持"
        extreme = " · 极致体积（30 fps / 短边 720）" if settings.extreme_size else ""
        profile = self.preset_catalog.combination(settings.profile_id)
        profile_name = profile.name if profile else "未知方案"
        manual_summary = ""
        if settings.manual_ffmpeg_args:
            try:
                parsed = parse_manual_arguments(
                    settings.manual_ffmpeg_args, self.preset_catalog
                )
                count = sum(
                    1
                    for token in parsed
                    if token in self.preset_catalog.manual_arguments
                )
                manual_summary = f" · 附加参数 {count} 项"
            except PresetCatalogError:
                manual_summary = " · 附加参数有误"
        self.summary_label.setText(
            f"{profile_name} · {settings.encoder} · {quality_name} {settings.quality} · "
            f"{settings.preset} · "
            f"音频 {settings.audio_mode} · 容器 {settings.container} · 长边 {dimension} · "
            f"至少节省 {settings.min_saving_percent:.1f}%{extreme}{manual_summary}"
        )

    def _store_controls(self) -> None:
        compression = self.current_compression_settings()
        self.settings.compression = compression
        self.settings.qualities[compression.encoder] = compression.quality
        self.settings.presets[compression.encoder] = compression.preset
        self.settings.extraction = self.current_extraction_settings()
        self.settings.merge = self.current_merge_settings()

    def _save_settings(self) -> None:
        self._store_controls()
        try:
            save_settings(self.settings)
        except OSError as exc:
            self.append_log(f"设置保存失败：{exc}")

    def _preflight(self, media_items: list[MediaInfo]) -> tuple[CompressionSettings, list[str]]:
        settings = self.current_compression_settings()
        errors: list[str] = []
        try:
            validate_compression_settings(settings)
        except CommandBuildError as exc:
            errors.append(str(exc))
            return settings, errors
        if settings.encoder not in self.toolchain.available_encoders:
            errors.append(f"编码器当前不可用：{settings.encoder}")
        for media in media_items:
            if not media.path.is_file():
                errors.append(f"源文件不存在：{media.path}")
                continue
            try:
                output_plan = plan_output(media, settings, "preview")
                build_ffmpeg_command(
                    media,
                    settings,
                    output_plan.temp_path,
                    self.toolchain.ffmpeg_path or "ffmpeg",
                    output_plan,
                )
            except CommandBuildError as exc:
                errors.append(f"{media.path.name}：{exc}")
        return settings, errors

    def show_command_preview(self) -> None:
        selected = self.model.selected_media()
        if not selected:
            selected = [row.media for row in self.model.rows if row.media][:1]
        if not selected:
            QMessageBox.information(self, "没有文件", "请先扫描视频并至少选择一项。")
            return
        settings, errors = self._preflight(selected[:1])
        if errors:
            QMessageBox.warning(self, "命令无法生成", "\n".join(errors))
            return
        media = selected[0]
        plan = plan_output(media, settings, "preview")
        command = build_ffmpeg_command(
            media,
            settings,
            plan.temp_path,
            self.toolchain.ffmpeg_path or "ffmpeg",
            plan,
        )
        dialog = QDialog(self)
        dialog.setWindowTitle(f"命令预览 - {media.path.name}")
        dialog.resize(920, 320)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(command_for_display(command))
        editor.setReadOnly(True)
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def start_compression(self) -> None:
        selected = self.model.selected_media()
        if not selected:
            QMessageBox.information(self, "没有选择", "请勾选至少一个可压缩视频。")
            return
        settings, errors = self._preflight(selected)
        if errors:
            QMessageBox.warning(self, "参数或文件存在问题", "\n".join(errors[:12]))
            return
        self._save_settings()
        self.compression_busy = True
        self.queue_progress.setRange(0, len(selected))
        self.queue_progress.setValue(0)
        self.compression_worker = CompressionQueueWorker(
            selected, settings, self.toolchain, self
        )
        self.compression_worker.job_started.connect(
            lambda path: self.model.set_job_started(Path(path))
        )
        self.compression_worker.job_progress.connect(
            lambda path, progress: self.model.set_progress(Path(path), progress)
        )
        self.compression_worker.job_log.connect(self._job_log)
        self.compression_worker.job_completed.connect(self._job_completed)
        self.compression_worker.queue_progress.connect(
            lambda current, total: self.queue_progress.setValue(current)
        )
        self.compression_worker.queue_completed.connect(self._queue_completed)
        self.compression_worker.finished.connect(self._compression_thread_finished)
        self.compression_worker.start()
        self._sync_buttons()

    def _job_log(self, path: str, line: str) -> None:
        self.append_log(f"[{Path(path).name}] {line}")

    def _job_completed(self, result: JobResult) -> None:
        self.model.set_job_result(result)
        self.append_log(f"[{result.source_path.name}] {result.status.value}：{result.message}")

    def _queue_completed(self, results: list[JobResult]) -> None:
        counts = {status: 0 for status in JobStatus}
        for result in results:
            counts[result.status] += 1
        summary = (
            f"成功 {counts[JobStatus.SUCCESS]}，未替换 {counts[JobStatus.NOT_REPLACED]}，"
            f"失败 {counts[JobStatus.FAILED]}，取消 {counts[JobStatus.CANCELLED]}，"
            f"需人工恢复 {counts[JobStatus.MANUAL_RECOVERY]}。"
        )
        if counts[JobStatus.MANUAL_RECOVERY]:
            QMessageBox.critical(self, "队列完成但需要人工处理", summary + "\n请查看运行日志中的路径。")
        elif counts[JobStatus.FAILED]:
            QMessageBox.warning(self, "队列部分失败", summary)
        else:
            QMessageBox.information(self, "队列完成", summary)

    def cancel_compression(self) -> None:
        if self.compression_worker:
            self.compression_worker.cancel()
            self.append_log("正在取消当前压缩，后续任务不会启动…")

    def _compression_thread_finished(self) -> None:
        self.compression_busy = False
        if self.compression_worker:
            self.compression_worker.deleteLater()
        self.compression_worker = None
        self._sync_buttons()

    def show_extraction_preview(self) -> None:
        paths = self._list_paths(self.extract_file_list)
        if not paths:
            QMessageBox.information(self, "没有文件", "请先添加至少一个视频。")
            return
        try:
            info = probe_file(paths[0], self.toolchain.ffprobe_path or "ffprobe")
            settings = self.current_extraction_settings()
            plan = plan_audio_extraction(paths[0], settings, "preview")
            command = build_audio_extraction_command(
                info, settings, plan.temp_path, self.toolchain.ffmpeg_path or "ffmpeg"
            )
        except (MediaToolError, ProbeError, OSError) as exc:
            QMessageBox.warning(self, "命令无法生成", str(exc))
            return
        self._show_command_dialog(f"提取命令 - {paths[0].name}", command)

    def start_extraction(self) -> None:
        paths = self._list_paths(self.extract_file_list)
        if not paths:
            QMessageBox.information(self, "没有文件", "请先添加至少一个视频。")
            return
        missing = [str(path) for path in paths if not path.is_file()]
        if missing:
            QMessageBox.warning(self, "源文件不存在", "\n".join(missing[:12]))
            return
        settings = self.current_extraction_settings()
        errors: list[str] = []
        final_paths: set[Path] = set()
        for path in paths:
            try:
                plan = plan_audio_extraction(path, settings, "preview")
                if plan.final_path in final_paths:
                    raise MediaToolError(f"多个源文件将输出到同一路径：{plan.final_path}")
                final_paths.add(plan.final_path)
            except MediaToolError as exc:
                errors.append(f"{path.name}：{exc}")
        if errors:
            QMessageBox.warning(self, "无法开始提取", "\n".join(errors[:12]))
            return
        self._save_settings()
        self.extraction_busy = True
        self._extract_completed_count = 0
        self._extract_total_count = len(paths)
        self.extract_progress.setValue(0)
        self.extract_status_label.setText(f"准备提取 0 / {len(paths)}")
        self.extraction_worker = AudioExtractionQueueWorker(
            paths, settings, self.toolchain, self
        )
        self.extraction_worker.job_started.connect(
            lambda path: self.extract_status_label.setText(f"正在提取：{Path(path).name}")
        )
        self.extraction_worker.job_progress.connect(self._extraction_progress_changed)
        self.extraction_worker.job_log.connect(
            lambda path, line: self.extract_log_edit.appendPlainText(
                f"[{Path(path).name}] {line}"
            )
        )
        self.extraction_worker.job_completed.connect(self._extraction_job_completed)
        self.extraction_worker.queue_progress.connect(self._extraction_queue_progress)
        self.extraction_worker.queue_completed.connect(self._extraction_queue_completed)
        self.extraction_worker.finished.connect(self._extraction_thread_finished)
        self.extraction_worker.start()
        self._sync_buttons()

    def _extraction_progress_changed(self, _path: str, value: int) -> None:
        total = max(1, getattr(self, "_extract_total_count", 1))
        completed = getattr(self, "_extract_completed_count", 0)
        self.extract_progress.setValue(int((completed * 100 + value) / total))

    def _extraction_job_completed(self, result: JobResult) -> None:
        self.extract_log_edit.appendPlainText(
            f"[{result.source_path.name}] {result.status.value}：{result.message}"
        )

    def _extraction_queue_progress(self, current: int, total: int) -> None:
        self._extract_completed_count = current
        self.extract_progress.setValue(int(current / max(1, total) * 100))
        self.extract_status_label.setText(f"队列进度：{current} / {total}")

    def _extraction_queue_completed(self, results: list[JobResult]) -> None:
        successful = sum(result.status is JobStatus.SUCCESS for result in results)
        failed = sum(result.status is JobStatus.FAILED for result in results)
        cancelled = sum(result.status is JobStatus.CANCELLED for result in results)
        self.extract_status_label.setText(
            f"完成：成功 {successful}，失败 {failed}，取消 {cancelled}"
        )

    def cancel_extraction(self) -> None:
        if self.extraction_worker:
            self.extraction_worker.cancel()
            self.extract_status_label.setText("正在取消提取队列…")

    def _extraction_thread_finished(self) -> None:
        self.extraction_busy = False
        if self.extraction_worker:
            self.extraction_worker.deleteLater()
        self.extraction_worker = None
        self._sync_buttons()

    def _probe_merge_inputs(self) -> tuple[MediaInfo, list, AudioMergeSettings]:
        video_path = Path(self.merge_video_edit.text().strip())
        audio_paths = self._list_paths(self.merge_audio_list)
        if not video_path.is_file():
            raise MediaToolError(f"源视频不存在：{video_path}")
        if not audio_paths:
            raise MediaToolError("请至少添加一个外部音频文件。")
        missing = [str(path) for path in audio_paths if not path.is_file()]
        if missing:
            raise MediaToolError("外部音频不存在：" + "、".join(missing))
        video = probe_media(video_path, self.toolchain.ffprobe_path or "ffprobe")
        audio_infos = [
            probe_file(path, self.toolchain.ffprobe_path or "ffprobe")
            for path in audio_paths
        ]
        return video, audio_infos, self.current_merge_settings()

    def show_merge_preview(self) -> None:
        try:
            video, audio_infos, settings = self._probe_merge_inputs()
            plan = plan_audio_merge(video, audio_infos, settings, "preview")
            command = build_audio_merge_command(
                video,
                audio_infos,
                settings,
                plan.temp_path,
                self.toolchain.ffmpeg_path or "ffmpeg",
                plan,
            )
        except (MediaToolError, ProbeError, OSError) as exc:
            QMessageBox.warning(self, "命令无法生成", str(exc))
            return
        self._show_command_dialog(f"合并命令 - {video.path.name}", command)

    def start_merge(self) -> None:
        video_path = Path(self.merge_video_edit.text().strip())
        audio_paths = self._list_paths(self.merge_audio_list)
        if not video_path.is_file():
            QMessageBox.warning(self, "无法开始合并", f"源视频不存在：{video_path}")
            return
        if not audio_paths:
            QMessageBox.warning(self, "无法开始合并", "请至少添加一个外部音频文件。")
            return
        missing = [str(path) for path in audio_paths if not path.is_file()]
        if missing:
            QMessageBox.warning(self, "无法开始合并", "外部音频不存在：" + "、".join(missing))
            return
        settings = self.current_merge_settings()
        output_directory = (
            Path(settings.output_directory) if settings.output_directory else video_path.parent
        )
        if not output_directory.is_dir():
            QMessageBox.warning(self, "无法开始合并", f"输出目录不存在：{output_directory}")
            return
        self._save_settings()
        self.merge_busy = True
        self.merge_progress.setValue(0)
        self.merge_status_label.setText(f"正在探测并合并：{video_path.name}")
        self.merge_worker = AudioMergeWorker(
            video_path,
            audio_paths,
            settings,
            self.toolchain,
            self,
        )
        self.merge_worker.job_progress.connect(self.merge_progress.setValue)
        self.merge_worker.job_log.connect(self.merge_log_edit.appendPlainText)
        self.merge_worker.job_completed.connect(self._merge_job_completed)
        self.merge_worker.finished.connect(self._merge_thread_finished)
        self.merge_worker.start()
        self._sync_buttons()

    def _merge_job_completed(self, result: JobResult) -> None:
        self.merge_status_label.setText(f"{result.status.value}：{result.message}")
        self.merge_log_edit.appendPlainText(
            f"[{result.source_path.name}] {result.status.value}：{result.message}"
        )
        if result.status is JobStatus.SUCCESS:
            self.merge_progress.setValue(100)

    def cancel_merge(self) -> None:
        if self.merge_worker:
            self.merge_worker.cancel()
            self.merge_status_label.setText("正在取消合并…")

    def _merge_thread_finished(self) -> None:
        self.merge_busy = False
        if self.merge_worker:
            self.merge_worker.deleteLater()
        self.merge_worker = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        ready = self.toolchain.ready
        has_directory = bool(self.directory_edit.text().strip()) if hasattr(self, "directory_edit") else False
        selected = bool(self.model.selected_media()) if hasattr(self, "model") else False
        busy = (
            self.scan_busy
            or self.compression_busy
            or self.extraction_busy
            or self.merge_busy
        )
        dependency_busy = bool(
            self.dependency_worker and self.dependency_worker.isRunning()
        )
        self.ffmpeg_button.setEnabled(not busy and not dependency_busy)
        self.recheck_button.setEnabled(not busy and not dependency_busy)
        if hasattr(self, "scan_button"):
            self.scan_button.setEnabled(ready and has_directory and not busy)
            self.cancel_scan_button.setEnabled(self.scan_busy)
            self.browse_button.setEnabled(not busy)
            self.directory_edit.setEnabled(not busy)
            self.start_button.setEnabled(ready and selected and not busy)
            self.cancel_button.setEnabled(self.compression_busy)
            self.preview_button.setEnabled(ready and bool(self.model.rows) and not busy)
            self.parameters_group.setEnabled(not busy)
            self.rules_button.setEnabled(not busy)
        if hasattr(self, "extract_file_list"):
            extract_has_files = self.extract_file_list.count() > 0
            extract_has_selection = bool(self.extract_file_list.selectedItems())
            self.extract_add_button.setEnabled(not busy)
            self.extract_remove_button.setEnabled(extract_has_selection and not busy)
            self.extract_clear_button.setEnabled(extract_has_files and not busy)
            self.extract_file_list.setEnabled(not busy)
            self.extract_options_group.setEnabled(not busy)
            self.extract_preview_button.setEnabled(ready and extract_has_files and not busy)
            self.extract_start_button.setEnabled(ready and extract_has_files and not busy)
            self.extract_cancel_button.setEnabled(self.extraction_busy)
            self.extract_open_button.setEnabled(
                bool(self.extract_output_edit.text().strip()) or extract_has_files
            )
        if hasattr(self, "merge_audio_list"):
            video_valid = Path(self.merge_video_edit.text().strip()).is_file()
            merge_has_audio = self.merge_audio_list.count() > 0
            merge_has_selection = bool(self.merge_audio_list.selectedItems())
            self.merge_video_button.setEnabled(not busy)
            self.merge_video_edit.setEnabled(not busy)
            self.merge_add_button.setEnabled(not busy)
            self.merge_remove_button.setEnabled(merge_has_selection and not busy)
            self.merge_clear_button.setEnabled(merge_has_audio and not busy)
            self.merge_audio_list.setEnabled(not busy)
            self.merge_options_group.setEnabled(not busy)
            can_merge = ready and video_valid and merge_has_audio and not busy
            self.merge_preview_button.setEnabled(can_merge)
            self.merge_start_button.setEnabled(can_merge)
            self.merge_cancel_button.setEnabled(self.merge_busy)
            self.merge_open_button.setEnabled(
                bool(self.merge_output_edit.text().strip()) or bool(self.merge_video_edit.text().strip())
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.scan_busy or self.compression_busy or self.extraction_busy or self.merge_busy:
            answer = QMessageBox.question(
                self,
                "任务仍在运行",
                "关闭程序将取消当前任务。确认关闭吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if self.scan_worker:
                self.scan_worker.cancel()
                self.scan_worker.wait(5000)
            if self.compression_worker:
                self.compression_worker.cancel()
                self.compression_worker.wait(7000)
            if self.extraction_worker:
                self.extraction_worker.cancel()
                self.extraction_worker.wait(7000)
            if self.merge_worker:
                self.merge_worker.cancel()
                self.merge_worker.wait(7000)
            workers = (
                self.scan_worker,
                self.compression_worker,
                self.extraction_worker,
                self.merge_worker,
            )
            if any(worker and worker.isRunning() for worker in workers):
                QMessageBox.warning(self, "正在取消", "任务尚未安全停止，请稍后再关闭。")
                event.ignore()
                return
        if self.dependency_worker and self.dependency_worker.isRunning():
            self.dependency_worker.wait(10_000)
            if self.dependency_worker.isRunning():
                QMessageBox.warning(self, "正在检查依赖", "依赖检查尚未结束，请稍后再关闭。")
                event.ignore()
                return
        self._save_settings()
        event.accept()


def run_app() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("大丸工具箱")
    app.setApplicationDisplayName("大丸工具箱")
    app.setStyle("Fusion")
    window = MainWindow()

    def handle_exception(exception_type, value, tb) -> None:
        details = "".join(traceback.format_exception(exception_type, value, tb))
        window.append_log(details)
        QMessageBox.critical(window, "程序错误", f"发生未处理错误：{value}\n详细信息已写入运行日志。")

    sys.excepthook = handle_exception
    window.show()
    return app.exec()
