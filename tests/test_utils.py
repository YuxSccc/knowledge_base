from __future__ import annotations

import sys

import pytest

from personal_kb.utils import run_command


def test_run_command_decodes_invalid_utf8_stderr(tmp_path):
    script = tmp_path / "emit_invalid_stderr.py"
    script.write_text(
        "import sys\n"
        "sys.stderr.buffer.write(b'bad-\\xe7-stderr')\n",
        encoding="utf-8",
    )

    completed = run_command([sys.executable, str(script)], cwd=tmp_path)

    assert completed.returncode == 0
    assert "bad-" in completed.stderr
    assert "\ufffd" in completed.stderr


def test_run_command_error_message_decodes_invalid_utf8_stderr(tmp_path):
    script = tmp_path / "fail_invalid_stderr.py"
    script.write_text(
        "import sys\n"
        "sys.stderr.buffer.write(b'bad-\\xe7-stderr')\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError) as exc_info:
        run_command([sys.executable, str(script)], cwd=tmp_path)

    message = str(exc_info.value)
    assert "command failed (2)" in message
    assert "bad-" in message
    assert "\ufffd" in message
