"""The model behind "compress this to about N megabytes".

Kept out of the dialogs on purpose: the arithmetic is the part that can be
wrong in a way nobody notices until the file is the wrong size, and it is the
part worth testing without a display attached. The windows in fileconverter.ui
are meant to be a thin layer over this.
"""

from __future__ import annotations

import os
import shutil

from fileconverter.i18n import _
from fileconverter.jobs.ffmpeg import (
    BUILT_OUTPUTS, TARGET_SIZE_OUTPUTS, probe_duration,
)
from fileconverter.presets import SAME_AS_INPUT, ConversionPreset

# Quality levels, mirroring the shipped Compress family so the dialog opens on
# the same footing as the menu entries. (video_quality, image_quality, audio kbps)
LEVELS = {
    "light":    (27, 80, 160),
    "balanced": (23, 65, 128),
    "strong":   (19, 45, 96),
}

# Muxing overhead: container headers, an index, and per-packet framing.
#
# Modelled as a fixed cost per second, not as a percentage of the payload,
# because that is what it is: the framing is per packet, and the packet rate
# depends on the frame rate, not on how many bits each frame carries. The
# percentage model that was here first (2% of payload) held at 25 MB and fell
# apart at the small end — a 1 MB target measured 6.6% overhead and the file
# came out 4% over, which is precisely the direction the user asked it not to
# miss in.
#
# 12 kbps is measured 8.5 kbps for MP4 at 30 fps, rounded up: erring high
# costs a slightly smaller file, erring low breaks the promise.
_OVERHEAD_KBPS = 12

# Below this there is no picture left, only blocks. Asking for 3 MB of a
# two-hour film is a request that cannot be met; better to meet it as closely
# as possible than to emit a bitrate ffmpeg will refuse.
MIN_VIDEO_KBPS = 64


def bitrate_for_target_size(duration_s: float, target_mb: float,
                            audio_kbps: int = 128) -> int:
    """Video bitrate in kbps that lands a `duration_s` clip near `target_mb`.

    Megabytes as the user means them — 1 MB = 1,000,000 bytes, which is what
    the "25 MB limit" on the other end of an upload also means. Using MiB here
    would quietly aim 5% high and overshoot the very limit being targeted.
    """
    if duration_s <= 0:
        raise ValueError(_("The file's duration could not be read."))
    if target_mb <= 0:
        raise ValueError(_("Choose a target size larger than zero."))

    budget_kbps = target_mb * 8000 / duration_s - _OVERHEAD_KBPS
    return max(MIN_VIDEO_KBPS, int(budget_kbps - max(0, audio_kbps)))


# Audio rates to fall back through when the requested one does not fit in the
# budget. Below 48 kbps stereo AAC is worse than the picture it is starving.
_AUDIO_LADDER = (160, 128, 96, 64, 48)

# The most of a size budget audio may claim. Past this the result is a
# slideshow with excellent sound, which is not what "compress this video" means.
_MAX_AUDIO_SHARE = 0.15


# Standard heights to suggest scaling down to. Arbitrary numbers would be
# worse than useless — "try 431p" is not advice anyone can act on.
_HEIGHT_LADDER = (1080, 720, 480, 360, 240)

# Bits per pixel below which x264 at these presets stops being able to hold the
# bitrate it was given and overshoots. Calibrated against what 720p30 actually
# needs to stay watchable (~1.5 Mbps, which is 0.054); 0.04 is the point below
# which it visibly falls apart. A rule of thumb, not a law: it only ever
# suggests a resolution, and never refuses the one the user asked for.
_MIN_BPP = 0.04


def suggested_max_height(video_kbps: int, width: int, height: int,
                         fps: float = 30.0) -> int:
    """A height this bitrate can actually carry, or 0 if the source is fine.

    x264 will land on the size either way — measured within a few percent even
    at 150 kbps for 720p. What it cannot do is make that watchable: the bits
    get spread over four times the pixels they can describe, and the result is
    a smear. Scaling down first spends the same budget on a smaller picture
    that survives it, so this says how much smaller.
    """
    if min(width, height, video_kbps) <= 0 or fps <= 0:
        return 0
    # A portrait clip is measured by its short side, like everywhere else
    # (see FFmpegJob._scale_to_height): "720p" of a phone video is 720x1280.
    # Without the swap the ladder is compared against the long side and the
    # pixel count is that of a picture a quarter the size of the real one.
    if height > width:
        width, height = height, width
    affordable_pixels = video_kbps * 1000 / (_MIN_BPP * fps)

    # The source first. Without this the ladder happily "suggests" 480p for a
    # bitrate that comfortably carries the 720p it was given, because the loop
    # below only ever asks whether a height fits, never whether it is an
    # improvement on doing nothing.
    if width * height <= affordable_pixels:
        return 0

    aspect = width / height
    for candidate in _HEIGHT_LADDER:          # descending
        if candidate >= height:
            continue
        if candidate * candidate * aspect <= affordable_pixels:
            return candidate
    # Nothing on the ladder fits. Only suggest the bottom rung if it is
    # actually smaller than the source: advising a 180p clip to drop to 240p
    # is advice that cannot be followed, and _scale_to_height would refuse to
    # upscale anyway, so the sentence would be wrong twice over.
    floor = _HEIGHT_LADDER[-1]
    return floor if floor < height else 0


class CompressionPlan:
    """How a target size is going to be spent."""

    def __init__(self, video_kbps: int, audio_kbps: int, feasible: bool,
                 suggested_height: int = 0):
        self.video_kbps = video_kbps
        self.audio_kbps = audio_kbps
        # False when even the floor rates overshoot: the caller should say so
        # rather than promise a size it cannot deliver.
        self.feasible = feasible
        # Non-zero when the target is only reachable at a smaller picture.
        self.suggested_height = suggested_height

    def __repr__(self) -> str:
        return (f"CompressionPlan(video={self.video_kbps}k, "
                f"audio={self.audio_kbps}k, feasible={self.feasible}, "
                f"suggested_height={self.suggested_height})")


def plan_for_target_size(duration_s: float, target_mb: float,
                         preferred_audio_kbps: int = 128,
                         width: int = 0, height: int = 0,
                         fps: float = 30.0) -> CompressionPlan:
    """Split a size budget between picture and sound.

    The naive split — give audio what it asked for, give the picture the rest —
    breaks on short targets: 128 kbps of audio over 20 seconds is 320 KB, so a
    300 KB target is already spent before a single frame is encoded, and the
    output lands 60% over while the caller is told it will not. Audio steps
    down towards its share of the budget, but never below the bottom of the
    ladder: past that it is worse than the picture it would be starving, and
    at those budgets the picture is beyond saving anyway — which is what
    `feasible` and `suggested_height` are for.
    """
    if duration_s <= 0:
        raise ValueError(_("The file's duration could not be read."))
    if target_mb <= 0:
        raise ValueError(_("Choose a target size larger than zero."))

    budget_kbps = target_mb * 8000 / duration_s - _OVERHEAD_KBPS
    ceiling = budget_kbps * _MAX_AUDIO_SHARE

    wanted = min(max(0, int(preferred_audio_kbps)), _AUDIO_LADDER[0])
    affordable = [r for r in _AUDIO_LADDER if r <= wanted and r <= ceiling]
    audio = affordable[0] if affordable else min(wanted, _AUDIO_LADDER[-1])

    video = int(budget_kbps - audio)
    if video < MIN_VIDEO_KBPS:
        return CompressionPlan(MIN_VIDEO_KBPS, audio, feasible=False)
    return CompressionPlan(
        video, audio, feasible=True,
        suggested_height=suggested_max_height(video, width, height, fps))


def estimated_size_mb(duration_s: float, video_kbps: int,
                      audio_kbps: int = 128) -> float:
    """The inverse, for showing the user what they are about to get."""
    if duration_s <= 0:
        return 0.0
    return (video_kbps + max(0, audio_kbps) + _OVERHEAD_KBPS) * duration_s / 8000


def _resolved_type(path: str) -> str:
    from fileconverter.presets import SAME_AS_INPUT, ConversionPreset

    return ConversionPreset(
        name="", output_type=SAME_AS_INPUT).resolved_output_type(path)


def supports_compression(path: str) -> bool:
    """Whether re-encoding this file into itself does anything at all.

    ImageMagick handles the image types; ffmpeg needs a builder, and without
    one it falls through to a bare `-i input output`, dropping every setting
    the compression was made of. The output is then whatever ffmpeg's defaults
    give — for a .ts, .flv or .wmv that is a file of an unrelated size,
    reported as a successful compression.
    """
    from fileconverter.jobs.factory import _IMAGEMAGICK_OUTPUTS

    out = _resolved_type(path)
    return out in BUILT_OUTPUTS or out in _IMAGEMAGICK_OUTPUTS


def supports_target_size(path: str) -> bool:
    """Whether "make this N megabytes" means anything for this file.

    Only the H.264/H.265 builder honours a target bitrate, so only the
    containers it writes can land on a size. The others encode at their quality
    setting and ignore the number entirely, which is worse than refusing it:
    the dialog says "video about 148 kbps" and hands back a file eight times
    the size that was asked for. Images have no bitrate at all — hitting a size
    there means searching for a quality, which is a different job.
    """
    return _resolved_type(path) in TARGET_SIZE_OUTPUTS


def check_target_is_smaller(input_path: str, target_mb: float) -> None:
    """Refuse a target that isn't actually smaller than the file.

    Not politeness: x264's two-pass rate control aborts with "2pass curve
    failed to converge" when asked for more bits than the content can absorb,
    and the user would see that instead of the obvious "it is already smaller
    than that".
    """
    try:
        current_mb = os.path.getsize(input_path) / 1e6
    except OSError:
        return
    if target_mb >= current_mb:
        raise ValueError(
            _("{name} is already {size:.1f} MB — choose a smaller target.")
            .format(name=os.path.basename(input_path), size=current_mb))


def build_preset(*, level: str = "balanced", target_mb: float | None = None,
                 max_height: int = 0, audio_kbps: int | None = None,
                 duration_s: float | None = None,
                 input_path: str | None = None) -> ConversionPreset:
    """A one-off preset for a custom compression.

    Never saved: it exists for the length of one conversion, which is why it
    carries a name the settings window would never show.
    """
    if input_path and not supports_compression(input_path):
        raise ValueError(
            _("{name}: this format cannot be re-encoded into itself.")
            .format(name=os.path.basename(input_path)))
    if level not in LEVELS:
        raise ValueError(_("Unknown compression level: {level}").format(level=level))
    vq, iq, default_audio = LEVELS[level]
    audio = default_audio if audio_kbps is None else max(0, int(audio_kbps))

    settings = {
        # A compression that makes the file bigger has failed (see
        # ConversionJob._check_result).
        "must_be_smaller": True,
        "enable_audio": audio > 0,
        "video_quality": vq,
        "video_encoding_speed": "medium",
        "video_scale": 1.0,
        "video_rotation": 0,
        "audio_bitrate": audio or default_audio,
        "image_quality": iq,
        "image_scale": 1.0,
        "image_rotation": 0,
    }
    if max_height > 0:
        settings["video_scale_to_height"] = int(max_height)

    if target_mb is not None:
        if input_path:
            if not supports_target_size(input_path):
                raise ValueError(
                    _("{name}: a target size only works for MP4, MKV and MOV. "
                      "Choose a quality instead.")
                    .format(name=os.path.basename(input_path)))
            check_target_is_smaller(input_path, target_mb)
        if duration_s is None:
            if not input_path:
                raise ValueError(_("A target size needs the file's duration."))
            duration_s = probe_duration(input_path) or 0.0
        plan = plan_for_target_size(duration_s, target_mb, audio)
        settings["video_bitrate"] = plan.video_kbps
        # The size itself, not only the bitrate worked out from it: the encoder
        # treats a bitrate as a request, and the job needs the number the user
        # actually asked for to check the result against (_hold_target_size).
        settings["target_size_mb"] = float(target_mb)
        settings["audio_bitrate"] = plan.audio_kbps
        settings["enable_audio"] = plan.audio_kbps > 0

    return ConversionPreset(
        name="Compress (custom)",
        output_type=SAME_AS_INPUT,
        input_types=[os.path.splitext(input_path)[1].lstrip(".").lower()]
                    if input_path else [],
        output_template="(p)(f)",
        settings=settings,
    )


def find_fileconverter() -> str | None:
    for path in [
        os.path.expanduser("~/.local/bin/fileconverter"),
        "/usr/local/bin/fileconverter",
        "/usr/bin/fileconverter",
    ]:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return shutil.which("fileconverter")


def probe_files(paths: list[str]) -> list[dict]:
    """What each file is, as far as a compression estimate needs to know.

    Probed once, up front: the estimate is recomputed on every keystroke in the
    size box, and shelling out to ffprobe for each of them would make the
    dialog stutter.
    """
    from fileconverter.jobs.ffmpeg import probe_duration, probe_video_dims

    out = []
    for p in paths:
        try:
            size = os.path.getsize(p)
        except OSError:
            size = 0
        dims = probe_video_dims(p)
        out.append({
            "path": p,
            "size_mb": size / 1e6,
            "duration": probe_duration(p) or 0.0,
            "width": dims[0] if dims else 0,
            "height": dims[1] if dims else 0,
        })
    return out


def spawn_conversion(presets: list, paths: list) -> None:
    """Hand a batch to one fresh converter process.

    One process, not one per file. Per-file presets travel as a JSON list
    matched to the file list, because the alternative — a process each — puts a
    progress window per file on screen and runs them all at once, ignoring the
    max_simultaneous_conversions the user set.
    """
    import json
    import subprocess
    import sys

    if not presets or len(presets) != len(paths):
        raise ValueError("a preset per file is required")

    payload = json.dumps([p.to_dict() for p in presets])
    fc = find_fileconverter()
    cmd = [fc] if fc else [sys.executable, "-m", "fileconverter"]
    subprocess.Popen(cmd + ["--preset-json", payload] + list(paths),
                     start_new_session=True)
