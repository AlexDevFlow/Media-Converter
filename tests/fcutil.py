"""Shared test helpers: run real conversions and probe their output.

These are integration helpers — they drive the actual ffmpeg / LibreOffice /
ImageMagick backends and inspect the produced files with ffprobe / identify.
Everything degrades to skips when a tool is missing (see the HAS_* flags).
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess

from fileconverter.jobs.base import ConversionState
from fileconverter.jobs.factory import create_job
from fileconverter.presets import ConversionPreset

# --- Tool availability -----------------------------------------------------

HAS_FFMPEG = shutil.which("ffmpeg") is not None
HAS_FFPROBE = shutil.which("ffprobe") is not None


def _libreoffice_runs() -> bool:
    """Whether LibreOffice is installed and actually starts.

    Being on PATH is not enough: Homebrew leaves its `soffice` wrapper behind
    when the app it points at is removed, and every document test then fails
    on "No such file or directory" instead of skipping.
    """
    exe = shutil.which("libreoffice") or shutil.which("soffice")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "--version"], capture_output=True,
                              timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


HAS_LIBREOFFICE = _libreoffice_runs()
HAS_IMAGEMAGICK = (shutil.which("magick") or shutil.which("convert")) is not None
HAS_IDENTIFY = (shutil.which("identify") or shutil.which("magick")) is not None

_ENCODER_CACHE: dict[str, bool] = {}


def encoder_available(name: str) -> bool:
    """True if the local ffmpeg build exposes the given encoder."""
    if not HAS_FFMPEG:
        return False
    if name not in _ENCODER_CACHE:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True)
        # encoder lines look like " V..... libx265   ...": match the token.
        present = any(line.split()[1:2] == [name]
                      for line in out.stdout.splitlines() if line.strip())
        _ENCODER_CACHE[name] = present
    return _ENCODER_CACHE[name]


# --- Running conversions ---------------------------------------------------

def run_conversion(work_dir, src, output_type, *, settings=None, input_types=None,
                   template="(p)(f)", hw_accel="off", post_action="none",
                   dest_name=None):
    """Copy `src` into `work_dir`, run a single conversion, return the job.

    The input is copied first so outputs land in the isolated work_dir and the
    original sample is never mutated. Returns the finished ConversionJob; check
    `.state` / `.error_message` / `.output_paths`.
    """
    os.makedirs(work_dir, exist_ok=True)
    dest_name = dest_name or os.path.basename(src)
    local_src = os.path.join(str(work_dir), dest_name)
    shutil.copy2(src, local_src)
    ext = os.path.splitext(local_src)[1].lstrip(".").lower()

    preset = ConversionPreset(
        name=f"Test To {output_type}",
        output_type=output_type,
        input_types=input_types or [ext],
        input_post_action=post_action,
        output_template=template,
        settings=dict(settings or {}),
    )
    job = create_job(preset, local_src, hw_accel=hw_accel)
    job.prepare()
    job.run()
    return job


def assert_done(job):
    """Assert the job finished successfully, with a useful message if not."""
    assert job.state == ConversionState.DONE, (
        f"conversion failed (state={job.state.value}): {job.error_message}"
    )
    for p in job.output_paths:
        assert os.path.exists(p), f"declared output missing: {p}"
        assert os.path.getsize(p) > 0, f"output is empty: {p}"
    return job


# --- ffprobe helpers -------------------------------------------------------

def ffprobe_json(path):
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    return json.loads(out.stdout or "{}")


def streams(path, codec_type=None):
    data = ffprobe_json(path).get("streams", [])
    if codec_type:
        return [s for s in data if s.get("codec_type") == codec_type]
    return data


def codec_name(path, codec_type):
    s = streams(path, codec_type)
    return s[0].get("codec_name") if s else None


def has_stream(path, codec_type):
    return bool(streams(path, codec_type))


def format_name(path):
    return ffprobe_json(path).get("format", {}).get("format_name", "")


def pix_fmt(path):
    s = streams(path, "video")
    return s[0].get("pix_fmt") if s else None


def video_dims(path):
    s = streams(path, "video")
    if not s:
        return None
    return int(s[0]["width"]), int(s[0]["height"])


def channels(path):
    s = streams(path, "audio")
    return int(s[0]["channels"]) if s and "channels" in s[0] else None


def marker_corner(path):
    """Which corner ('TL'/'TR'/'BL'/'BR') holds the red marker, or None.

    Rotation is a claim about where the picture ends up, and asserting on the
    filter string would pass just as well with the direction inverted — which
    is exactly the bug this guards. Decoding the first frame and finding the
    marker tests the outcome instead.

    Goes through ffmpeg's rawvideo output rather than ImageMagick so the same
    helper works for a PNG and an MP4.
    """
    dims = video_dims(path)
    if not dims:
        return None
    w, h = dims
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True,
    )
    raw = out.stdout
    if len(raw) < w * h * 3:
        return None

    def is_red(x, y):
        i = (y * w + x) * 3
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        # Generous thresholds: a lossy codec smears the block's colour.
        return r > 120 and g < 90 and b < 90

    # Sample a few pixels in from each edge — the outermost row picks up
    # interpolation fringing from scaling and chroma subsampling.
    inset = 3
    corners = {
        "TL": (inset, inset), "TR": (w - 1 - inset, inset),
        "BL": (inset, h - 1 - inset), "BR": (w - 1 - inset, h - 1 - inset),
    }
    found = [name for name, (x, y) in corners.items() if is_red(x, y)]
    return found[0] if len(found) == 1 else None


def duration(path):
    """Container duration in seconds, or None when it isn't reported."""
    d = ffprobe_json(path).get("format", {}).get("duration")
    try:
        return float(d)
    except (TypeError, ValueError):
        return None


def sample_rate(path):
    s = streams(path, "audio")
    try:
        return int(s[0]["sample_rate"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def dominant_frequency(path, lo=50, hi=2000, rate=48000):
    """Strongest frequency (Hz) in a mono downmix of the middle of the file.

    Tempo and pitch are claims about how a file *sounds*, and an assertion on
    the ffmpeg arguments would pass just as happily with the filter chain wired
    up backwards. This decodes the actual samples and measures the tone, so a
    pitch that moved the wrong way (or moved when only the tempo should have)
    fails the test.

    A Goertzel scan rather than an FFT: no numpy in the test environment, and
    scoring a few hundred candidate bins over one short window is fast enough.
    """
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1",
         "-ar", str(rate), "-f", "f32le", "-"],
        capture_output=True,
    )
    raw = out.stdout
    total = len(raw) // 4
    if total < 4096:
        return None
    window = min(8192, 1 << (total.bit_length() - 1))
    start = max(0, total // 2 - window // 2)
    samples = struct.unpack(f"{window}f", raw[start * 4:(start + window) * 4])

    best_power, best_freq = -1.0, None
    for freq in range(lo, hi + 1):
        w = 2 * math.pi * freq / rate
        coeff = 2 * math.cos(w)
        s1 = s2 = 0.0
        for v in samples:
            s0 = v + coeff * s1 - s2
            s2, s1 = s1, s0
        power = s1 * s1 + s2 * s2 - coeff * s1 * s2
        if power > best_power:
            best_power, best_freq = power, freq
    return best_freq


def has_codec_tag(path, tag):
    """True if the first video stream carries the given codec_tag_string."""
    s = streams(path, "video")
    return bool(s) and s[0].get("codec_tag_string") == tag


# --- ImageMagick identify helpers ------------------------------------------

def _identify(args):
    magick = shutil.which("identify")
    if magick:
        return subprocess.run([magick, *args], capture_output=True, text=True)
    return subprocess.run([shutil.which("magick"), "identify", *args],
                          capture_output=True, text=True)


# ffprobe codec_name → ImageMagick format code, for builds whose identify
# lacks a *read* delegate for a format the converter can still produce
# (e.g. Homebrew ImageMagick has no OpenJPEG, so JP2 goes via ffmpeg).
_FFPROBE_FORMAT_CODES = {
    "jpeg2000": "JP2", "png": "PNG", "mjpeg": "JPEG", "webp": "WEBP",
    "tiff": "TIFF", "bmp": "BMP", "targa": "TGA", "gif": "GIF",
}


def image_format(path):
    """Return the ImageMagick format code of the first frame, e.g. 'JP2'."""
    out = _identify(["-format", "%m\n", str(path)])
    if out.stdout.strip():
        return out.stdout.strip().splitlines()[0]
    if HAS_FFPROBE:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True)
        codec = probe.stdout.strip().splitlines()[0] if probe.stdout.strip() else ""
        return _FFPROBE_FORMAT_CODES.get(codec, codec.upper())
    return ""


def image_dims(path):
    out = _identify(["-format", "%w %h\n", str(path)])
    if out.stdout.strip():
        w, h = out.stdout.strip().splitlines()[0].split()
        return int(w), int(h)
    if HAS_FFPROBE:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True)
        if probe.stdout.strip():
            w, h = probe.stdout.strip().splitlines()[0].split(",")
            return int(w), int(h)
    raise AssertionError(f"could not determine image dimensions of {path}")
