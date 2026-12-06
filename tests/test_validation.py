from __future__ import annotations

from app.config import Settings
from app.validation import Check, Report, check_environment


def test_check_line_marks_each_level():
    assert Check("x", True, "fine").line() == "[OK  ] x: fine"
    assert Check("x", False, "bad", level="error").line() == "[FAIL] x: bad"
    assert Check("x", False, "meh", level="warning").line() == "[WARN] x: meh"
    assert Check("x", False, "note", level="info").line() == "[INFO] x: note"


def test_info_checks_never_block():
    report = Report()
    report.add(Check("note", False, "just context", level="info"))
    assert report.failed == []
    assert "No blocking problems found" in report.text()
    assert "blocking problem(s)" not in report.text()


def test_report_counts_warnings_separately():
    report = Report()
    report.add(Check("w", False, "careful", level="warning"))
    report.add(Check("e", False, "broken"))
    text = report.text()
    assert "1 blocking problem(s)" in text
    assert "1 warning(s)" in text
    assert len(report.failed) == 1
    assert len(report.warnings) == 1


def test_environment_checks_render_format_and_font(tmp_path):
    settings = Settings(video_output_dir=str(tmp_path))
    report = check_environment(settings)
    names = {check.name for check in report.checks}
    assert {"ffmpeg_bin", "ffprobe_bin", "font", "video_duration", "video_size", "video_fps"} <= names
    assert not report.failed
