"""The Compress family, and the "same as input" output type it needs.

Compressing means handing back a smaller file *of the kind you already had*.
A preset that answered .mp4 for the .mkv you right-clicked would be a
conversion wearing a compression label, so the interesting assertions here are
about the extension as much as the size.
"""

from __future__ import annotations

import os
import shutil

import pytest

import fcutil
from fileconverter.config import load_settings
from fileconverter.jobs.factory import create_job
from fileconverter.presets import SAME_AS_INPUT, ConversionPreset

LEVELS = ["Light", "Balanced", "Strong"]


def _presets():
    return {p.name: p for p in load_settings().presets}


# --- The output type ---------------------------------------------------------

@pytest.mark.parametrize("path,expected", [
    ("/x/clip.mkv", "mkv"),
    ("/x/clip.MKV", "mkv"),          # case is not a different format
    ("/x/photo.jpeg", "jpg"),        # alias: no _build_jpeg exists
    ("/x/photo.tif", "tiff"),
    ("/x/clip.m4v", "mp4"),
    ("/x/song.oga", "ogg"),
    ("/x/a.b.c.png", "png"),         # dots in the name are not extensions
])
def test_same_as_input_resolves_to_the_inputs_own_format(path, expected):
    p = ConversionPreset(name="C", output_type=SAME_AS_INPUT)
    assert p.resolved_output_type(path) == expected


def test_an_ordinary_preset_ignores_the_input(): 
    p = ConversionPreset(name="C", output_type="mp4")
    assert p.resolved_output_type("/x/clip.mkv") == "mp4"


def test_the_job_resolves_once_and_agrees_with_itself(tmp_path, sample_video):
    """The output path, the backend and the encoder arguments must all be
    built for the same format — the bug this guards is each of them asking the
    preset again and one of them getting a different answer."""
    src = tmp_path / "clip.mkv"
    shutil.copy(sample_video, src)
    preset = ConversionPreset(name="Compress/X", output_type=SAME_AS_INPUT,
                              input_types=["mkv"], output_template="(p)(f)")
    job = create_job(preset, str(src))
    assert job.output_type == "mkv"
    job.prepare()
    assert job.output_path.endswith(".mkv")


# --- The shipped presets -----------------------------------------------------

def test_the_family_ships_all_three_levels():
    names = _presets()
    for level in LEVELS:
        assert f"Compress/{level}" in names


def test_every_level_keeps_the_format():
    p = _presets()
    for level in LEVELS:
        assert p[f"Compress/{level}"].output_type == SAME_AS_INPUT


def test_the_levels_are_ordered_on_every_medium():
    """Strong must not be gentler than Light on any knob, or the names lie."""
    p = _presets()
    got = [p[f"Compress/{l}"] for l in LEVELS]
    # video_quality is a quality, so it descends as compression gets stronger
    vq = [g.get_setting_int("video_quality") for g in got]
    iq = [g.get_setting_int("image_quality") for g in got]
    ab = [g.get_setting_int("audio_bitrate") for g in got]
    assert vq == sorted(vq, reverse=True), vq
    assert iq == sorted(iq, reverse=True), iq
    assert ab == sorted(ab, reverse=True), ab


def test_no_lossless_or_uncompressed_format_is_offered():
    """Re-encoding PCM as PCM saves nothing and would leave the user waiting
    for a copy of their file."""
    pointless = {"wav", "aiff", "aif", "flac", "bmp", "tga", "ape", "dsf", "dff"}
    for level in LEVELS:
        offered = set(_presets()[f"Compress/{level}"].input_types)
        assert not (offered & pointless), offered & pointless


def test_everything_offered_is_something_we_can_also_write():
    """input_types drives the menu, so an extension we cannot write would show
    a Compress entry that fails the moment it is clicked."""
    from fileconverter.helpers import OUTPUT_TYPES

    writable = {t.lower() for t in OUTPUT_TYPES}
    for level in LEVELS:
        preset = _presets()[f"Compress/{level}"]
        for ext in preset.input_types:
            assert preset.resolved_output_type(f"x.{ext}") in writable, ext


# --- It actually makes files smaller ----------------------------------------

@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
@pytest.mark.parametrize("level", LEVELS)
def test_compressing_a_video_keeps_the_container_and_shrinks_it(
        tmp_path, level, heavy_video):
    src = tmp_path / "heavy.mkv"
    shutil.copy(heavy_video, src)
    job = create_job(_presets()[f"Compress/{level}"], str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)
    assert job.output_path.endswith(".mkv")
    assert os.path.getsize(job.output_path) < os.path.getsize(src)


@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_stronger_levels_produce_smaller_video(tmp_path, heavy_video):
    """Ordered settings are necessary but not sufficient — this is the claim
    the three names actually make to the user."""
    sizes = []
    for level in LEVELS:
        d = tmp_path / level
        d.mkdir()
        src = d / "heavy.mkv"
        shutil.copy(heavy_video, src)
        job = create_job(_presets()[f"Compress/{level}"], str(src))
        job.prepare()
        job.run()
        fcutil.assert_done(job)
        sizes.append(os.path.getsize(job.output_path))
    assert sizes == sorted(sizes, reverse=True), sizes


@pytest.mark.skipif(not fcutil.HAS_IMAGEMAGICK, reason="imagemagick required")
@pytest.mark.parametrize("level", LEVELS)
def test_compressing_an_image_keeps_the_format_and_shrinks_it(
        tmp_path, level, heavy_image):
    src = tmp_path / "photo.jpg"
    shutil.copy(heavy_image, src)
    job = create_job(_presets()[f"Compress/{level}"], str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)
    assert job.output_path.endswith(".jpg")
    assert os.path.getsize(job.output_path) < os.path.getsize(src)


@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_compressing_audio_lowers_the_bitrate(tmp_path, noisy_audio):
    """A sine wave is the wrong fixture here: VBR encodes a pure tone to
    almost nothing at any quality target, so all three levels would come out
    the same size and the test would prove nothing."""
    sizes = []
    for level in LEVELS:
        d = tmp_path / level
        d.mkdir()
        src = d / "noise.mp3"
        shutil.copy(noisy_audio, src)
        job = create_job(_presets()[f"Compress/{level}"], str(src))
        job.prepare()
        job.run()
        fcutil.assert_done(job)
        assert job.output_path.endswith(".mp3")
        sizes.append(os.path.getsize(job.output_path))

    assert sizes[0] < os.path.getsize(noisy_audio)
    assert sizes == sorted(sizes, reverse=True), sizes
