"""The compression dialog, driven without showing a window.

The window is built and then poked the way a user would poke it: the sentence
under the controls is the whole product here — it is what tells someone their
25 MB is going to cost them a soft picture — and it is computed, not static.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

import fcutil

tk = pytest.importorskip("tkinter", reason="tkinter not installed")

pytestmark = pytest.mark.skipif(
    not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
    reason="ffmpeg + ffprobe required",
)


@pytest.fixture
def window(detailed_video):
    from fileconverter import i18n
    from fileconverter.compress import probe_files
    from fileconverter.ui.compress_window_tk import CompressWindow

    i18n.init("en_US")
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no display: {e}")
    root.withdraw()
    win = CompressWindow(root, probe_files([detailed_video]))
    yield win
    root.destroy()


def test_the_quality_mode_promises_no_size(window):
    assert "quality" in window.estimate.cget("text").lower()


def test_a_reachable_target_reports_the_bitrates(window):
    window.mode.set("size")
    window.target.set("0.5")
    window._refresh()
    text = window.estimate.cget("text")
    assert "kbps" in text


def test_a_target_that_needs_a_smaller_picture_says_so(window):
    """The honest answer to "make this 100 KB": it will be that size, and it
    will look like porridge unless the resolution comes down too."""
    window.mode.set("size")
    window.target.set("0.05")
    window._refresh()
    text = window.estimate.cget("text").lower()
    assert "p to stay watchable" in text or "too small" in text


def test_choosing_the_resolution_clears_the_advice(window):
    """Once the user has acted on it, repeating it is nagging."""
    window.mode.set("size")
    window.target.set("0.1")
    window._refresh()
    before = window.estimate.cget("text")
    window.height.set("360p")
    window._refresh()
    after = window.estimate.cget("text")
    if "watchable" in before:
        assert "watchable" not in after


def test_a_target_the_file_already_meets_is_called_out(window):
    window.mode.set("size")
    window.target.set("9999")
    window._refresh()
    assert "already smaller" in window.estimate.cget("text")


def test_nonsense_in_the_size_box_disables_the_button(window):
    window.mode.set("size")
    window.target.set("banana")
    window._refresh()
    assert "disabled" in window.go.state()

    window.target.set("10")
    window._refresh()
    assert "disabled" not in window.go.state()


def test_the_size_box_is_only_live_in_size_mode(window):
    assert "disabled" in window.size_entry.state()
    window.mode.set("size")
    window._refresh()
    assert "disabled" not in window.size_entry.state()
    assert "disabled" in window.level_combo.state()


# --- What it hands to the converter ------------------------------------------

def test_the_dialog_and_the_cli_agree_on_the_preset(tmp_path, detailed_video):
    """The dialog serialises a one-off preset and a fresh process parses it.
    A round trip that loses a field would compress with different settings
    than the ones on screen, silently."""
    from fileconverter.compress import build_preset
    from fileconverter.presets import ConversionPreset

    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    preset = build_preset(level="strong", target_mb=0.5, max_height=360,
                          input_path=str(src))
    parsed = ConversionPreset.from_dict(json.loads(json.dumps(preset.to_dict())))

    assert parsed.output_type == preset.output_type
    assert parsed.settings == preset.settings


def test_preset_json_actually_converts(tmp_path, detailed_video):
    """End to end through the real CLI entry point, the way the dialog calls
    it — a flag that only works in-process would be no use to it."""
    from fileconverter.compress import build_preset

    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    preset = build_preset(level="strong", target_mb=0.4, input_path=str(src))

    env = dict(os.environ, PYTHONPATH=os.getcwd())
    result = subprocess.run(
        [sys.executable, "-m", "fileconverter",
         "--preset-json", json.dumps(preset.to_dict()), str(src)],
        capture_output=True, text=True, env=env, timeout=300)

    assert result.returncode == 0, result.stderr
    made = [f for f in os.listdir(tmp_path) if f != "clip.mkv"]
    assert made, result.stdout + result.stderr
    assert made[0].endswith(".mkv")


def test_a_malformed_preset_json_is_refused_with_a_message(tmp_path, detailed_video):
    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    result = subprocess.run(
        [sys.executable, "-m", "fileconverter",
         "--preset-json", "{not json", str(src)],
        capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode != 0
    assert "preset-json" in result.stderr
