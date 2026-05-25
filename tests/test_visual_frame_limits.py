from pathlib import Path

from personal_kb.visual_extraction import (
    _compact_frame,
    _deterministic_downsample,
    _limit_frames_per_minute,
    _run_ffmpeg_scene_extract,
)


def test_limit_frames_per_minute_keeps_at_most_cap_per_minute() -> None:
    frames = [(Path(f"frame_{index}.jpg"), float(index)) for index in range(20)]

    limited = _limit_frames_per_minute(frames, per_minute_cap=6)

    assert len(limited) == 6
    assert limited[0][1] == 0.0
    assert limited[-1][1] == 19.0


def test_limit_frames_per_minute_handles_multiple_minutes() -> None:
    frames = [(Path(f"frame_{index}.jpg"), float(index * 10)) for index in range(18)]

    limited = _limit_frames_per_minute(frames, per_minute_cap=3)
    per_minute: dict[int, int] = {}
    for _, timestamp in limited:
        minute = int((timestamp or 0) // 60)
        per_minute[minute] = per_minute.get(minute, 0) + 1

    assert max(per_minute.values()) == 3
    assert len(limited) == 9


def test_deterministic_downsample_preserves_edges() -> None:
    frames = [(Path(f"frame_{index}.jpg"), float(index)) for index in range(10)]

    limited = _deterministic_downsample(frames, 4)

    assert len(limited) == 4
    assert limited[0] == frames[0]
    assert limited[-1] == frames[-1]


def test_compact_frame_omits_path_and_limits_ocr_text() -> None:
    row = {
        "index": 1,
        "timestamp": "00:00:01",
        "path": "data/items/example/extracted/visual/scene_frames/candidate.jpg",
        "cleaned_chars": 999,
        "numeric_token_count": 42,
        "table_like_line_count": 8,
        "info_score": 123,
        "table_like_lines": [f"line {index}" for index in range(8)],
        "cleaned_text": "一" * 600,
    }

    compact = _compact_frame(row)

    assert "path" not in compact
    assert len(compact["preview"]) <= 360
    assert len(compact["table_like_lines"]) <= 3


def test_compact_frame_preview_keeps_signal_lines_after_low_signal_prefix() -> None:
    row = {
        "index": 1,
        "timestamp": "00:00:01",
        "cleaned_chars": 700,
        "numeric_token_count": 12,
        "table_like_line_count": 2,
        "info_score": 500,
        "table_like_lines": [
            "指标A 3.60 历史分位约100%，当前信号较强",
            "指标B 227 同比+10.0%，实际兑现开始跟上",
        ],
        "cleaned_text": (
            "alpha beta gamma "
            + "x" * 260
            + "\n指标A 3.60 历史分位约100%，当前信号较强"
            + "\n指标B 227 同比+10.0%，实际兑现开始跟上"
        ),
    }

    compact = _compact_frame(row)

    assert "指标A" in compact["preview"]
    assert "指标B" in compact["preview"]


def test_run_ffmpeg_scene_extract_decodes_invalid_utf8_stderr(tmp_path) -> None:
    fake_ffmpeg = tmp_path / "fake_ffmpeg"
    fake_ffmpeg.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.stderr.buffer.write(b'scene-log-\\xe7')\n",
        encoding="utf-8",
    )
    fake_ffmpeg.chmod(0o755)
    candidates_dir = tmp_path / "frames"
    candidates_dir.mkdir()

    stderr = _run_ffmpeg_scene_extract(
        ffmpeg_path=str(fake_ffmpeg),
        video_path=tmp_path / "video.mp4",
        candidates_dir=candidates_dir,
        threshold=0.1,
        width=1280,
    )

    assert "scene-log-" in stderr
    assert "\ufffd" in stderr
