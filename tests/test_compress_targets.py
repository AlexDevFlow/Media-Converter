"""The arithmetic behind "compress this to about N megabytes".

Kept away from the dialogs deliberately: a size budget that is quietly wrong
produces a file of the wrong size and nothing else — no exception, no log line,
just a number the user was promised and did not get.
"""

from __future__ import annotations

import pytest

import fcutil
from fileconverter.compress import (
    MIN_VIDEO_KBPS, bitrate_for_target_size, build_preset, check_target_is_smaller,
    estimated_size_mb, plan_for_target_size, suggested_max_height,
)
from fileconverter.presets import SAME_AS_INPUT


# --- The budget --------------------------------------------------------------

def test_the_estimate_is_the_inverse_of_the_budget():
    """Round-trip: what we tell the user they will get has to be what the
    bitrate we chose actually spends."""
    for duration, target in [(60, 25), (180, 50), (12.5, 3)]:
        kbps = bitrate_for_target_size(duration, target, 128)
        assert estimated_size_mb(duration, kbps, 128) == pytest.approx(target, rel=0.02)


def test_megabytes_mean_what_the_upload_limit_means():
    """1 MB = 1,000,000 bytes. Using MiB would aim 5% high and overshoot the
    very limit being targeted."""
    kbps = bitrate_for_target_size(100.0, 10.0, 0)
    assert kbps == pytest.approx(10.0 * 8_000_000 / 100.0 / 1000, rel=0.03)


def test_a_longer_file_gets_a_lower_bitrate_for_the_same_target():
    assert (bitrate_for_target_size(600, 25, 128)
            < bitrate_for_target_size(60, 25, 128))


@pytest.mark.parametrize("duration,target", [(0, 25), (-1, 25), (60, 0), (60, -5)])
def test_impossible_inputs_are_refused_with_a_message(duration, target):
    with pytest.raises(ValueError) as e:
        bitrate_for_target_size(duration, target)
    assert str(e.value)


def test_the_video_bitrate_has_a_floor():
    """Asking for 3 MB of a two-hour film cannot be met. Aim as close as the
    encoder will go rather than emit a bitrate it refuses outright."""
    assert bitrate_for_target_size(7200, 3, 128) == MIN_VIDEO_KBPS


# --- Splitting the budget with the audio -------------------------------------

def test_audio_steps_down_when_it_will_not_fit():
    """128 kbps over 20s is 320 KB, so a 300 KB target is spent before a single
    frame is encoded — the output lands 60% over while the caller is promised
    it will not."""
    plan = plan_for_target_size(20, 0.3, preferred_audio_kbps=128)
    assert plan.audio_kbps < 128
    assert plan.video_kbps >= MIN_VIDEO_KBPS


def test_audio_is_left_alone_when_there_is_room():
    plan = plan_for_target_size(60, 25, preferred_audio_kbps=128)
    assert plan.audio_kbps == 128


def test_a_target_nothing_can_reach_is_flagged_rather_than_promised():
    plan = plan_for_target_size(7200, 1, preferred_audio_kbps=128)
    assert plan.feasible is False


def test_the_plan_spends_the_budget_it_was_given():
    plan = plan_for_target_size(120, 20, preferred_audio_kbps=128)
    total = estimated_size_mb(120, plan.video_kbps, plan.audio_kbps)
    assert total == pytest.approx(20, rel=0.02)


# --- The resolution advice ---------------------------------------------------

def test_a_comfortable_budget_suggests_no_change():
    """The bug this guards: a loop that only asks whether a height fits, never
    whether it beats doing nothing, downscales 720p that was already fine."""
    assert suggested_max_height(3138, 1280, 720, 30) == 0


def test_a_tight_budget_suggests_something_the_bitrate_can_carry():
    assert suggested_max_height(148, 1280, 720, 30) in (240, 360)


def test_the_suggestion_is_a_height_people_recognise():
    """"Try 431p" is not advice anyone can act on."""
    for kbps in (100, 300, 800, 1500, 4000):
        h = suggested_max_height(kbps, 1920, 1080, 30)
        assert h in (0, 1080, 720, 480, 360, 240), (kbps, h)


def test_doubling_the_frame_rate_halves_what_a_bitrate_can_carry():
    at30 = suggested_max_height(1178, 1920, 1080, 30)
    at60 = suggested_max_height(1178, 1920, 1080, 60)
    assert at60 < at30 or at30 == 0


def test_an_unreadable_source_gets_no_advice():
    assert suggested_max_height(1000, 0, 0, 30) == 0


# --- The preset it produces --------------------------------------------------

def test_a_custom_compression_keeps_the_format():
    p = build_preset(level="balanced", duration_s=60, input_path="/x/a.mkv")
    assert p.output_type == SAME_AS_INPUT


def test_a_quality_only_compression_sets_no_bitrate():
    """Without a target size the encoder should stay on CRF, where it picks
    the bitrate the content needs."""
    p = build_preset(level="strong", input_path="/x/a.mkv")
    assert "video_bitrate" not in p.settings


def test_a_target_size_becomes_a_bitrate_and_matching_audio():
    p = build_preset(level="balanced", target_mb=25, duration_s=60,
                     input_path="/x/a.mkv")
    plan = plan_for_target_size(60, 25, 128)
    assert p.get_setting_int("video_bitrate") == plan.video_kbps
    assert p.get_setting_int("audio_bitrate") == plan.audio_kbps


def test_a_resolution_cap_is_carried_through():
    p = build_preset(level="light", max_height=720, input_path="/x/a.mkv")
    assert p.get_setting_int("video_scale_to_height") == 720


def test_the_levels_stay_in_step_with_the_shipped_family():
    """The dialog opens on the same footing as the menu entries; if the two
    drifted apart, "Balanced" would mean two different things."""
    from fileconverter.config import load_settings

    shipped = {p.name: p for p in load_settings().presets}
    for level in ("light", "balanced", "strong"):
        menu = shipped[f"Compress/{level.capitalize()}"]
        custom = build_preset(level=level, input_path="/x/a.mkv")
        assert custom.get_setting_int("video_quality") == menu.get_setting_int("video_quality")
        assert custom.get_setting_int("image_quality") == menu.get_setting_int("image_quality")
        assert custom.get_setting_int("audio_bitrate") == menu.get_setting_int("audio_bitrate")


def test_an_unknown_level_is_refused():
    with pytest.raises(ValueError):
        build_preset(level="extreme", input_path="/x/a.mkv")


def test_a_target_bigger_than_the_file_is_refused(tmp_path):
    """x264's two-pass rate control aborts with "2pass curve failed to
    converge" when asked for more bits than the content can absorb. The user
    should see "it is already smaller than that" instead."""
    f = tmp_path / "small.mkv"
    f.write_bytes(b"x" * 500_000)
    with pytest.raises(ValueError) as e:
        check_target_is_smaller(str(f), 5.0)
    assert "0.5" in str(e.value)


def test_a_target_smaller_than_the_file_is_allowed(tmp_path):
    f = tmp_path / "big.mkv"
    f.write_bytes(b"x" * 5_000_000)
    check_target_is_smaller(str(f), 1.0)


# --- End to end --------------------------------------------------------------

@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_a_target_size_is_actually_hit(tmp_path, detailed_video):
    """The whole point of the two-pass path. A single pass at -b:v lands
    wherever it lands; this asserts the promise the dialog makes."""
    import os
    import shutil

    from fileconverter.jobs.factory import create_job

    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    target = 0.5

    preset = build_preset(level="balanced", target_mb=target, input_path=str(src))
    job = create_job(preset, str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)

    got_mb = os.path.getsize(job.output_path) / 1e6
    assert got_mb == pytest.approx(target, rel=0.25), f"{got_mb:.2f} MB"


@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_the_two_pass_log_files_are_cleaned_up(tmp_path, detailed_video):
    """x264 writes "<name>-0.log" and "<name>-0.log.mbtree" next to the output,
    and leaving them there litters the user's folder with dotfiles they did
    not ask for."""
    import os
    import shutil

    from fileconverter.jobs.factory import create_job

    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    preset = build_preset(level="balanced", target_mb=0.5, input_path=str(src))
    job = create_job(preset, str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)

    leftovers = [f for f in os.listdir(tmp_path) if ".log" in f]
    assert leftovers == [], leftovers


@pytest.mark.skipif(not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
                    reason="ffmpeg + ffprobe required")
def test_a_quality_compression_still_runs_one_pass(tmp_path, detailed_video):
    """Two passes cost roughly twice the time, so they must not be paid for
    when no size was promised."""
    import shutil

    from fileconverter.jobs.factory import create_job

    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    job = create_job(build_preset(level="balanced", input_path=str(src)), str(src))
    job.prepare()
    assert len(job._passes) == 1


# --- A size target must only be offered where it can be kept -----------------

@pytest.mark.parametrize("name,ok", [
    ("a.mp4", True), ("a.mkv", True), ("a.mov", True),
    ("a.webm", False), ("a.avi", False), ("a.ogv", False),
    ("a.jpg", False), ("a.png", False), ("a.mp3", False),
])
def test_only_the_containers_that_honour_a_bitrate_offer_a_size(name, ok):
    """video_bitrate is read in exactly one builder, the H.264/H.265 one.
    Everything else encodes at its quality setting and ignores the number: a
    .webm asked for 0.5 MB came back at 4.88 MB, nearly ten times over, while
    the dialog was reporting the bitrate it thought it had asked for."""
    from fileconverter.compress import supports_target_size

    assert supports_target_size(name) is ok


def test_a_size_target_on_a_format_that_cannot_keep_it_is_refused(tmp_path):
    from fileconverter.compress import build_preset

    f = tmp_path / "clip.webm"
    f.write_bytes(b"x" * 5_000_000)
    with pytest.raises(ValueError) as e:
        build_preset(level="balanced", target_mb=1, duration_s=20,
                     input_path=str(f))
    assert "MP4" in str(e.value)


def test_an_image_is_not_given_a_meaningless_bitrate(tmp_path):
    """ffprobe reports 0.04 s for a JPEG, so the planner happily produced a
    bitrate from it — one the ImageMagick backend then ignored entirely."""
    from fileconverter.compress import build_preset

    f = tmp_path / "photo.jpg"
    f.write_bytes(b"x" * 5_000_000)
    with pytest.raises(ValueError):
        build_preset(level="balanced", target_mb=1, input_path=str(f))


def test_a_quality_compression_is_offered_for_every_format(tmp_path):
    """The restriction is on target sizes only — Compress/Light on a .webm is
    still perfectly meaningful."""
    from fileconverter.compress import build_preset

    for name in ("clip.webm", "photo.jpg", "song.mp3"):
        f = tmp_path / name
        f.write_bytes(b"x" * 1000)
        assert build_preset(level="light", input_path=str(f))


# --- Formats re-encoding cannot help ------------------------------------------

@pytest.mark.parametrize("name,ok", [
    ("a.mp4", True), ("a.mkv", True), ("a.webm", True), ("a.avi", True),
    ("a.jpg", True), ("a.png", True), ("a.mp3", True),
    ("a.ts", False), ("a.flv", False), ("a.wmv", False), ("a.m2ts", False),
])
def test_only_formats_with_a_real_builder_are_compressible(name, ok):
    """Without a builder, _build_arguments falls to a bare `-i input output`
    and every quality, bitrate and scale setting is dropped. The result is
    whatever ffmpeg's defaults produce — it can be larger than the input — and
    it is reported as a successful compression."""
    from fileconverter.compress import supports_compression

    assert supports_compression(name) is ok


def test_compressing_a_format_without_a_builder_is_refused(tmp_path):
    from fileconverter.compress import build_preset

    f = tmp_path / "clip.ts"
    f.write_bytes(b"x" * 1_000_000)
    with pytest.raises(ValueError) as e:
        build_preset(level="strong", input_path=str(f))
    assert "re-encoded" in str(e.value)


def test_the_builder_list_matches_the_dispatcher():
    """BUILT_OUTPUTS is a hand-kept list beside a chain of elifs. If a format
    gains a builder and is not added here, compression quietly refuses it; if
    one is removed, compression quietly ruins it."""
    import inspect
    import re

    from fileconverter.jobs.ffmpeg import BUILT_OUTPUTS, FFmpegJob

    src = inspect.getsource(FFmpegJob._build_arguments)
    dispatched = set(re.findall(r'out_type == "([a-z0-9]+)"', src))
    dispatched |= set(re.findall(r'out_type in \("([^)]+)"\)',
                                 src.replace('", "', '","'))[0].split('","')) \
        if 'out_type in (' in src else set()
    assert dispatched == BUILT_OUTPUTS, (
        f"only in dispatcher: {dispatched - BUILT_OUTPUTS}; "
        f"only in list: {BUILT_OUTPUTS - dispatched}")


def test_the_estimate_never_promises_a_size_it_will_miss_high():
    """The overhead allowance is what decides this. A percentage of the
    payload held at 25 MB and broke at 1 MB, where framing is a much larger
    share — the file came out over, which is the one direction the user asked
    it not to miss in."""
    from fileconverter.compress import estimated_size_mb

    for duration, target in [(20, 0.4), (60, 1.0), (60, 3.0), (60, 25.0),
                             (600, 100.0), (12, 0.8)]:
        plan = plan_for_target_size(duration, target, 128)
        if not plan.feasible:
            continue
        estimate = estimated_size_mb(duration, plan.video_kbps, plan.audio_kbps)
        assert estimate <= target * 1.001, (duration, target, estimate)


def test_a_target_nothing_can_reach_says_so_rather_than_missing_quietly():
    """The one case that still lands over is the one where video is pinned at
    the floor — and that is exactly what `feasible` is for."""
    plan = plan_for_target_size(20, 0.3, 128)
    assert plan.feasible is False
    assert plan.video_kbps == MIN_VIDEO_KBPS


def test_no_resolution_is_suggested_that_is_not_smaller_than_the_source():
    """"Drop this 180p clip to 240p" is advice that cannot be followed, and
    _scale_to_height would refuse to upscale anyway."""
    for width, height in [(320, 180), (426, 240), (160, 120)]:
        assert suggested_max_height(20, width, height, 30) == 0
