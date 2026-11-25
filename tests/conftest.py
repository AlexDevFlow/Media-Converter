"""Pytest fixtures: generate sample media once per session, isolate LibreOffice.

All conversion tests are integration tests against the real backends. Fixtures
that need a tool skip cleanly when it's absent, so the suite stays green on a
machine missing (say) LibreOffice.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile

# ── Redirect HOME before anything imports fileconverter ──────────────────────
#
# config.py resolves CONFIG_DIR at import time, from $XDG_CONFIG_HOME or
# $HOME. Test modules import fileconverter.config at *their* module level,
# which pytest executes during collection — before any fixture has run. A
# session fixture that sets HOME is therefore too late: by the time it runs,
# CONFIG_DIR is already bound to the developer's real ~/.config/fileconverter,
# and the suite spends the rest of the run reading their personal presets and
# saving over them. It did exactly that from v1.4.0 until this was noticed.
#
# conftest.py is imported before any test module, so here is early enough.
_TEST_HOME = tempfile.mkdtemp(prefix="fileconverter-test-home-")
os.environ["HOME"] = _TEST_HOME
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TEST_HOME, ".config")
atexit.register(shutil.rmtree, _TEST_HOME, True)

import pytest

import fcutil


@pytest.fixture(scope="session", autouse=True)
def isolated_home():
    """The throwaway HOME set up at import time, as a fixture.

    LibreOffice keeps its user profile under $HOME, so isolating it also means
    the suite never touches (or deadlocks against) a LibreOffice the user has
    open, and every run starts from a clean profile.
    """
    return _TEST_HOME


@pytest.fixture(autouse=True)
def english_messages():
    """Every test reads its messages in English, whatever the machine speaks.

    Several tests assert on the wording of an error, and the suite used to run
    in the system language: on an Italian desktop "re-encoded" is
    "ricodificato", and whether those tests passed depended on which other
    test had happened to set a language before them. A test about translation
    sets its own language inside the test, after this.
    """
    from fileconverter import i18n

    saved = i18n._translator
    i18n.init("en")
    yield
    i18n._translator = saved


@pytest.fixture(autouse=True)
def clean_config():
    """Each test starts from the shipped defaults.

    Tests that save settings would otherwise leave them for whatever runs next,
    which is how an ordering-dependent failure gets in: a preset one test adds
    is still there when another counts them.
    """
    from fileconverter.config import CONFIG_FILE

    if CONFIG_FILE.exists():
        CONFIG_FILE.unlink()
    yield


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                   check=True)


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("media")


@pytest.fixture(scope="session")
def sample_video(media_dir):
    """2s 320x240 test pattern, H.264 video + stereo AAC audio."""
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-shortest", "-c:v", "libx264", "-c:a", "aac", "-ac", "2",
            "-pix_fmt", "yuv420p", str(path))
    return str(path)


@pytest.fixture(scope="session")
def sample_audio(media_dir):
    """2s stereo sine WAV."""
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "tone.wav"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ac", "2", str(path))
    return str(path)


@pytest.fixture(scope="session")
def sample_tone_48k(media_dir):
    """4s mono 440 Hz sine at 48 kHz.

    48 kHz on purpose, not 44.1: the pitch filter scales the input's own sample
    rate, so a build that assumed 44100 would shift a 48 kHz file by the wrong
    ratio — and a 44.1 kHz fixture would never notice.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "tone48k.wav"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=48000",
            "-ac", "1", "-c:a", "pcm_s16le", str(path))
    return str(path)


@pytest.fixture(scope="session")
def sample_image(media_dir):
    """Single 320x240 PNG frame."""
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "still.png"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:duration=1",
            "-frames:v", "1", str(path))
    return str(path)


@pytest.fixture(scope="session")
def marked_image(media_dir):
    """100x60 black PNG with a red block in the top-left corner.

    Deliberately wider than it is tall, and marked in one corner only: both
    the rotation direction and the aspect handling are visible in the result.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "marked.png"
    _ffmpeg("-f", "lavfi", "-i", "color=black:s=100x60:d=1",
            "-vf", "drawbox=x=0:y=0:w=20:h=12:color=red:t=fill",
            "-frames:v", "1", str(path))
    return str(path)


@pytest.fixture(scope="session")
def marked_video(media_dir):
    """2s 640x360 clip, red block top-left, with audio.

    640x360 is under 720p on purpose: the Scale 720p tests need a source the
    "never upscale" rule applies to, and a separate tall source covers the
    downscaling side.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "marked.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=black:s=640x360:d=2:r=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-vf", "drawbox=x=0:y=0:w=120:h=70:color=red:t=fill",
            "-shortest", "-c:v", "libx264", "-c:a", "aac",
            "-pix_fmt", "yuv420p", str(path))
    return str(path)


@pytest.fixture(scope="session")
def tall_video(media_dir):
    """2s 1920x1440 clip — 4:3, above 1080p.

    4:3 rather than 16:9 so a "scale to 720p" that stretched to a fixed
    1280x720 would be caught by the aspect-ratio assertion.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "tall.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=1920x1440:rate=10:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path))
    return str(path)


@pytest.fixture(scope="session")
def heavy_video(media_dir):
    """6s 1280x720 encoded at crf 14 with a fat audio track.

    Deliberately over-encoded: a source already compressed to within an inch of
    its life cannot be compressed further, and the test would then be measuring
    nothing.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "heavy.mkv"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=6",
            "-f", "lavfi", "-i", "sine=d=6",
            "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "256k", "-shortest", str(path))
    return str(path)


@pytest.fixture(scope="session")
def detailed_video(media_dir):
    """6s 640x360 of testsrc2 — noisy enough to actually cost bits.

    testsrc is a flat pattern that x264 encodes to almost nothing whatever
    bitrate it is given, so a size-target test against it measures the encoder
    declining to spend its budget rather than the budget being right.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "detailed.mkv"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6",
            "-f", "lavfi", "-i", "sine=d=6",
            "-c:v", "libx264", "-crf", "10", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-shortest", str(path))
    return str(path)


@pytest.fixture(scope="session")
def heavy_image(media_dir):
    """1600x1200 JPEG at maximum quality — room to compress."""
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "heavy.jpg"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=1600x1200:rate=1:duration=1",
            "-frames:v", "1", "-q:v", "1", str(path))
    return str(path)


@pytest.fixture(scope="session")
def noisy_audio(media_dir):
    """8s of stereo pink noise at 320 kbps.

    Noise, not a tone: a pure sine encodes to almost nothing whatever bitrate
    you ask for, so every compression level would come out the same size and
    the test would pass without testing anything.
    """
    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    path = media_dir / "noise.mp3"
    _ffmpeg("-f", "lavfi", "-i", "anoisesrc=d=8:c=pink:a=0.5", "-ac", "2",
            "-c:a", "libmp3lame", "-b:a", "320k", str(path))
    return str(path)


@pytest.fixture(scope="session")
def sample_pdf2(media_dir):
    """A normal-sized 2-page PDF. Skips if the environment can't rasterize PDFs
    (ImageMagick/ghostscript resource limits)."""
    if not (fcutil.HAS_IMAGEMAGICK and fcutil.HAS_FFMPEG):
        pytest.skip("imagemagick + ffmpeg required")
    import shutil
    a, b = media_dir / "pg_a.png", media_dir / "pg_b.png"
    _ffmpeg("-f", "lavfi", "-i", "color=red:s=200x150:d=1", "-frames:v", "1", str(a))
    _ffmpeg("-f", "lavfi", "-i", "color=blue:s=200x150:d=1", "-frames:v", "1", str(b))
    convert = shutil.which("convert") or shutil.which("magick")
    pdf = media_dir / "two.pdf"
    # Set density so the PDF page size is sane (raw lavfi PNGs have density 1,
    # which would make a 200-inch page that blows past ImageMagick's limits).
    #
    # No check=True: an ImageMagick policy that refuses PDF fails here, one
    # line above the skip that anticipates exactly that. Raising would error
    # the tests instead of skipping them — and now that the suite gates the
    # release build, error the release too.
    made = subprocess.run([convert, "-density", "96", "-units", "PixelsPerInch",
                           str(a), str(b), "-density", "96", str(pdf)],
                          capture_output=True, text=True)
    if made.returncode != 0 or not pdf.exists():
        pytest.skip("environment cannot write PDF (ImageMagick/ghostscript policy)")
    probe = media_dir / "_probe.png"
    r = subprocess.run([convert, "-density", "150", f"{pdf}[0]", str(probe)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not probe.exists():
        pytest.skip("environment cannot rasterize PDF (ImageMagick/ghostscript)")
    return str(pdf)


@pytest.fixture(scope="session")
def sample_docx(media_dir):
    """A real .docx, built once from a plain-text Writer source via LibreOffice.

    Built from .txt rather than .html on purpose: LibreOffice opens HTML in Web
    mode, where the Writer docx export filter isn't available.
    """
    if not fcutil.HAS_LIBREOFFICE:
        pytest.skip("libreoffice not available")
    src = media_dir / "writer_src.txt"
    src.write_text("Heading\nBody with accents caffè €, and 日本語.\n", encoding="utf-8")
    job = fcutil.run_conversion(media_dir / "_mkdocx", str(src), "docx",
                                input_types=["txt"])
    if job.state.value != "done":
        pytest.skip(f"could not build docx sample: {job.error_message}")
    return job.output_path


@pytest.fixture(scope="session")
def sample_xlsx(media_dir):
    """A real .xlsx spreadsheet, produced once from a CSV via LibreOffice."""
    if not fcutil.HAS_LIBREOFFICE:
        pytest.skip("libreoffice not available")
    csv = media_dir / "sheet.csv"
    csv.write_text('name,score\nAlice,10\n"Bob, Jr",20\nCarol,30\n', encoding="utf-8")
    job = fcutil.run_conversion(media_dir / "_mkxlsx", str(csv), "xlsx",
                                input_types=["csv"])
    if job.state.value != "done":
        pytest.skip(f"could not build xlsx sample: {job.error_message}")
    return job.output_path
