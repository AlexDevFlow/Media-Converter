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
def window(detailed_video, monkeypatch):
    from fileconverter import i18n
    from fileconverter.compress import probe_files
    from fileconverter.ui import compress_window_tk as mod

    i18n.init("en_US")

    # A modal waits for a click that is never coming, so the suite would hang
    # rather than fail. Record them instead — a test that trips one wants to
    # know it did.
    shown = []
    for name in ("showinfo", "showerror", "showwarning"):
        monkeypatch.setattr(mod.messagebox, name,
                            lambda *a, _n=name, **k: shown.append((_n, a)))

    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no display: {e}")
    root.withdraw()
    win = mod.CompressWindow(root, probe_files([detailed_video]))
    win.shown_dialogs = shown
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


def test_quality_mode_ignores_whatever_is_in_the_size_box(window):
    """The size box keeps its value while "by quality" is selected. Reading it
    anyway turned a quality compression into a 25 MB one — and on a file
    already smaller than that, into an error dialog instead of a conversion."""
    from fileconverter.ui import compress_window_tk as mod

    calls = []
    mod_spawn = mod.spawn_conversion
    try:
        mod.spawn_conversion = lambda presets, paths: calls.append(presets)
        window.mode.set("quality")
        window.target.set("25")
        window._refresh()
        window.root = type("X", (), {"destroy": lambda s: None})()
        window._on_go()
    finally:
        mod.spawn_conversion = mod_spawn

    assert calls, f"nothing was converted; dialogs shown: {window.shown_dialogs}"
    assert window.shown_dialogs == []
    for preset in calls[0]:
        assert "video_bitrate" not in preset.settings


# --- One process, not one per file -------------------------------------------

def test_a_batch_goes_to_a_single_converter_process(window, monkeypatch):
    """One Popen for the selection, not one per file.

    A process each puts a progress window per file on screen, and each one
    sizes its own thread pool from max_simultaneous_conversions — so ten files
    ran ten at a time no matter what that setting said.
    """
    from fileconverter.ui import compress_window_tk as mod

    calls = []
    monkeypatch.setattr(mod, "spawn_conversion",
                        lambda presets, paths: calls.append((presets, paths)))
    monkeypatch.setattr(window, "root", type("X", (), {"destroy": lambda s: None})())

    window.files = window.files * 5          # pretend five were selected
    window._on_go()

    assert len(calls) == 1
    presets, paths = calls[0]
    assert len(paths) == 5
    assert len(presets) == len(paths), "a preset per file, matched by position"


def test_a_size_target_gives_each_file_its_own_bitrate(window, monkeypatch):
    """The bitrate that lands a 30-second clip on 25 MB is not the one that
    lands a 10-minute clip there, so the presets must not be shared."""
    from fileconverter.ui import compress_window_tk as mod

    calls = []
    monkeypatch.setattr(mod, "spawn_conversion",
                        lambda presets, paths: calls.append((presets, paths)))
    monkeypatch.setattr(window, "root", type("X", (), {"destroy": lambda s: None})())

    short, long = dict(window.files[0]), dict(window.files[0])
    long["duration"] = short["duration"] * 10
    window.files = [short, long]
    window.mode.set("size")
    window.target.set("1")
    window._refresh()
    window._on_go()

    presets, _paths = calls[0]
    rates = [p.get_setting_int("video_bitrate") for p in presets]
    assert rates[0] > rates[1], rates


def test_the_cli_accepts_one_preset_per_file(tmp_path, detailed_video):
    """The other half of the same fix: a list of presets has to survive the
    trip through the command line and land on the right file."""
    from fileconverter.compress import build_preset

    a = tmp_path / "a.mkv"
    b = tmp_path / "b.mkv"
    shutil.copy(detailed_video, a)
    shutil.copy(detailed_video, b)

    presets = [build_preset(level="light", input_path=str(a)),
               build_preset(level="strong", input_path=str(b))]
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    result = subprocess.run(
        [sys.executable, "-m", "fileconverter", "--preset-json",
         json.dumps([p.to_dict() for p in presets]), str(a), str(b)],
        capture_output=True, text=True, env=env, timeout=300)

    assert result.returncode == 0, result.stderr
    made = sorted(f for f in os.listdir(tmp_path) if f not in ("a.mkv", "b.mkv"))
    assert len(made) == 2, made
    # Light on a, Strong on b — so a's output must be the bigger one.
    sizes = {f.split()[0]: os.path.getsize(tmp_path / f) for f in made}
    assert sizes["a"] > sizes["b"], sizes


def test_a_preset_list_of_the_wrong_length_is_refused(tmp_path, detailed_video):
    """Silently pairing two presets with three files would compress the third
    with whatever happened to be first."""
    from fileconverter.compress import build_preset

    a = tmp_path / "a.mkv"
    shutil.copy(detailed_video, a)
    presets = [build_preset(level="light", input_path=str(a))] * 2
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    result = subprocess.run(
        [sys.executable, "-m", "fileconverter", "--preset-json",
         json.dumps([p.to_dict() for p in presets]), str(a)],
        capture_output=True, text=True, env=env, timeout=60)

    assert result.returncode != 0
    assert "2" in result.stderr and "1" in result.stderr


@pytest.mark.parametrize("payload", ["null", '"a string"', "123", "[null]", "[1,2]"])
def test_a_malformed_preset_json_shape_is_a_message_not_a_traceback(
        payload, tmp_path, detailed_video):
    """from_dict indexes straight into the mapping, so a bare string or null
    came back as an AttributeError — a traceback from the block whose whole
    job is to print a sentence instead."""
    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    result = subprocess.run(
        [sys.executable, "-m", "fileconverter", "--preset-json", payload, str(src)],
        capture_output=True, text=True, env=env, timeout=60)

    assert result.returncode != 0
    assert "Traceback" not in result.stderr, result.stderr
    assert "--preset-json" in result.stderr
