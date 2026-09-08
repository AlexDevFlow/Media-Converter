"""Tempo / pitch presets, and the custom-command splitting they depend on.

The integration tests here measure the produced audio rather than the ffmpeg
command line: tempo means "the file got longer and still sounds the same", and
pitch means "the note moved and the file is the same length". Asserting on
argument lists would pass with the two wired up backwards.
"""

from __future__ import annotations

import pytest

import fcutil
from fileconverter.config import load_settings
from fileconverter.jobs.ffmpeg import (
    _atempo_chain,
    _split_custom_command,
    probe_sample_rate,
)
from fileconverter.jobs.factory import create_job
from fileconverter.presets import ConversionPreset

pytestmark = pytest.mark.skipif(
    not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
    reason="ffmpeg + ffprobe required",
)

SEMITONE = 2 ** (1 / 12)


def _preset(**settings):
    return ConversionPreset(
        name="T", output_type="mp3", input_types=["wav"], settings=settings
    )


def _filters(**settings):
    job = create_job(_preset(**settings), "/nonexistent/x.wav")
    return job._audio_filters()


# --- _split_custom_command -------------------------------------------------

def test_quoted_filter_argument_survives_splitting():
    """The upstream presets write -filter:a "atempo=0.75". A whitespace split
    keeps the quotes in the token and ffmpeg rejects the filterchain."""
    assert _split_custom_command('-b:a 192k -filter:a "atempo=0.75"') == [
        "-b:a", "192k", "-filter:a", "atempo=0.75",
    ]


def test_quoted_value_with_spaces_stays_one_argument():
    assert _split_custom_command('-metadata title="two words"') == [
        "-metadata", "title=two words",
    ]


def test_single_quotes_and_runs_of_spaces():
    assert _split_custom_command("-vf  'scale=1280:720,format=yuv420p'") == [
        "-vf", "scale=1280:720,format=yuv420p",
    ]


def test_unbalanced_quote_does_not_raise():
    """A typo in a config field must not take the batch down with a ValueError."""
    assert _split_custom_command('-filter:a "atempo=0.75') == [
        "-filter:a", '"atempo=0.75',
    ]


@pytest.mark.parametrize("value", ["", None, 42, [], {}])
def test_non_string_or_empty_custom_command(value):
    assert _split_custom_command(value) == []


def test_custom_command_reaches_the_argument_list(tmp_path, sample_tone_48k):
    """End to end: a quoted custom command must produce a working conversion."""
    job = fcutil.run_conversion(
        tmp_path / "cc", sample_tone_48k, "mp3",
        settings={
            "enable_ffmpeg_custom_command": True,
            "ffmpeg_custom_command": '-b:a 192k -filter:a "atempo=2.0"',
        },
    )
    fcutil.assert_done(job)
    assert fcutil.duration(job.output_path) == pytest.approx(2.0, abs=0.15)


# --- _atempo_chain ---------------------------------------------------------

@pytest.mark.parametrize("factor", [0.75, 1.25, 0.5, 2.0, 0.25, 4.0, 0.1, 10.0, 8.0])
def test_atempo_chain_multiplies_back_to_the_factor(factor):
    chain = _atempo_chain(factor)
    product = 1.0
    for step in chain:
        product *= float(step.split("=")[1])
    assert product == pytest.approx(factor, rel=1e-4)


@pytest.mark.parametrize("factor", [0.1, 0.25, 0.4, 3.0, 4.0, 10.0, 100.0])
def test_atempo_chain_steps_stay_within_the_portable_range(factor):
    """atempo's range is [0.5, 2.0] on the ffmpeg versions our Linux users have;
    newer builds allow more, but shipping steps outside it would break there."""
    for step in _atempo_chain(factor):
        assert 0.5 <= float(step.split("=")[1]) <= 2.0


def test_atempo_chain_is_empty_for_no_change():
    assert _atempo_chain(1.0) == []


@pytest.mark.parametrize("factor", [0.0, -1.0])
def test_atempo_chain_rejects_impossible_factors(factor):
    assert _atempo_chain(factor) == []


# --- _audio_filters --------------------------------------------------------

def test_no_settings_means_no_filter():
    assert _filters() == []
    assert _filters(audio_tempo=1.0, audio_pitch_semitones=0) == []


def test_tempo_only_does_not_touch_the_sample_rate():
    chain = _filters(audio_tempo=0.75)
    assert chain == ["atempo=0.750000"]
    assert not any("asetrate" in c for c in chain)


def test_pitch_uses_asetrate_and_compensates_the_speed():
    chain = _filters(audio_pitch_semitones=1)
    assert any(c.startswith("asetrate=") for c in chain)
    assert any(c.startswith("aresample=") for c in chain)
    tempo = 1.0
    for c in chain:
        if c.startswith("atempo="):
            tempo *= float(c.split("=")[1])
    assert tempo == pytest.approx(1 / SEMITONE, rel=1e-4)


def test_tempo_and_pitch_combine_into_one_chain():
    chain = _filters(audio_pitch_semitones=1, audio_tempo=0.5)
    tempo = 1.0
    for c in chain:
        if c.startswith("atempo="):
            tempo *= float(c.split("=")[1])
    assert tempo == pytest.approx(0.5 / SEMITONE, rel=1e-4)


@pytest.mark.parametrize("bad", [0, -1, 1000, "abc"])
def test_hostile_tempo_falls_back_to_no_change(bad):
    """A hand-edited config must not produce a filter ffmpeg rejects."""
    try:
        chain = _filters(audio_tempo=bad)
    except (TypeError, ValueError):
        pytest.fail(f"audio_tempo={bad!r} raised instead of being ignored")
    assert all("atempo" not in c for c in chain)


@pytest.mark.parametrize("bad", [999, -999])
def test_absurd_pitch_is_ignored(bad):
    assert _filters(audio_pitch_semitones=bad) == []


# --- probe_sample_rate -----------------------------------------------------

def test_probe_reads_the_real_rate(sample_tone_48k):
    assert probe_sample_rate(sample_tone_48k) == 48000


def test_probe_returns_none_for_a_non_media_file(tmp_path):
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"not audio at all")
    assert probe_sample_rate(str(junk)) is None


# --- The shipped presets, measured ------------------------------------------

def _shipped(name):
    for p in load_settings().presets:
        if p.name == name:
            return p
    raise AssertionError(f"preset not found: {name}")


@pytest.mark.parametrize("name", [
    "Tempo - Pitch/To Mp3 (25% slower)",
    "Tempo - Pitch/To Mp3 (25% faster)",
    "Tempo - Pitch/To Mp3 (pitched -1st)",
    "Tempo - Pitch/To Mp3 (pitched +1st)",
])
def test_tempo_pitch_presets_are_shipped(name):
    preset = _shipped(name)
    assert preset.output_type == "mp3"
    assert preset.folder_path == ["Tempo - Pitch"], "must appear as a submenu"
    assert "wav" in preset.input_types


def _run_shipped(work_dir, name, src):
    preset = _shipped(name)
    job = fcutil.run_conversion(
        work_dir, src, preset.output_type,
        settings=preset.settings, input_types=preset.input_types,
    )
    return fcutil.assert_done(job)


def test_slower_preset_lengthens_without_moving_the_pitch(tmp_path, sample_tone_48k):
    job = _run_shipped(tmp_path / "slow", "Tempo - Pitch/To Mp3 (25% slower)",
                       sample_tone_48k)
    assert fcutil.duration(job.output_path) == pytest.approx(4 / 0.75, abs=0.15)
    assert fcutil.dominant_frequency(job.output_path) == pytest.approx(440, abs=6)


def test_faster_preset_shortens_without_moving_the_pitch(tmp_path, sample_tone_48k):
    job = _run_shipped(tmp_path / "fast", "Tempo - Pitch/To Mp3 (25% faster)",
                       sample_tone_48k)
    assert fcutil.duration(job.output_path) == pytest.approx(4 / 1.25, abs=0.15)
    assert fcutil.dominant_frequency(job.output_path) == pytest.approx(440, abs=6)


def test_pitched_up_preset_raises_a_semitone_and_keeps_the_length(
        tmp_path, sample_tone_48k):
    job = _run_shipped(tmp_path / "up", "Tempo - Pitch/To Mp3 (pitched +1st)",
                       sample_tone_48k)
    assert fcutil.duration(job.output_path) == pytest.approx(4.0, abs=0.15)
    assert fcutil.dominant_frequency(job.output_path) == pytest.approx(
        440 * SEMITONE, abs=6)


def test_pitched_down_preset_lowers_a_semitone_and_keeps_the_length(
        tmp_path, sample_tone_48k):
    job = _run_shipped(tmp_path / "down", "Tempo - Pitch/To Mp3 (pitched -1st)",
                       sample_tone_48k)
    assert fcutil.duration(job.output_path) == pytest.approx(4.0, abs=0.15)
    assert fcutil.dominant_frequency(job.output_path) == pytest.approx(
        440 / SEMITONE, abs=6)


def test_pitch_is_measured_against_a_48k_source_not_a_44k_assumption(
        tmp_path, sample_tone_48k):
    """Guards the reason probe_sample_rate exists: hardcoding 44100 here would
    shift a 48 kHz file down by ~0.5 semitones instead of up by one."""
    assert fcutil.sample_rate(sample_tone_48k) == 48000
    job = _run_shipped(tmp_path / "48k", "Tempo - Pitch/To Mp3 (pitched +1st)",
                       sample_tone_48k)
    measured = fcutil.dominant_frequency(job.output_path)
    assert measured > 460, f"pitch did not rise a semitone: {measured} Hz"


# --- Extremes and other formats ---------------------------------------------

@pytest.mark.parametrize("tempo,expected", [(0.25, 16.0), (4.0, 1.0)])
def test_extreme_tempo_needs_a_chain_and_still_converts(
        tmp_path, sample_tone_48k, tempo, expected):
    """Values outside atempo's own range only work if the chain decomposes them."""
    job = fcutil.run_conversion(
        tmp_path / f"x{tempo}", sample_tone_48k, "mp3",
        settings={"audio_tempo": tempo},
    )
    fcutil.assert_done(job)
    assert fcutil.duration(job.output_path) == pytest.approx(expected, rel=0.05)


@pytest.mark.parametrize("out_type", ["flac", "wav", "aac", "opus", "m4a", "aiff"])
def test_tempo_applies_across_the_audio_formats(tmp_path, sample_tone_48k, out_type):
    """Every audio builder must honour the setting, not just mp3."""
    job = fcutil.run_conversion(
        tmp_path / out_type, sample_tone_48k, out_type,
        settings={"audio_tempo": 2.0},
    )
    fcutil.assert_done(job)
    assert fcutil.duration(job.output_path) == pytest.approx(2.0, abs=0.2)


def test_untouched_audio_conversion_keeps_its_length(tmp_path, sample_tone_48k):
    """The filter must be absent, not merely neutral, when nothing asked for it."""
    job = fcutil.run_conversion(tmp_path / "plain", sample_tone_48k, "mp3")
    fcutil.assert_done(job)
    assert fcutil.duration(job.output_path) == pytest.approx(4.0, abs=0.15)
    assert fcutil.dominant_frequency(job.output_path) == pytest.approx(440, abs=6)
