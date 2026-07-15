from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView

import compressor.gui as gui_module
from compressor.gui import (
    AudioExtractionQueueWorker,
    AudioMergeWorker,
    CompressionQueueWorker,
    HighContrastCheckDelegate,
    MainWindow,
    MediaTableModel,
    ScanWorker,
)
from compressor.models import (
    AppSettings,
    AudioExtractionSettings,
    AudioMergeSettings,
    JobResult,
    JobStatus,
    SuitabilityLevel,
    SuitabilityResult,
    Toolchain,
)


def ready_toolchain() -> Toolchain:
    return Toolchain(
        ffmpeg_path=Path("C:/tools/ffmpeg.exe"),
        ffprobe_path=Path("C:/tools/ffprobe.exe"),
        ffmpeg_version="ffmpeg test",
        ffprobe_version="ffprobe test",
        available_encoders=(
            "libx265",
            "libsvtav1",
            "libx264",
            "hevc_nvenc",
            "h264_nvenc",
        ),
    )


def test_table_model_has_real_checkbox_and_batch_selection(qtbot, media_factory) -> None:
    model = MediaTableModel()
    media = media_factory(Path("recommended.mp4"))
    result = SuitabilityResult(
        SuitabilityLevel.RECOMMENDED,
        3_500_000,
        2.0,
        "适合压缩",
        True,
    )
    model.add_media(media, result)
    index = model.index(0, 0)
    assert model.flags(index) & Qt.ItemFlag.ItemIsUserCheckable
    assert model.data(index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert model.data(model.index(0, 1), Qt.ItemDataRole.ForegroundRole) == QColor("#202020")
    assert model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    assert model.selected_media() == []
    model.set_checked("recommended")
    assert model.selected_media() == [media]


def test_checked_indicator_stays_high_contrast_on_selected_row(
    qtbot, media_factory
) -> None:
    model = MediaTableModel()
    media = media_factory(Path("selected.mp4"))
    model.add_media(
        media,
        SuitabilityResult(
            SuitabilityLevel.RECOMMENDED,
            3_500_000,
            2.0,
            "适合压缩",
            True,
        ),
    )
    table = QTableView()
    qtbot.addWidget(table)
    table.setModel(model)
    table.setItemDelegateForColumn(0, HighContrastCheckDelegate(table))
    table.resize(360, 100)
    table.selectRow(0)
    table.show()
    qtbot.wait(50)
    image = table.viewport().grab().toImage()
    target = HighContrastCheckDelegate.CHECKED_FILL
    assert any(
        image.pixelColor(x, y) == target
        for y in range(image.height())
        for x in range(image.width())
    )


def test_main_window_dependency_state_and_encoder_mapping(
    qtbot, monkeypatch
) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.encoder_combo.count() == 5, timeout=3000)
    assert window.windowTitle() == "大丸工具箱"
    assert "可用编码器" in window.dependency_label.text()
    assert isinstance(window.table.itemDelegateForColumn(0), HighContrastCheckDelegate)
    av1_index = window.encoder_combo.findData("libsvtav1")
    window.encoder_combo.setCurrentIndex(av1_index)
    assert window.quality_label.text() == "CRF"
    assert window.quality_spin.value() == 32
    assert window.preset_combo.currentText() == "6"
    hevc_index = window.encoder_combo.findData("hevc_nvenc")
    window.encoder_combo.setCurrentIndex(hevc_index)
    assert window.quality_label.text() == "CQ"
    assert window.preset_combo.currentText().startswith("p")
    x265_index = window.encoder_combo.findData("libx265")
    window.encoder_combo.setCurrentIndex(x265_index)
    assert window.quality_label.text() == "CRF"
    assert window.preset_combo.currentText() == "medium"


def test_extreme_size_control_round_trips_into_current_settings(
    qtbot, monkeypatch
) -> None:
    settings = AppSettings()
    settings.compression.extreme_size = True
    monkeypatch.setattr(gui_module, "load_settings", lambda: settings)
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.toolchain.ready, timeout=3000)
    assert window.extreme_size_check.isChecked()
    assert window.current_compression_settings().extreme_size is True
    assert "短边 720" in window.summary_label.text()


def test_compression_combination_profiles_apply_and_switch_to_custom(
    qtbot, monkeypatch
) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.toolchain.ready, timeout=3000)
    assert window.profile_combo.count() == 4
    assert [window.profile_combo.itemText(index) for index in range(4)] == [
        "均衡",
        "极致",
        "高兼容",
        "高级自定义",
    ]

    window.profile_combo.setCurrentIndex(window.profile_combo.findData("extreme"))
    settings = window.current_compression_settings()
    assert settings.profile_id == "extreme"
    assert settings.encoder == "libsvtav1"
    assert settings.quality == 32
    assert settings.preset == "6"
    assert settings.audio_mode == "aac"
    assert settings.audio_bitrate_kbps == 128
    assert settings.extreme_size is True
    assert settings.min_saving_percent == 10.0

    window.profile_combo.setCurrentIndex(window.profile_combo.findData("compatible"))
    settings = window.current_compression_settings()
    assert settings.encoder == "libx264"
    assert settings.quality == 23
    assert settings.audio_mode == "aac"
    assert settings.container == "mp4"

    window.profile_combo.setCurrentIndex(window.profile_combo.findData("balanced"))
    settings = window.current_compression_settings()
    assert settings.encoder == "libx265"
    assert settings.quality == 26
    assert settings.audio_mode == "auto"
    assert settings.container == "auto"

    window.quality_spin.setValue(31)
    assert window.profile_combo.currentData() == "custom"
    assert window.advanced_group.isChecked()


def test_preset_descriptions_and_manual_argument_validation(qtbot, monkeypatch) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.toolchain.ready, timeout=3000)

    medium_description = window.preset_description_label.text()
    slow_index = window.preset_combo.findData("slow")
    window.preset_combo.setCurrentIndex(slow_index)
    assert window.preset_description_label.text() != medium_description
    assert "更慢" in window.preset_description_label.text()

    window.manual_args_edit.setText("-g 240 -tune film")
    assert "校验通过" in window.manual_args_status_label.text()
    assert window.current_compression_settings().manual_ffmpeg_args == "-g 240 -tune film"
    window.manual_args_edit.setText("-i evil.mp4")
    assert "参数无效" in window.manual_args_status_label.text()
    _settings, errors = window._preflight([])
    assert errors and "附加 FFmpeg 参数无效" in errors[0]


def test_main_window_has_three_media_tool_tabs(qtbot, monkeypatch) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.toolchain.ready, timeout=3000)
    assert [window.tabs.tabText(index) for index in range(window.tabs.count())] == [
        "视频压缩",
        "音频提取",
        "音轨合并",
    ]


def test_audio_tool_buttons_require_valid_inputs(qtbot, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": ready_toolchain())
    video = tmp_path / "video.mp4"
    audio = tmp_path / "audio.wav"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.toolchain.ready, timeout=3000)
    assert not window.extract_start_button.isEnabled()
    assert not window.merge_start_button.isEnabled()
    window.extract_file_list.addItem(str(video))
    window.merge_video_edit.setText(str(video))
    window.merge_audio_list.addItem(str(audio))
    window._sync_buttons()
    assert window.extract_start_button.isEnabled()
    assert window.extract_preview_button.isEnabled()
    assert window.merge_start_button.isEnabled()
    assert window.merge_preview_button.isEnabled()


def test_audio_extraction_worker_reports_progress(qtbot, monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")

    def fake_execute(path, settings, **kwargs):
        kwargs["progress_callback"](40)
        kwargs["log_callback"]("extract log")
        return JobResult(Path(path), JobStatus.SUCCESS, "ok", output_path=tmp_path / "out.mp3")

    monkeypatch.setattr(gui_module, "execute_audio_extraction", fake_execute)
    worker = AudioExtractionQueueWorker(
        [source], AudioExtractionSettings(), ready_toolchain()
    )
    progress = []
    logs = []
    worker.job_progress.connect(lambda _path, value: progress.append(value))
    worker.job_log.connect(lambda _path, line: logs.append(line))
    with qtbot.waitSignal(worker.queue_completed, timeout=3000):
        worker.start()
    worker.wait(3000)
    assert progress == [40]
    assert logs == ["extract log"]


def test_audio_merge_worker_reports_completion(qtbot, monkeypatch, tmp_path: Path) -> None:
    video = tmp_path / "video.mp4"
    audio = tmp_path / "audio.wav"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")

    def fake_execute(video_path, audio_paths, settings, **kwargs):
        kwargs["progress_callback"](75)
        kwargs["log_callback"]("merge log")
        return JobResult(Path(video_path), JobStatus.SUCCESS, "ok", output_path=tmp_path / "out.mkv")

    monkeypatch.setattr(gui_module, "execute_audio_merge", fake_execute)
    worker = AudioMergeWorker(video, [audio], AudioMergeSettings(), ready_toolchain())
    progress = []
    logs = []
    results = []
    worker.job_progress.connect(progress.append)
    worker.job_log.connect(logs.append)
    worker.job_completed.connect(results.append)
    with qtbot.waitSignal(worker.job_completed, timeout=3000):
        worker.start()
    worker.wait(3000)
    assert progress == [75]
    assert logs == ["merge log"]
    assert results[0].status is JobStatus.SUCCESS


def test_missing_dependency_keeps_window_open_and_disables_scan(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(gui_module, "load_settings", lambda: AppSettings())
    monkeypatch.setattr(gui_module, "save_settings", lambda _settings: None)
    missing = Toolchain(None, None, error="未找到 ffmpeg 和 ffprobe")
    monkeypatch.setattr(gui_module, "find_toolchain", lambda _path="": missing)
    window = MainWindow()
    qtbot.addWidget(window)
    window.directory_edit.setText(str(tmp_path))
    window.show()
    qtbot.waitUntil(lambda: "未找到" in window.dependency_label.text(), timeout=3000)
    assert window.isVisible()
    assert not window.scan_button.isEnabled()


def test_scan_worker_emits_each_media_without_recursing(
    qtbot, monkeypatch, tmp_path: Path, media_factory
) -> None:
    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mkv"
    first.write_bytes(b"1")
    second.write_bytes(b"2")
    monkeypatch.setattr(gui_module, "scan_video_files", lambda _directory: [first, second])
    monkeypatch.setattr(
        gui_module,
        "probe_media",
        lambda path, _ffprobe, _cancel: media_factory(Path(path)),
    )
    worker = ScanWorker(tmp_path, Path("ffprobe"))
    received = []
    worker.media_ready.connect(received.append)
    with qtbot.waitSignal(worker.scan_completed, timeout=3000) as blocker:
        worker.start()
    worker.wait(3000)
    assert blocker.args == [False]
    assert [media.path.name for media in received] == ["one.mp4", "two.mkv"]


def test_scan_worker_cancelled_before_first_probe(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    source = tmp_path / "one.mp4"
    source.write_bytes(b"1")
    monkeypatch.setattr(gui_module, "scan_video_files", lambda _directory: [source])
    probed = []
    monkeypatch.setattr(gui_module, "probe_media", lambda *args: probed.append(args))
    worker = ScanWorker(tmp_path, Path("ffprobe"))
    worker.cancel()
    with qtbot.waitSignal(worker.scan_completed, timeout=3000) as blocker:
        worker.start()
    worker.wait(3000)
    assert blocker.args == [True]
    assert probed == []


def test_compression_queue_worker_reports_progress_and_results(
    qtbot, monkeypatch, tmp_path: Path, media_factory
) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")
    media = media_factory(source)

    def fake_execute(media_item, settings, **kwargs):
        kwargs["progress_callback"](55)
        kwargs["log_callback"]("test log")
        return JobResult(
            source_path=media_item.path,
            status=JobStatus.SUCCESS,
            message="ok",
            output_path=media_item.path,
        )

    monkeypatch.setattr(gui_module, "execute_and_replace", fake_execute)
    worker = CompressionQueueWorker(
        [media], AppSettings().compression, ready_toolchain()
    )
    progress = []
    results = []
    worker.job_progress.connect(lambda _path, value: progress.append(value))
    worker.job_completed.connect(results.append)
    with qtbot.waitSignal(worker.queue_completed, timeout=3000):
        worker.start()
    worker.wait(3000)
    assert progress == [55]
    assert results[0].status is JobStatus.SUCCESS
