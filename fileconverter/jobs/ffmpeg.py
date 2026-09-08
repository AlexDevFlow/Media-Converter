"""FFmpeg conversion backend — ported from ConversionJob_FFMPEG.cs."""

from __future__ import annotations
import glob
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from fileconverter.i18n import _
from fileconverter.integration import install_hint
from fileconverter.jobs.base import ConversionJob
from fileconverter.jobs.proc import lower_priority, system_env
from fileconverter.path_helpers import generate_unique_path
from fileconverter.presets import ConversionPreset

_DURATION_RE = re.compile(
    r"Duration:\s*(\d{2}):(\d{2}):(\d{2})\.(\d{2}),.*bitrate:\s*(\d+)\s*kb/s"
)
_PROGRESS_RE = re.compile(
    r"size=\s*\d+.*time=(\d{2}):(\d{2}):(\d{2})\.(\d{2})\s+bitrate="
)

# --- Bitrate / quality mapping tables (from ConversionJob_FFMPEG.Converters.cs) ---

_MP3_VBR_MAP = {245: 0, 225: 1, 190: 2, 175: 3, 165: 4, 130: 5, 115: 6, 100: 7, 85: 8, 65: 9}
_OGG_VBR_MAP = {
    500: 10, 320: 9, 256: 8, 224: 7, 192: 6, 160: 5,
    128: 4, 112: 3, 96: 2, 80: 1, 64: 0, 48: -1, 32: -2,
}
_AAC_VBR_MAP = {
    460: "3.9", 340: "3", 256: "2.2", 224: "1.9", 192: "1.6", 155: "1.3",
    128: "1", 112: "0.9", 96: "0.75", 80: "0.6", 64: "0.45", 48: "0.3",
    32: "0.2", 16: "0.1",
}
_WAV_CODEC_MAP = {"wav8": "pcm_s8le", "wav16": "pcm_s16le", "wav24": "pcm_s24le", "wav32": "pcm_s32le"}
# AIFF is big-endian PCM. Same quality knob ("audio_encoding_mode") as WAV.
_AIFF_CODEC_MAP = {"aiff16": "pcm_s16be", "aiff24": "pcm_s24be", "aiff32": "pcm_s32be"}

# SVT-AV1 speed preset: maps VideoEncodingSpeed → SVT-AV1 preset (0=slowest/best,
# 13=fastest). We bias toward the faster half so AV1 stays usable on CPU.
_SVTAV1_PRESET_MAP = {
    "ultrafast": 12, "superfast": 11, "veryfast": 10, "faster": 9, "fast": 8,
    "medium": 6, "slow": 4, "slower": 3, "veryslow": 2,
}

# ProRes profiles for prores_ks: index → name (used for the prores_profile setting).
# 0=proxy, 1=lt, 2=standard, 3=hq, 4=4444, 5=4444xq
_PRORES_PROFILE_MAX = 5

# Which containers (output extensions) each video codec can be muxed into.
# AV1 can't go in MOV and ProRes can't go in MP4 — selecting such a combo in
# the settings dropdown would otherwise produce a cryptic ffmpeg failure.
_CODEC_CONTAINERS = {
    "h264": {"mp4", "mkv", "mov"},
    "hevc": {"mp4", "mkv", "mov"},
    "av1": {"mp4", "mkv"},
    "prores": {"mov", "mkv"},
}

# NVENC encoding speed: maps VideoEncodingSpeed → NVENC preset (from original C#)
_NVENC_PRESET_MAP = {
    "ultrafast": "p1", "superfast": "p2", "veryfast": "p3",
    "faster": "p4", "fast": "p4", "medium": "p4",
    "slow": "p5", "slower": "p6", "veryslow": "p7",
}

# VAAPI doesn't have granular speed presets — map to compression_level (0=fast, 7=slow)
_VAAPI_COMPRESSION_MAP = {
    "ultrafast": 0, "superfast": 1, "veryfast": 2,
    "faster": 3, "fast": 3, "medium": 4,
    "slow": 5, "slower": 6, "veryslow": 7,
}

# Cache for hardware acceleration detection (avoids re-probing)
_hwaccel_cache: dict[str, bool] = {}

# Cache of the encoders the local ffmpeg build actually ships. Builds differ:
# Fedora's ffmpeg-free lacks H.264/H.265, Homebrew's ffmpeg 8 dropped
# libvorbis/libtheora — pick from what's really there instead of failing with
# a cryptic "Error selecting an encoder".
_encoders_cache: set | None = None


def available_encoders() -> set:
    global _encoders_cache
    if _encoders_cache is None:
        names = set()
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            try:
                out = subprocess.run(
                    [ffmpeg, "-hide_banner", "-encoders"],
                    capture_output=True, text=True, timeout=15, env=system_env(),
                ).stdout
                for line in out.splitlines():
                    parts = line.split()
                    # " V....D libx264  libx264 H.264 ..." — skip the legend
                    if len(parts) >= 2 and parts[0][0] in "VAS" and parts[1] != "=":
                        names.add(parts[1])
            except (subprocess.SubprocessError, OSError):
                pass
        _encoders_cache = names
    return _encoders_cache


def _find_closest(table: dict, value: int):
    """Find the closest key in a mapping table and return its value."""
    if value in table:
        return table[value]
    closest = min(table.keys(), key=lambda k: abs(k - value))
    return table[closest]


def jp2_quality_to_qv(quality: int) -> int:
    """Map image_quality 0-100 (higher = better) to the native jpeg2000
    encoder's -q:v 2-31 (lower = better). Shared with the ImageMagick PDF
    path, which chains to this encoder on builds without OpenJPEG."""
    return max(2, min(31, round(31 - quality * 29 / 100)))


def _quality_setting(preset, default: int) -> int:
    """The preset's video_quality, clamped to the 0-63 range presets use.

    Unclamped, a hand-edited value produced a negative CRF/qscale that either
    hard-failed (h264/hevc) or, worse, was silently accepted (AVI's mpeg4)
    and wrote a garbage file reported as Done."""
    return max(0, min(63, preset.get_setting_int("video_quality", default)))


def _vaapi_device() -> str:
    """Find the first available VAAPI render node."""
    nodes = sorted(glob.glob("/dev/dri/renderD*"))
    return nodes[0] if nodes else "/dev/dri/renderD128"


def detect_hwaccel(encoder: str) -> bool:
    """Test if a hardware encoder actually works by running a tiny encode.

    Results are cached so we only probe once per session.
    """
    if encoder in _hwaccel_cache:
        return _hwaccel_cache[encoder]

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        _hwaccel_cache[encoder] = False
        return False

    # Build a minimal test command for each encoder type
    if encoder == "nvenc":
        cmd = [ffmpeg, "-y", "-f", "lavfi", "-i", "color=black:s=320x240:d=0.2",
               "-c:v", "h264_nvenc", "-preset", "p4", "-f", "null", "-"]
    elif encoder == "vaapi":
        cmd = [ffmpeg, "-y", "-vaapi_device", _vaapi_device(),
               "-f", "lavfi", "-i", "color=black:s=320x240:d=0.2",
               "-vf", "format=nv12,hwupload",
               "-c:v", "h264_vaapi", "-f", "null", "-"]
    elif encoder == "videotoolbox":
        # -q:v (constant quality) needs Apple Silicon; on Intel this probe
        # fails and we fall back to software, which is the right call there.
        cmd = [ffmpeg, "-y", "-f", "lavfi", "-i", "color=black:s=320x240:d=0.2",
               "-c:v", "h264_videotoolbox", "-q:v", "55", "-f", "null", "-"]
    else:
        _hwaccel_cache[encoder] = False
        return False

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                                env=system_env())
        works = result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        works = False

    _hwaccel_cache[encoder] = works
    return works


def resolve_hwaccel(setting: str) -> str:
    """Resolve the hardware acceleration setting to an actual mode.

    Args:
        setting: "off", "auto", "nvenc", "vaapi", or "videotoolbox"

    Returns:
        "off", "nvenc", "vaapi", or "videotoolbox" — a mode that actually works.
    """
    if setting == "off":
        return "off"

    if setting == "auto":
        if sys.platform == "darwin":
            # Apple hardware: VideoToolbox or nothing
            return "videotoolbox" if detect_hwaccel("videotoolbox") else "off"
        # Prefer NVENC (usually faster), fall back to VAAPI
        if detect_hwaccel("nvenc"):
            return "nvenc"
        if detect_hwaccel("vaapi"):
            return "vaapi"
        return "off"

    # Specific encoder requested — verify it works
    if setting in ("nvenc", "vaapi", "videotoolbox") and detect_hwaccel(setting):
        return setting

    return "off"


# ffmpeg reports the consequence ("Error opening output file x.mp3") on the
# line *after* the cause ("Output file does not contain any stream"), and the
# consequence is what used to reach the user. Map the causes we can recognise
# onto something a person can act on. Checked against the last lines of
# stderr, most specific first.
_FRIENDLY_ERRORS = [
    ("does not contain any stream",
     "this file has no {kind} track to convert"),
    ("Output file is empty, nothing was encoded",
     "nothing was encoded — the input has no usable {kind} track"),
    ("Invalid data found when processing input",
     "the input file looks corrupt, or isn't really a {in_ext} file"),
    ("Decoder (codec ", "no decoder for this file's format"),
    ("Encoder (codec ", "this ffmpeg build has no encoder for that format"),
    ("No space left on device", "the disk is full"),
    ("Permission denied", "no permission to write the output file"),
]

# Output types that carry no video, used to word the message above.
_AUDIO_ONLY_OUTPUTS = {"aac", "ac3", "aiff", "flac", "m4a", "mp3", "ogg",
                       "opus", "wav", "wma"}

# Output types whose builder honours the `video_bitrate` setting, which is the
# only way to land on a chosen file size. Everything else silently ignores it
# and encodes at its quality setting instead — a .webm asked for 0.5 MB came
# back at 4.88 MB. Anything offering a size target must check this first.
TARGET_SIZE_OUTPUTS = {"mp4", "mkv", "mov"}

# Output types _build_arguments has a real builder for. Anything else falls to
# the generic `-i input output` passthrough, which is fine for a conversion the
# user asked for by name but is wrong for a compression: every quality, bitrate
# and scale setting is dropped and the result is whatever ffmpeg's defaults
# produce — which can be larger than the input, reported as success.
BUILT_OUTPUTS = {
    "aac", "ac3", "aiff", "avi", "flac", "gif", "ico", "jp2", "m4a", "mp3",
    "mp4", "mkv", "mov", "ogg", "ogv", "opus", "wav", "wma", "webm",
}


def _split_custom_command(cmd: str) -> list[str]:
    """Split a user-written ffmpeg argument string into argv items.

    Quoting is not decoration here: a filter argument is conventionally written
    `-filter:a "atempo=0.75"`, and a naive whitespace split keeps the quotes as
    part of the token, which ffmpeg rejects with "Error parsing filterchain".
    shlex applies the shell's own quoting rules without a shell.

    Backslashes are left alone, which is why this is a configured lexer rather
    than a plain shlex.split: a backslash is ffmpeg's own escape, and the
    documented way to put a comma inside an unquoted filter argument is
    select=eq(pict_type\\,I). shlex would consume that backslash before
    ffmpeg ever saw it, turning a working command into "No such filter: 'I)'".
    Quoting is the shell's job here; escaping is ffmpeg's.

    An unbalanced quote is a typo in a config field, not a crash: fall back to
    the whitespace split so the conversion still runs (and fails on its own
    terms) rather than taking the whole batch down with a ValueError.
    """
    if not isinstance(cmd, str):
        return []
    lexer = shlex.shlex(cmd, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""            # backslashes belong to ffmpeg, not to us
    try:
        return list(lexer)
    except ValueError:
        return cmd.split()


def probe_sample_rate(path: str):
    """The input's audio sample rate in Hz, or None when it can't be read.

    Needed because `asetrate` takes an absolute rate, not a ratio: shifting
    pitch by a factor means asking for `input_rate * factor`, so guessing the
    input rate would shift by the wrong amount on anything that isn't 44.1 kHz.
    """
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=sample_rate", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, env=system_env(),
        )
        if out.returncode != 0:
            return None
        rate = int(out.stdout.strip().splitlines()[0])
        return rate if rate > 0 else None
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None


def probe_duration(path: str):
    """Duration in seconds, or None when it can't be read.

    Read from the container rather than by decoding: a target-size compression
    needs this before it can start, and decoding a two-hour film to find out
    how long it is would cost more than the encode.
    """
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, env=system_env(),
        )
        if out.returncode != 0:
            return None
        value = float(out.stdout.strip().splitlines()[0])
        return value if value > 0 else None
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None


def probe_bitrate(path: str):
    """The file's overall bitrate in kbps, or None when it isn't reported."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=bit_rate",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, env=system_env(),
        )
        if out.returncode != 0:
            return None
        value = int(out.stdout.strip().splitlines()[0])
        return value // 1000 if value > 0 else None
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None


def probe_video_dims(path: str):
    """(width, height) of the first video stream, or None when unreadable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, env=system_env(),
        )
        if out.returncode != 0:
            return None
        w, h = out.stdout.strip().splitlines()[0].split(",")[:2]
        w, h = int(w), int(h)
        return (w, h) if w > 0 and h > 0 else None
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None


def _atempo_chain(factor: float) -> list[str]:
    """`atempo` filters whose product is `factor`.

    One atempo can't do it alone: the filter's accepted range is [0.5, 2.0] on
    the ffmpeg versions our Linux users actually have (newer builds widened the
    top end, but relying on that would break on anything older). Decompose into
    steps that each stay inside the range everywhere.
    """
    if factor <= 0:
        return []
    steps: list[float] = []
    remaining = factor
    while remaining > 2.0:
        steps.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        steps.append(0.5)
        remaining /= 0.5
    # A leftover of 1.0 is a no-op filter — drop it rather than graph it.
    if abs(remaining - 1.0) > 1e-9:
        steps.append(remaining)
    return [f"atempo={s:.6f}" for s in steps]


def has_audio_stream(path: str):
    """True / False, or None when we can't tell (no ffprobe, probe failed).

    Used to reject an audio conversion of a silent file up front. Left to
    ffmpeg, each output format fails differently and unhelpfully: MP3 says
    "Error opening output file x.mp3", FLAC says "Error sending frames to
    consumers: Invalid argument". Neither mentions the actual problem.
    """
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, env=system_env(),
        )
        if out.returncode != 0:
            return None
        return bool(out.stdout.strip())
    except (subprocess.SubprocessError, OSError):
        return None


def _kill_group(proc) -> None:
    """SIGKILL the process and any child it spawned."""
    import signal
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


@dataclass
class _FFmpegPass:
    name: str
    arguments: list[str]
    file_to_delete: str = ""
    # x264 does not write the file it was given: it writes "<name>-0.log" and
    # "<name>-0.log.mbtree", and the count depends on the thread setup. A glob
    # is the only honest way to name what has to be cleaned up afterwards.
    glob_to_delete: str = ""


class FFmpegJob(ConversionJob):
    def __init__(self, preset: ConversionPreset, input_path: str, hw_accel: str = "off"):
        super().__init__(preset, input_path)
        self._passes: list[_FFmpegPass] = []
        self._duration_seconds: float = 0.0
        self._hw_accel: str = hw_accel  # off | nvenc | vaapi | videotoolbox
        self._tmpdir: str | None = None  # per-job scratch (GIF palette)

    @staticmethod
    def _find_ffmpeg() -> str:
        path = shutil.which("ffmpeg")
        if not path:
            raise FileNotFoundError(f"ffmpeg not found in PATH. {install_hint('ffmpeg')}")
        return path

    def _initialize(self) -> None:
        self._build_arguments()

    def _build_arguments(self) -> None:
        """Build ffmpeg argument lists for each pass."""
        base = ["-n"]
        preset = self.preset

        custom_enabled = preset.get_setting_bool("enable_ffmpeg_custom_command", False)
        if custom_enabled:
            custom_cmd = preset.get_setting("ffmpeg_custom_command", "")
            if custom_cmd:
                args = base + ["-i", self.input_path] + _split_custom_command(custom_cmd)
                args += [self.output_path]
                self._passes.append(_FFmpegPass(_("Conversion"), args))
                return

        out_type = self.output_type

        # Converting a silent file to an audio format can't work. Say so once,
        # here, instead of letting each format fail with its own cryptic
        # ffmpeg message. Skipped when we can't probe (has_audio_stream None).
        if out_type in _AUDIO_ONLY_OUTPUTS and has_audio_stream(self.input_path) is False:
            raise RuntimeError(_("This file has no audio track to convert."))

        if out_type == "aac":
            self._build_aac(base)
        elif out_type == "ac3":
            self._build_ac3(base)
        elif out_type == "aiff":
            self._build_aiff(base)
        elif out_type == "avi":
            self._build_avi(base)
        elif out_type == "flac":
            self._build_flac(base)
        elif out_type == "gif":
            self._build_gif(base)
        elif out_type == "ico":
            self._build_ico(base)
        elif out_type == "jp2":
            self._build_jp2(base)
        elif out_type == "m4a":
            self._build_m4a(base)
        elif out_type == "mp3":
            self._build_mp3(base)
        elif out_type in ("mp4", "mkv", "mov"):
            self._build_video(base)
        elif out_type == "ogg":
            self._build_ogg(base)
        elif out_type == "ogv":
            self._build_ogv(base)
        elif out_type == "opus":
            self._build_opus(base)
        elif out_type == "wav":
            self._build_wav(base)
        elif out_type == "wma":
            self._build_wma(base)
        elif out_type == "webm":
            self._build_webm(base)
        else:
            # Generic passthrough attempt
            args = base + ["-i", self.input_path, self.output_path]
            self._passes.append(_FFmpegPass(_("Conversion"), args))

    # --- Audio channel args ---
    def _channel_args(self) -> list[str]:
        ch = self.preset.get_setting_int("audio_channel_count", 0)
        return ["-ac", str(ch)] if ch > 0 else []

    # --- Audio filter args (tempo / pitch) ---
    def _audio_filters(self) -> list[str]:
        """Filter chain for the audio_tempo / audio_pitch_semitones settings.

        Tempo alone is `atempo`, which already leaves pitch untouched.

        Pitch is the interesting one, because ffmpeg's dedicated filter for it
        (rubberband) is a build-time option that Homebrew's ffmpeg does not
        include — a preset relying on it would work on most Linux boxes and
        fail on every Mac. The classic equivalent works on any build: resample
        the stream to a rate scaled by the pitch factor (which shifts pitch and
        speed together, like speeding up a tape), put the rate back, then undo
        exactly the speed part with atempo. Pitch moves, duration doesn't.
        """
        tempo = self.preset.get_setting_float("audio_tempo", 1.0)
        semitones = self.preset.get_setting_float("audio_pitch_semitones", 0.0)

        # A hand-edited 0 or negative tempo means a filter ffmpeg rejects, or a
        # division by zero below. Clamp to the same spirit as _scale_factor.
        if not (0.01 <= tempo <= 100.0):
            tempo = 1.0
        # Beyond ±5 octaves there is no audible signal left to shift.
        if not (-60.0 <= semitones <= 60.0):
            semitones = 0.0

        if abs(semitones) < 1e-9 and abs(tempo - 1.0) < 1e-9:
            return []

        parts: list[str] = []
        if abs(semitones) >= 1e-9:
            factor = 2.0 ** (semitones / 12.0)
            rate = probe_sample_rate(self.input_path) or 44100
            parts.append(f"asetrate={int(round(rate * factor))}")
            parts.append(f"aresample={rate}")
            # asetrate sped the stream up by `factor`; the user's tempo applies
            # on top of undoing that, so one chain carries both.
            parts += _atempo_chain(tempo / factor)
        else:
            parts += _atempo_chain(tempo)
        return parts

    def _audio_filter_args(self) -> list[str]:
        chain = self._audio_filters()
        return ["-filter:a", ",".join(chain)] if chain else []

    # --- Vorbis audio with build-dependent fallbacks ---
    def _vorbis_audio(self, bitrate: int, allow_opus: bool = False) -> list[str]:
        """Encoder args for Vorbis-family audio (ogg/ogv/webm).

        Prefers libvorbis; falls back to libopus where the container allows it
        (WebM), then to ffmpeg's built-in experimental vorbis encoder (which
        is stereo-only, hence the -ac 2).
        """
        encoders = available_encoders()
        if "libvorbis" in encoders:
            q = _find_closest(_OGG_VBR_MAP, bitrate)
            return ["-c:a", "libvorbis", "-qscale:a", str(q)]
        if allow_opus and "libopus" in encoders:
            return ["-c:a", "libopus", "-b:a", f"{bitrate}k"]
        return ["-c:a", "vorbis", "-strict", "-2", "-ac", "2", "-b:a", f"{bitrate}k"]

    def _scale_factor(self) -> float:
        """Clamped scale factor. A hand-edited 0 or negative value would
        otherwise be read by ffmpeg's `iw*0` as "keep original size" and
        silently no-op; clamp to a sane [0.01, 10] range."""
        scale = self.preset.get_setting_float("video_scale", 1.0)
        if scale <= 0:
            return 1.0
        return max(0.01, min(10.0, scale))

    def _scale_to_height(self):
        """Target (width, height) for `video_scale_to_height`, or None.

        This is the "Scale 720p" knob, and it differs from video_scale in that
        it names an absolute height rather than a ratio. Three decisions worth
        stating, because the obvious `scale=1280:720` gets each of them wrong:

        - The width follows the source's aspect ratio. A fixed 1280x720 stretches
          anything that isn't 16:9 (4:3 footage, phone video) into distortion.
        - A source already at or below the target is left alone. Upscaling 480p
          to 720p invents no detail and only costs bitrate.
        - The dimensions are worked out here, from a probe, instead of handed to
          ffmpeg as a `min(720,ih)` expression: the expression form has to be
          escaped differently per filter, and scale_cuda (used on the NVENC path)
          does not accept the same syntax as scale. Two even integers work
          everywhere.

        Returns None when the probe fails, which leaves the normal scale path in
        charge — the file is likely unreadable and ffmpeg will say so itself.
        """
        target = self.preset.get_setting_int("video_scale_to_height", 0)
        if target <= 0:
            return None
        dims = probe_video_dims(self.input_path)
        if not dims:
            return None
        src_w, src_h = dims
        if src_h <= target:
            return None
        h = target - (target % 2)
        w = int(round(src_w * h / src_h))
        w -= w % 2
        return (max(2, w), max(2, h))

    # --- Video transform filter args ---
    def _transform_args(self, hw_mode: str = "off", pin_format: str | None = "yuv420p") -> str:
        parts = []
        scale = self._scale_factor()
        out_type = self.output_type

        # An absolute target height wins over the ratio: a preset naming "720p"
        # is stating an outcome, and multiplying it by video_scale as well would
        # mean neither setting delivers what it says.
        fixed = self._scale_to_height()
        if fixed:
            w, h = fixed
            if hw_mode == "nvenc":
                parts.append(f"scale_cuda={w}:{h}:format=yuv420p")
            else:
                parts.append(f"scale={w}:{h}")
        else:
            # Fixed precision, not %g: "{1.25:#.2g}" was "1.2", silently resizing
            # to the wrong dimensions.
            sf = f"{scale:.4f}"
            if out_type in ("mp4", "mkv", "mov"):
                if abs(scale - 1.0) < 0.005:
                    sf = "1"
                if hw_mode == "nvenc":
                    # CUDA scale filter includes format conversion
                    parts.append(f"scale_cuda=trunc(iw*{sf}/2)*2:trunc(ih*{sf}/2)*2:format=yuv420p")
                else:
                    parts.append(f"scale=trunc(iw*{sf}/2)*2:trunc(ih*{sf}/2)*2")
            elif abs(scale - 1.0) >= 0.005:
                parts.append(f"scale=iw*{sf}:ih*{sf}")

        # Any angle, not just 90/180/270. A natural value like -90 ("rotate
        # counterclockwise") or 45 used to be silently ignored — while the
        # image paths honoured it, so the same field behaved differently.
        rotation = self.preset.get_setting_float("video_rotation", 0) % 360
        if abs(rotation - 90) <= 0.05:
            parts.append("transpose=1")       # clockwise
        elif abs(rotation - 180) <= 0.05:
            parts.append("vflip,hflip")
        elif abs(rotation - 270) <= 0.05:
            parts.append("transpose=2")
        elif rotation > 0.05:
            rad = f"{rotation}*PI/180"
            parts.append(f"rotate={rad}:ow=rotw({rad}):oh=roth({rad})")

        # For H.264/H.265 in MP4/MKV/MOV, force yuv420p for broad player
        # compatibility. NVENC/CUDA excluded: scale_cuda above already sets
        # format=yuv420p. ProRes opts out (pin_format=None) — it keeps its
        # native 10-bit 4:2:2/4:4:4 pixel format.
        if out_type in ("mp4", "mkv", "mov") and hw_mode != "nvenc" and pin_format:
            parts.append(f"format={pin_format}")

        return ",".join(parts)

    def _vf_args(self) -> list[str]:
        tf = self._transform_args()
        return ["-vf", tf] if tf else []

    # --- Per-format builders ---
    def _build_aac(self, base: list[str]) -> None:
        bitrate = self.preset.get_setting_int("audio_bitrate", 155)
        q = _find_closest(_AAC_VBR_MAP, bitrate)
        args = base + ["-i", self.input_path, "-c:a", "aac", "-q:a", str(q)]
        args += self._channel_args() + self._audio_filter_args()
        args += ["-write_apetag", "1", self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_avi(self, base: list[str]) -> None:
        vq = _quality_setting(self.preset, 15)
        bitrate = self.preset.get_setting_int("audio_bitrate", 165)
        tf = self._transform_args()
        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            mp3q = _find_closest(_MP3_VBR_MAP, bitrate)
            audio = ["-c:a", "libmp3lame", "-qscale:a", str(mp3q)]
        vf = ["-vf", tf] if tf else []
        mpeg4q = max(1, min(31, 31 - vq))    # mpeg4 qscale is 1..31
        args = base + ["-i", self.input_path, "-c:v", "mpeg4", "-vtag", "xvid",
                        "-qscale:v", str(mpeg4q)] + audio + vf
        args += ["-id3v2_version", "3", "-write_id3v1", "1", self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_flac(self, base: list[str]) -> None:
        args = base + ["-i", self.input_path, "-compression_level", "12"]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_gif(self, base: list[str]) -> None:
        """Two-pass GIF with palette generation."""
        fps = self.preset.get_setting_int("video_frames_per_second", 10)
        tf = self._transform_args()
        tf_fps = f"{tf},{f'fps={fps}'}" if tf else f"fps={fps}"

        # A private temp dir per job. The palette path used to be derived from
        # the input's BASENAME inside the shared temp dir, so two jobs
        # converting d1/x.mp4 and d2/x.mp4 wrote to the same palette — one
        # video was then encoded with the other's colours and reported Done.
        self._tmpdir = tempfile.mkdtemp(prefix="fileconverter-gif-")
        palette = os.path.join(self._tmpdir, "palette.png")
        # Pass 1: palette
        args1 = base + ["-i", self.input_path, "-vf", f"{tf_fps},palettegen", palette]
        self._passes.append(_FFmpegPass(_("Indexing colors"), args1))
        # Pass 2: gif
        args2 = base + ["-i", self.input_path, "-i", palette,
                         "-lavfi", f"{tf_fps},paletteuse", self.output_path]
        self._passes.append(_FFmpegPass("Conversion", args2, file_to_delete=palette))

    def _build_ico(self, base: list[str]) -> None:
        # ICO caps at 256x256 — fit larger sources into the box, keeping the
        # aspect ratio; smaller ones pass through untouched.
        fit = "scale=min(iw\\,256):min(ih\\,256):force_original_aspect_ratio=decrease"
        args = base + ["-i", self.input_path, "-vf", fit, self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_jp2(self, base: list[str]) -> None:
        """JPEG-2000 via ffmpeg's native encoder — the fallback used when
        ImageMagick was built without the OpenJPEG delegate. `-format jp2`
        wraps the codestream in a proper JP2 container."""
        quality = self.preset.get_setting_int("image_quality", 85)
        q = jp2_quality_to_qv(quality)

        # Honour the image transform settings the ImageMagick path applies.
        parts = []
        scale = self.preset.get_setting_float("image_scale", 1.0)
        if abs(scale - 1.0) >= 0.005:
            sf = f"{scale:#.4g}"
            parts.append(f"scale=trunc(iw*{sf}):trunc(ih*{sf})")
        rotation = self.preset.get_setting_float("image_rotation", 0) % 360
        if abs(rotation - 90) <= 0.05:
            parts.append("transpose=1")   # clockwise, matching `magick -rotate 90`
        elif abs(rotation - 180) <= 0.05:
            parts.append("vflip,hflip")
        elif abs(rotation - 270) <= 0.05:
            parts.append("transpose=2")
        elif abs(rotation) > 0.05:
            rad = f"{rotation}*PI/180"
            parts.append(f"rotate={rad}:ow=rotw({rad}):oh=roth({rad})")
        vf = ["-vf", ",".join(parts)] if parts else []

        args = base + ["-i", self.input_path] + vf + [
            "-c:v", "jpeg2000", "-format", "jp2", "-q:v", str(q),
            self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_m4a(self, base: list[str]) -> None:
        # AAC audio in an MP4/M4A container — what iTunes/iOS expect.
        # Setting audio_codec=alac produces Apple Lossless instead (still .m4a).
        codec = (self.preset.get_setting("audio_codec") or "aac").lower()
        if codec == "alac":
            args = base + ["-i", self.input_path, "-vn", "-c:a", "alac"]
            args += self._channel_args() + self._audio_filter_args()
            args += ["-movflags", "+faststart", self.output_path]
            self._passes.append(_FFmpegPass(_("Conversion"), args))
            return
        bitrate = self.preset.get_setting_int("audio_bitrate", 155)
        q = _find_closest(_AAC_VBR_MAP, bitrate)
        args = base + ["-i", self.input_path, "-vn",
                       "-c:a", "aac", "-q:a", str(q)]
        args += self._channel_args() + self._audio_filter_args()
        args += ["-movflags", "+faststart", self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_aiff(self, base: list[str]) -> None:
        # AIFF — big-endian PCM, lossless. Mirrors the WAV builder.
        mode = (self.preset.get_setting("audio_encoding_mode") or "aiff16").lower()
        codec = _AIFF_CODEC_MAP.get(mode, "pcm_s16be")
        args = base + ["-i", self.input_path, "-vn", "-c:a", codec]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_wma(self, base: list[str]) -> None:
        # Windows Media Audio (WMA v2) in an ASF container.
        bitrate = self.preset.get_setting_int("audio_bitrate", 160)
        args = base + ["-i", self.input_path, "-vn",
                       "-c:a", "wmav2", "-b:a", f"{bitrate}k"]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_ac3(self, base: list[str]) -> None:
        # Dolby Digital (AC-3) — CBR, common for surround/home-theatre.
        bitrate = self.preset.get_setting_int("audio_bitrate", 192)
        args = base + ["-i", self.input_path, "-vn",
                       "-c:a", "ac3", "-b:a", f"{bitrate}k"]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_opus(self, base: list[str]) -> None:
        bitrate = self.preset.get_setting_int("audio_bitrate", 128)
        args = base + ["-i", self.input_path, "-vn",
                       "-c:a", "libopus", "-b:a", f"{bitrate}k"]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_mp3(self, base: list[str]) -> None:
        mode = self.preset.get_setting("audio_encoding_mode", "mp3vbr").lower()
        bitrate = self.preset.get_setting_int("audio_bitrate", 190)
        if mode == "mp3cbr":
            enc = ["-codec:a", "libmp3lame", "-b:a", f"{bitrate}k"]
        else:
            q = _find_closest(_MP3_VBR_MAP, bitrate)
            enc = ["-codec:a", "libmp3lame", "-q:a", str(q)]
        args = base + ["-i", self.input_path] + enc + self._channel_args()
        args += self._audio_filter_args()
        args += ["-id3v2_version", "3", "-write_id3v1", "1", self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_video(self, base: list[str]) -> None:
        """Dispatch mp4/mkv/mov encoding to the codec chosen by the preset.

        The container is the file extension; "video_codec" picks the codec so
        H.264 and H.265 (and AV1/ProRes) can all target .mp4/.mkv/.mov.
        """
        codec = (self.preset.get_setting("video_codec") or "h264").lower()
        if codec == "h265":
            codec = "hevc"

        # An unknown codec (typo, or a value from a newer version) must not be
        # silently encoded as H.264 and reported as the requested format.
        if codec not in _CODEC_CONTAINERS:
            raise RuntimeError(
                f"Unknown video codec '{codec}'. "
                f"Choose one of: {', '.join(sorted(_CODEC_CONTAINERS))}."
            )

        # Guard against codec/container combinations ffmpeg can't mux.
        allowed = _CODEC_CONTAINERS[codec]
        if self.output_type not in allowed:
            raise RuntimeError(
                f"{codec.upper()} video cannot be stored in a "
                f".{self.output_type} container; use "
                f"{' or '.join('.' + e for e in sorted(allowed))}."
            )

        if codec == "hevc":
            self._build_h26x(base, "hevc")
        elif codec == "av1":
            self._build_av1(base)
        elif codec == "prores":
            self._build_prores(base)
        else:
            self._build_h26x(base, "h264")

    def _build_h264(self, base: list[str]) -> None:
        # Retained for backward compatibility / explicit callers.
        self._build_h26x(base, "h264")

    def _build_h26x(self, base: list[str], family: str) -> None:
        """H.264 or H.265/HEVC encoding with optional NVENC/VAAPI acceleration.

        family: "h264" or "hevc". The CRF/QP quality knob and hw-accel plumbing
        are identical; only the encoder names (and the Apple hvc1 tag) differ.
        """
        vq = _quality_setting(self.preset, 28)
        speed = self.preset.get_setting("video_encoding_speed", "medium").lower()
        bitrate = self.preset.get_setting_int("audio_bitrate", 155)
        crf = max(0, min(51, 51 - vq))
        hw = self._hw_accel
        out_type = self.output_type

        sw_codec = "libx264" if family == "h264" else "libx265"
        nvenc_codec = "h264_nvenc" if family == "h264" else "hevc_nvenc"
        vaapi_codec = "h264_vaapi" if family == "h264" else "hevc_vaapi"
        # hvc1 tag makes HEVC play in QuickTime/Safari/Finder; only meaningful
        # for the MP4/MOV (ISO-BMFF) containers, not Matroska.
        tag = ["-tag:v", "hvc1"] if (family == "hevc" and out_type in ("mp4", "mov")) else []

        # Audio args (same regardless of hw mode)
        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            aac_q = _find_closest(_AAC_VBR_MAP, bitrate)
            audio = ["-c:a", "aac", "-qscale:a", str(aac_q)]

        # Video transform filter args (hw-aware)
        transform = self._transform_args(hw_mode=hw)
        vf = ["-vf", transform] if transform else []

        # Build codec-specific args based on hardware mode
        hw_input_args = []  # Args that go BEFORE -i

        if hw == "nvenc":
            # NVIDIA NVENC — ported from original C# CUDA path
            nvenc_preset = _NVENC_PRESET_MAP.get(speed, "p4")
            codec_args = ["-c:v", nvenc_codec,
                          "-preset", nvenc_preset,
                          "-rc", "constqp", "-qp", str(crf)]
            hw_input_args = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]

        elif hw == "vaapi":
            # VAAPI (AMD/Intel on Linux) — Linux replacement for AMF
            compression = _VAAPI_COMPRESSION_MAP.get(speed, 4)
            codec_args = ["-c:v", vaapi_codec,
                          "-compression_level", str(compression),
                          "-qp", str(crf)]
            hw_input_args = ["-vaapi_device", _vaapi_device(),
                             "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi"]
            # VAAPI needs hwupload in the filter chain
            vaapi_filters = "format=nv12,hwupload"
            if transform:
                vf = ["-vf", f"{vaapi_filters},{transform}"]
            else:
                vf = ["-vf", vaapi_filters]

        elif hw == "videotoolbox":
            # Apple VideoToolbox — macOS replacement for NVENC/VAAPI.
            # Frames stay in system memory (no -hwaccel_output_format), so the
            # regular software scale/rotate/format filters keep working; only
            # the encode itself runs on the media engine. VT has no speed
            # presets, and its constant-quality knob is 1-100 (higher =
            # better) instead of CRF, so map our 0-63 quality onto it.
            vt_codec = "h264_videotoolbox" if family == "h264" else "hevc_videotoolbox"
            vt_q = max(1, min(100, round(100 * (vq + 12) / 75)))
            codec_args = ["-c:v", vt_codec, "-q:v", str(vt_q)]
            hw_input_args = ["-hwaccel", "videotoolbox"]

        else:
            # Software encoding (default, always works)
            codec_args = ["-c:v", sw_codec, "-preset", speed, "-crf", str(crf)]

        # A target bitrate means the caller asked for a file of a given size,
        # and that is a different job from a given quality: the encoder has to
        # be told how many bits it may spend, and it spends them well only if
        # it has already seen the whole file. Hence two passes.
        #
        # Deliberately on the software encoder even when hardware acceleration
        # is on. NVENC and VideoToolbox rate control is tuned for latency, not
        # for landing on a size, and a "compress to 25 MB" that returns 34 MB
        # is a broken promise — where "encoded a bit slower" is not.
        target_kbps = self.preset.get_setting_int("video_bitrate", 0)
        if target_kbps > 0:
            # CBR audio, not the VBR the quality path uses: the size budget was
            # split between video and audio on the assumption that audio costs
            # `bitrate` kbps, and a VBR encoder that decides to spend half of
            # that makes the whole arithmetic a guess — the output lands well
            # under the target and the picture paid for it.
            cbr_audio = ["-an"]
            if self.preset.get_setting_bool("enable_audio", True):
                cbr_audio = ["-c:a", "aac", "-b:a", f"{bitrate}k"]
            self._two_pass_h26x(base, sw_codec, speed, target_kbps, tag, cbr_audio)
            return

        args = (base + hw_input_args + ["-i", self.input_path]
                + codec_args + tag + audio + vf + [self.output_path])
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _two_pass_h26x(self, base: list[str], codec: str, speed: str,
                       kbps: int, tag: list[str], audio: list[str]) -> None:
        """Two-pass encode at a fixed video bitrate.

        The analysis pass writes no file and encodes no audio — it only needs
        the picture — so it is much faster than the second, and pointing it at
        /dev/null keeps it from producing an output the caller would have to
        clean up. The scale/rotate filters do go on both passes: pass one is
        measuring the frames pass two will encode, and measuring different
        ones makes its statistics a guess.
        """
        # Beside the output, not in the input's directory: the input may sit on
        # a read-only volume or a network share, and the output directory is
        # already known writable because we are about to write there.
        logfile = os.path.join(
            os.path.dirname(self.output_path) or ".",
            f".fileconverter-{os.getpid()}-{id(self)}")

        transform = self._transform_args(hw_mode="off")
        vf = ["-vf", transform] if transform else []
        common = ["-c:v", codec, "-preset", speed, "-b:v", f"{kbps}k",
                  "-passlogfile", logfile]

        first = (base + ["-i", self.input_path] + common
                 + ["-pass", "1", "-an", "-f", "null"] + vf + [os.devnull])
        self._passes.append(_FFmpegPass(_("Analyzing"), first))

        second = (base + ["-i", self.input_path] + common + ["-pass", "2"]
                  + tag + audio + vf + [self.output_path])
        self._passes.append(_FFmpegPass(_("Conversion"), second,
                                        glob_to_delete=logfile + "*"))

    def _build_av1(self, base: list[str]) -> None:
        """AV1 via SVT-AV1 (software). Royalty-free, smaller than H.265."""
        vq = self.preset.get_setting_int("video_quality", 30)
        speed = self.preset.get_setting("video_encoding_speed", "medium").lower()
        bitrate = self.preset.get_setting_int("audio_bitrate", 155)
        crf = max(0, min(63, 63 - vq))
        preset_num = _SVTAV1_PRESET_MAP.get(speed, 6)

        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            aac_q = _find_closest(_AAC_VBR_MAP, bitrate)
            audio = ["-c:a", "aac", "-qscale:a", str(aac_q)]

        transform = self._transform_args()
        vf = ["-vf", transform] if transform else []
        args = (base + ["-i", self.input_path,
                        "-c:v", "libsvtav1", "-crf", str(crf), "-preset", str(preset_num)]
                + audio + vf + [self.output_path])
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_prores(self, base: list[str]) -> None:
        """Apple ProRes via prores_ks — intra-frame, edit-friendly mezzanine."""
        profile = self.preset.get_setting_int("prores_profile", 3)
        profile = max(0, min(_PRORES_PROFILE_MAX, profile))

        # PCM audio is the ProRes editing convention; -an if audio disabled.
        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            audio = ["-c:a", "pcm_s16le"]

        # No yuv420p pin — ProRes keeps its native 10-bit 4:2:2/4:4:4.
        transform = self._transform_args(pin_format=None)
        vf = ["-vf", transform] if transform else []
        args = (base + ["-i", self.input_path,
                        "-c:v", "prores_ks", "-profile:v", str(profile)]
                + audio + vf + [self.output_path])
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_ogg(self, base: list[str]) -> None:
        bitrate = self.preset.get_setting_int("audio_bitrate", 128)
        args = base + ["-i", self.input_path, "-vn"] + self._vorbis_audio(bitrate)
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_ogv(self, base: list[str]) -> None:
        if "libtheora" not in available_encoders():
            raise RuntimeError(
                "This ffmpeg build has no Theora encoder (libtheora), so OGV "
                "output is unavailable — Homebrew's ffmpeg dropped it. "
                "Convert to WebM instead."
            )
        vq = max(0, min(10, self.preset.get_setting_int("video_quality", 7)))
        bitrate = self.preset.get_setting_int("audio_bitrate", 128)
        vf = self._vf_args()
        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            audio = self._vorbis_audio(bitrate)
        args = base + ["-i", self.input_path,
                        "-codec:v", "libtheora", "-qscale:v", str(vq)] + audio + vf
        args += [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_wav(self, base: list[str]) -> None:
        mode = self.preset.get_setting("audio_encoding_mode", "wav16").lower()
        codec = _WAV_CODEC_MAP.get(mode, "pcm_s16le")
        args = base + ["-i", self.input_path, "-acodec", codec]
        args += self._channel_args() + self._audio_filter_args() + [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    def _build_webm(self, base: list[str]) -> None:
        vq = _quality_setting(self.preset, 30)
        bitrate = self.preset.get_setting_int("audio_bitrate", 128)
        crf = max(0, min(63, 63 - vq))
        if vq >= 63:
            enc = ["-lossless", "1"]
        else:
            enc = ["-crf", str(crf), "-b:v", "0"]
        vf = self._vf_args()
        audio = ["-an"]
        if self.preset.get_setting_bool("enable_audio", True):
            # WebM allows Vorbis or Opus — _vorbis_audio picks what this
            # ffmpeg build provides.
            audio = self._vorbis_audio(bitrate, allow_opus=True)
        args = base + ["-i", self.input_path, "-c:v", "libvpx-vp9"] + enc + audio + vf
        args += [self.output_path]
        self._passes.append(_FFmpegPass(_("Conversion"), args))

    # --- Execution ---
    def _convert(self) -> None:
        try:
            self._run_passes()
        except RuntimeError:
            if self._hw_accel != "off" and not self.cancel_requested:
                # Hardware encoding failed — fall back to software and retry
                self.user_state = _("HW failed, retrying with software...")
                self.progress = 0.0
                self._duration_seconds = 0.0
                self._hw_accel = "off"
                self._passes.clear()
                self._build_arguments()
                # Clean up any partial output from the failed attempt
                for p in self.output_paths:
                    if os.path.exists(p):
                        os.remove(p)
                self._run_passes()
            else:
                raise

    def _run_passes(self) -> None:
        ffmpeg = self._find_ffmpeg()
        files_to_clean = [p.file_to_delete for p in self._passes if p.file_to_delete]
        globs_to_clean = [p.glob_to_delete for p in self._passes if p.glob_to_delete]
        try:
            for i, p in enumerate(self._passes):
                if self.cancel_requested:
                    return
                self.user_state = p.name
                cmd = [ffmpeg] + p.arguments
                # Own process group so cancel kills ffmpeg and any child it
                # spawned, matching run_cancellable.
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    text=True, bufsize=1, env=system_env(),
                    start_new_session=True,
                )
                lower_priority(proc)
                last_lines = []
                self._recent_lines = last_lines
                try:
                    for line in proc.stderr:
                        if self.cancel_requested:
                            _kill_group(proc)
                            proc.wait()
                            return
                        last_lines.append(line.rstrip())
                        if len(last_lines) > 10:
                            last_lines.pop(0)
                        self._parse_output(last_lines[-1])
                    proc.wait()
                except Exception:
                    _kill_group(proc)
                    proc.wait()
                    raise
                finally:
                    # for-loop over proc.stderr can exit without closing it
                    # (cancel path); reclaim the fd promptly instead of at GC.
                    if proc.stderr and not proc.stderr.closed:
                        proc.stderr.close()

                if proc.returncode != 0 and not self.cancel_requested:
                    friendly = self._friendly_error()
                    if friendly:
                        raise RuntimeError(friendly)
                    err = "\n".join(last_lines)
                    raise RuntimeError(f"ffmpeg exited with code {proc.returncode}: {err}")
        finally:
            # Expanded here, not up front: the pass-log files are written by
            # the run we are cleaning up after, so there is nothing to match
            # until it has happened.
            for g in globs_to_clean:
                files_to_clean += glob.glob(g)
            for f in files_to_clean:
                if os.path.exists(f):
                    os.remove(f)
            tmpdir = getattr(self, "_tmpdir", None)
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
                self._tmpdir = None

    def _friendly_error(self) -> str:
        """Turn the last lines of ffmpeg's stderr into a message that says what
        is actually wrong, or "" if we don't recognise the failure.

        The common one: converting a silent video (a screen recording, a clip
        from a GIF) to MP3. ffmpeg's own last line is "Error opening output
        file x.mp3", which tells the user nothing — the useful line, "Output
        file does not contain any stream", came earlier.
        """
        lines = getattr(self, "_recent_lines", None) or []
        out_type = self.output_type
        kind = "audio" if out_type in _AUDIO_ONLY_OUTPUTS else "video"
        in_ext = os.path.splitext(self.input_path)[1].lstrip(".").upper() or "media"
        blob = "\n".join(lines)
        for needle, template in _FRIENDLY_ERRORS:
            if needle in blob:
                return template.format(kind=kind, in_ext=in_ext)
        return ""

    def _parse_output(self, line: str) -> None:
        m = _DURATION_RE.search(line)
        if m:
            h, mi, s, cs = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
            self._duration_seconds = h * 3600 + mi * 60 + s + cs / 100.0
            return

        if self._duration_seconds > 0:
            m = _PROGRESS_RE.search(line)
            if m:
                h, mi, s, cs = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
                current = h * 3600 + mi * 60 + s + cs / 100.0
                self.progress = min(current / self._duration_seconds, 0.99)
                return

        # Error detection (same logic as original, stripping file names to avoid false positives)
        clean = line.replace(self.input_path, "").replace(self.output_path, "")
        if any(k in clean for k in ("Exiting.", "Unsupported dimensions", "No such file or directory")):
            raise RuntimeError(self._friendly_error() or f"ffmpeg error: {line}")
        if "Error" in clean:
            if clean.startswith("Error while decoding stream") and "Invalid data found" in clean:
                return  # Normal for transport streams
            raise RuntimeError(self._friendly_error() or f"ffmpeg error: {line}")
