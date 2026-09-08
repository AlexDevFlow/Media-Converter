"""The Rotate / Scale preset families, and the scale-to-height they need.

The rotation tests decode the output and look for the marker rather than
inspecting the ffmpeg filter string: a preset named "Rotate left" that emits a
perfectly well-formed clockwise filter is exactly the failure worth catching,
and the Windows version ships that bug for its image presets today.
"""

from __future__ import annotations

import pytest

import fcutil
from fileconverter.config import load_settings
from fileconverter.jobs.factory import create_job
from fileconverter.presets import ConversionPreset

pytestmark = pytest.mark.skipif(
    not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE),
    reason="ffmpeg + ffprobe required",
)

# Family → members, mirroring the grouping the Windows version ships.
ROTATE_MEMBERS = ["To Mkv", "To Mp4", "To Mp4 (low quality)", "To Webm",
                  "To Ogv", "To Avi", "To Png", "To Webp", "To Jpg"]
SCALE_MEMBERS = ["To Mkv", "To Mp4", "To Webm", "To Ogv", "To Avi",
                 "To Png", "To Webp", "To Jpg"]
HEIGHT_MEMBERS = ["To Mkv", "To Mp4", "To Webm", "To Ogv", "To Avi"]

FAMILIES = {
    "Rotate left": ROTATE_MEMBERS,
    "Rotate right": ROTATE_MEMBERS,
    "Scale 25%": SCALE_MEMBERS,
    "Scale 75%": SCALE_MEMBERS,
    "Scale 720p": HEIGHT_MEMBERS,
    "Scale 1080p": HEIGHT_MEMBERS,
}


def _shipped(name):
    for p in load_settings().presets:
        if p.name == name:
            return p
    raise AssertionError(f"preset not found: {name}")


def _run(work_dir, name, src):
    preset = _shipped(name)
    job = fcutil.run_conversion(
        work_dir, src, preset.output_type,
        settings=preset.settings, input_types=preset.input_types,
    )
    return fcutil.assert_done(job)


# --- The families exist and are shaped right --------------------------------

@pytest.mark.parametrize("family,members", FAMILIES.items())
def test_family_is_complete(family, members):
    names = {p.name for p in load_settings().presets}
    missing = [m for m in members if f"{family}/{m}" not in names]
    assert not missing, f"{family} is missing: {missing}"


@pytest.mark.parametrize("family,members", FAMILIES.items())
def test_family_members_are_submenu_entries(family, members):
    for m in members:
        p = _shipped(f"{family}/{m}")
        assert p.folder_path == [family]
        assert p.short_name == m


def test_families_inherit_the_input_types_of_their_base_preset():
    """A family member that quietly accepts fewer types than its base would
    vanish from the context menu for those files."""
    for family, members in FAMILIES.items():
        for m in members:
            if m not in {p.name for p in load_settings().presets}:
                continue
            base, derived = _shipped(m), _shipped(f"{family}/{m}")
            assert set(derived.input_types) == set(base.input_types), (
                f"{family}/{m} accepts different inputs from {m}"
            )


# --- Rotation direction, measured -------------------------------------------

def test_the_marker_starts_top_left(marked_image, marked_video):
    """Guards the fixtures themselves: every rotation assertion below is
    meaningless if the marker isn't where we think it starts."""
    assert fcutil.marker_corner(marked_image) == "TL"
    assert fcutil.marker_corner(marked_video) == "TL"


@pytest.mark.parametrize("out_type", ["Png", "Webp", "Jpg"])
def test_rotate_left_turns_images_left(tmp_path, marked_image, out_type):
    """Top-left ends up bottom-left when the picture turns counter-clockwise."""
    job = _run(tmp_path / f"l{out_type}", f"Rotate left/To {out_type}", marked_image)
    assert fcutil.marker_corner(job.output_path) == "BL"


@pytest.mark.parametrize("out_type", ["Png", "Webp", "Jpg"])
def test_rotate_right_turns_images_right(tmp_path, marked_image, out_type):
    job = _run(tmp_path / f"r{out_type}", f"Rotate right/To {out_type}", marked_image)
    assert fcutil.marker_corner(job.output_path) == "TR"


def test_rotate_left_turns_video_left(tmp_path, marked_video):
    job = _run(tmp_path / "lmp4", "Rotate left/To Mp4", marked_video)
    assert fcutil.marker_corner(job.output_path) == "BL"


def test_rotate_right_turns_video_right(tmp_path, marked_video):
    job = _run(tmp_path / "rmp4", "Rotate right/To Mp4", marked_video)
    assert fcutil.marker_corner(job.output_path) == "TR"


def test_images_and_video_rotate_the_same_way(tmp_path, marked_image, marked_video):
    """The bug this whole family is built around: upstream's "Rotate left"
    turns its videos left and its images right, from the same field."""
    img = _run(tmp_path / "ci", "Rotate left/To Png", marked_image)
    vid = _run(tmp_path / "cv", "Rotate left/To Mp4", marked_video)
    assert fcutil.marker_corner(img.output_path) == fcutil.marker_corner(vid.output_path)


def test_rotation_swaps_the_dimensions(tmp_path, marked_image):
    job = _run(tmp_path / "dims", "Rotate left/To Png", marked_image)
    assert fcutil.image_dims(marked_image) == (100, 60)
    assert fcutil.image_dims(job.output_path) == (60, 100)


# --- Scale by ratio ---------------------------------------------------------

@pytest.mark.parametrize("family,factor", [("Scale 25%", 0.25), ("Scale 75%", 0.75)])
def test_scale_family_resizes_images(tmp_path, marked_image, family, factor):
    job = _run(tmp_path / family, f"{family}/To Png", marked_image)
    w, h = fcutil.image_dims(job.output_path)
    assert (w, h) == (round(100 * factor), round(60 * factor))


@pytest.mark.parametrize("family,factor", [("Scale 25%", 0.25), ("Scale 75%", 0.75)])
def test_scale_family_resizes_video(tmp_path, marked_video, family, factor):
    job = _run(tmp_path / family, f"{family}/To Mp4", marked_video)
    w, h = fcutil.video_dims(job.output_path)
    # Encoders need even dimensions, so allow the rounding the filter does.
    assert abs(w - 640 * factor) <= 2
    assert abs(h - 360 * factor) <= 2


def test_scaling_does_not_rotate(tmp_path, marked_video):
    """v2.1 upstream fixed "video rotated when using the scale 25%/75%
    presets" — the two settings share a filter chain, so they can interfere."""
    job = _run(tmp_path / "sr", "Scale 25%/To Mp4", marked_video)
    assert fcutil.marker_corner(job.output_path) == "TL"


# --- Scale to an absolute height --------------------------------------------

def _dims_for(preset_name, src):
    preset = _shipped(preset_name)
    job = create_job(preset, src)
    return job._scale_to_height()


def test_scale_to_height_computes_even_dimensions(tall_video):
    assert _dims_for("Scale 720p/To Mp4", tall_video) == (960, 720)


def test_scale_to_height_keeps_the_aspect_ratio(tmp_path, tall_video):
    """A fixed scale=1280:720 would stretch this 4:3 source to 16:9."""
    job = _run(tmp_path / "ar", "Scale 720p/To Mp4", tall_video)
    w, h = fcutil.video_dims(job.output_path)
    assert h == 720
    assert w / h == pytest.approx(1920 / 1440, rel=0.02)


def test_scale_1080p_downscales_a_larger_source(tmp_path, tall_video):
    job = _run(tmp_path / "1080", "Scale 1080p/To Mp4", tall_video)
    w, h = fcutil.video_dims(job.output_path)
    assert h == 1080
    assert w / h == pytest.approx(1920 / 1440, rel=0.02)


def test_scale_to_height_never_upscales(tmp_path, marked_video):
    """640x360 asked to become 720p must stay 640x360, not blow up to 1280x720
    and invent detail that costs bitrate and buys nothing."""
    assert _dims_for("Scale 720p/To Mp4", marked_video) is None
    job = _run(tmp_path / "noup", "Scale 720p/To Mp4", marked_video)
    assert fcutil.video_dims(job.output_path) == (640, 360)


def test_scale_to_height_ignores_an_unreadable_input(tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    preset = _shipped("Scale 720p/To Mp4")
    assert create_job(preset, str(junk))._scale_to_height() is None


@pytest.mark.parametrize("bad", [0, -720, "tall"])
def test_scale_to_height_off_or_hostile_is_inert(tall_video, bad):
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              settings={"video_scale_to_height": bad})
    assert create_job(preset, tall_video)._scale_to_height() is None


def test_absolute_height_wins_over_the_ratio(tall_video):
    """Both set means the preset named 720p must still produce 720p, rather
    than 720p times the ratio."""
    preset = ConversionPreset(
        name="X", output_type="mp4", input_types=["mp4"],
        settings={"video_scale_to_height": 720, "video_scale": 0.5},
    )
    assert create_job(preset, tall_video)._scale_to_height() == (960, 720)


def test_scale_720p_shrinks_a_real_file(tmp_path, tall_video):
    """The point of the preset, end to end: 1440p in, 720p out, smaller file."""
    import os
    job = _run(tmp_path / "real", "Scale 720p/To Mp4", tall_video)
    assert fcutil.video_dims(job.output_path)[1] == 720
    assert os.path.getsize(job.output_path) < os.path.getsize(tall_video)
