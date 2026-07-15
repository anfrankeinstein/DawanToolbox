from __future__ import annotations

import threading
import sys
import time
from pathlib import Path

import pytest

import compressor.worker as worker_module
from compressor.models import CompressionSettings, JobStatus
from compressor.worker import (
    ManualRecoveryRequired,
    ReplacementError,
    commit_replacement,
    execute_and_replace,
)


def test_commit_replacement_moves_original_and_installs_output(tmp_path: Path) -> None:
    source = tmp_path / "原片.mp4"
    temp = tmp_path / ".原片.compressing-test.mp4"
    source.write_bytes(b"original")
    temp.write_bytes(b"compressed")
    backup = commit_replacement(source, temp, source)
    assert source.read_bytes() == b"compressed"
    assert backup.read_bytes() == b"original"
    assert backup.parent.name == "待删除"


def test_backup_name_never_overwrites(tmp_path: Path) -> None:
    source = tmp_path / "video.mp4"
    temp = tmp_path / ".video.compressing-test.mp4"
    backup_dir = tmp_path / "待删除"
    backup_dir.mkdir()
    (backup_dir / "video.mp4").write_bytes(b"old backup")
    source.write_bytes(b"new original")
    temp.write_bytes(b"compressed")
    backup = commit_replacement(source, temp, source)
    assert backup.name != "video.mp4"
    assert (backup_dir / "video.mp4").read_bytes() == b"old backup"
    assert backup.read_bytes() == b"new original"


def test_commit_refuses_changed_container_collision(tmp_path: Path) -> None:
    source = tmp_path / "video.avi"
    temp = tmp_path / ".video.compressing-test.mkv"
    final = tmp_path / "video.mkv"
    source.write_bytes(b"source")
    temp.write_bytes(b"temp")
    final.write_bytes(b"existing")
    with pytest.raises(ReplacementError, match="拒绝覆盖"):
        commit_replacement(source, temp, final)
    assert source.read_bytes() == b"source"
    assert final.read_bytes() == b"existing"


def test_commit_rolls_back_when_final_rename_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "video.mp4"
    temp = tmp_path / ".video.compressing-test.mp4"
    source.write_bytes(b"source")
    temp.write_bytes(b"temp")
    original_rename = Path.rename
    call_count = 0

    def flaky_rename(path: Path, target: Path):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("injected final failure")
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    with pytest.raises(ReplacementError, match="已回滚"):
        commit_replacement(source, temp, source)
    assert source.read_bytes() == b"source"
    assert temp.read_bytes() == b"temp"


def test_commit_reports_manual_recovery_when_rollback_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "video.mp4"
    temp = tmp_path / ".video.compressing-test.mp4"
    source.write_bytes(b"source")
    temp.write_bytes(b"temp")
    original_rename = Path.rename
    call_count = 0

    def broken_rename(path: Path, target: Path):
        nonlocal call_count
        call_count += 1
        if call_count in {2, 3}:
            raise OSError("injected failure")
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", broken_rename)
    with pytest.raises(ManualRecoveryRequired) as exc_info:
        commit_replacement(source, temp, source)
    assert exc_info.value.backup_path.exists()
    assert temp.exists()
    assert not source.exists()


def test_output_below_saving_threshold_keeps_original(
    tmp_path: Path, media_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"x" * 1000)
    media = media_factory(source, size=1000)

    def fake_run(command, duration, cancel, progress, log):
        Path(command[-1]).write_bytes(b"x" * 980)
        return 0, (), False

    def fake_probe(path, **kwargs):
        return media_factory(Path(path), size=980)

    monkeypatch.setattr(worker_module, "_run_ffmpeg", fake_run)
    monkeypatch.setattr(worker_module, "probe_media", fake_probe)
    result = execute_and_replace(media, CompressionSettings(min_saving_percent=5))
    assert result.status is JobStatus.NOT_REPLACED
    assert source.exists()
    assert source.stat().st_size == 1000
    assert not (tmp_path / "待删除").exists()


def test_ffmpeg_failure_keeps_original(
    tmp_path: Path, media_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")
    media = media_factory(source, size=6)
    monkeypatch.setattr(
        worker_module,
        "_run_ffmpeg",
        lambda *args, **kwargs: (1, ("injected ffmpeg failure",), False),
    )
    result = execute_and_replace(media, CompressionSettings())
    assert result.status is JobStatus.FAILED
    assert source.read_bytes() == b"source"
    assert not (tmp_path / "待删除").exists()


def test_duration_validation_failure_keeps_original(
    tmp_path: Path, media_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"x" * 1000)
    media = media_factory(source, size=1000, duration=20)

    def fake_run(command, duration, cancel, progress, log):
        Path(command[-1]).write_bytes(b"x" * 100)
        return 0, (), False

    monkeypatch.setattr(worker_module, "_run_ffmpeg", fake_run)
    monkeypatch.setattr(
        worker_module,
        "probe_media",
        lambda path, **kwargs: media_factory(Path(path), size=100, duration=10),
    )
    result = execute_and_replace(media, CompressionSettings())
    assert result.status is JobStatus.FAILED
    assert "时长" in result.message
    assert source.stat().st_size == 1000
    assert not (tmp_path / "待删除").exists()


def test_cancel_before_start_keeps_original(tmp_path: Path, media_factory) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"source")
    event = threading.Event()
    event.set()
    result = execute_and_replace(
        media_factory(source), CompressionSettings(), cancel_event=event
    )
    assert result.status is JobStatus.CANCELLED
    assert source.read_bytes() == b"source"


def test_running_process_can_be_cancelled_without_hanging() -> None:
    event = threading.Event()

    def cancel_soon() -> None:
        time.sleep(0.2)
        event.set()

    trigger = threading.Thread(target=cancel_soon, daemon=True)
    trigger.start()
    return_code, _logs, cancelled = worker_module._run_ffmpeg(
        [
            sys.executable,
            "-c",
            "import time; print('out_time_us=100000', flush=True); time.sleep(10)",
        ],
        duration_s=10,
        cancel_event=event,
        progress_callback=None,
        log_callback=None,
    )
    trigger.join(timeout=1)
    assert cancelled is True
    assert return_code != 0
