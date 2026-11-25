"""conversion_niceness: yield CPU to the rest of the desktop while converting.

The interesting assertion is that a spawned tool really ends up at the nice
value asked for — reading it back from the OS, not from our own variable.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

import fcutil
from fileconverter import config
from fileconverter.jobs import proc


@pytest.fixture(autouse=True)
def _fresh_niceness_cache():
    proc.configured_niceness.cache_clear()
    yield
    proc.configured_niceness.cache_clear()


def _sleeper():
    """A child that lives long enough to be inspected."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _niceness_of(pid):
    return os.getpriority(os.PRIO_PROCESS, pid)


# --- The setting -----------------------------------------------------------

def test_default_is_no_change():
    assert config.Settings().conversion_niceness == 0


@pytest.mark.parametrize("value,expected", [
    (0, 0), (10, 10), (19, 19),
    (25, 19),        # clamped to the top of the nice range
    (-5, 0),         # negative needs root; a config asking for it must not
                     # make every conversion fail to launch
    ("ten", 0), (None, 0), ([], 0),
])
def test_setting_is_coerced_into_range(value, expected):
    s = config.Settings.from_dict({"conversion_niceness": value})
    assert s.conversion_niceness == expected


def test_setting_survives_a_round_trip():
    s = config.Settings.from_dict({"conversion_niceness": 12})
    assert config.Settings.from_dict(s.to_dict()).conversion_niceness == 12


def test_unreadable_settings_do_not_stop_a_conversion(monkeypatch):
    """Priority is a preference; failing to read it must not raise."""
    def boom():
        raise OSError("settings on fire")
    monkeypatch.setattr("fileconverter.config.load_settings", boom)
    proc.configured_niceness.cache_clear()
    assert proc.configured_niceness() == 0


# --- Actually applying it --------------------------------------------------

def test_lower_priority_is_a_no_op_when_unset(monkeypatch):
    monkeypatch.setattr(proc, "configured_niceness", lambda: 0)
    p = _sleeper()
    try:
        before = _niceness_of(p.pid)
        proc.lower_priority(p)
        assert _niceness_of(p.pid) == before
    finally:
        p.kill(); p.wait()


def test_lower_priority_actually_nices_the_process(monkeypatch):
    # Children start at the niceness of whatever ran the suite, which is not
    # always 0: an SSH session or a CI runner can itself be niced, and a
    # process may only ever be made nicer, never less.
    baseline = os.getpriority(os.PRIO_PROCESS, 0)
    if baseline >= 7:
        pytest.skip(f"the suite itself runs at niceness {baseline}")
    monkeypatch.setattr(proc, "configured_niceness", lambda: 7)
    p = _sleeper()
    try:
        assert _niceness_of(p.pid) == baseline
        proc.lower_priority(p)
        assert _niceness_of(p.pid) == 7
    finally:
        p.kill(); p.wait()


def test_lower_priority_survives_a_dead_process(monkeypatch):
    """The tool can exit between spawn and the setpriority call."""
    monkeypatch.setattr(proc, "configured_niceness", lambda: 5)
    p = _sleeper()
    p.kill(); p.wait()
    proc.lower_priority(p)          # must not raise


@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_a_niced_conversion_still_produces_the_same_output(
        tmp_path, monkeypatch, sample_audio):
    """Priority must change scheduling and nothing else."""
    monkeypatch.setattr(proc, "configured_niceness", lambda: 10)
    job = fcutil.run_conversion(tmp_path / "niced", sample_audio, "mp3")
    fcutil.assert_done(job)
    assert fcutil.duration(job.output_path) == pytest.approx(2.0, abs=0.2)
