"""Regressions found while checking v1.5.0 before it went out.

Each group is one defect: a phone video stretched by Scale and by the compress
resolution cap, a target size nothing verified, a multi-page PDF read as one
page by a newer ImageMagick, and a compression dialog that was blank or absent
on a Mac without a working tkinter.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

import fcutil
from fileconverter import compress
from fileconverter.config import load_settings
from fileconverter.jobs import ffmpeg as ff
from fileconverter.jobs import imagemagick as im
from fileconverter.jobs.base import ConversionState
from fileconverter.jobs.factory import create_job
from fileconverter.presets import ConversionPreset

needs_ffmpeg = pytest.mark.skipif(
    not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE), reason="ffmpeg + ffprobe required")


def _shipped(name):
    for preset in load_settings().presets:
        if preset.name == name:
            return preset
    raise AssertionError(f"no shipped preset named {name!r}")


# --- A phone video is portrait, whatever its stored frames say ---------------

@pytest.fixture(scope="session")
def phone_video(media_dir):
    """1920x1080 frames flagged "show turned 90 degrees": a phone held upright.

    Players, and ffmpeg's filters, see 1080x1920. Skips where this ffmpeg
    cannot write the flag (-display_rotation arrived in 6.0).
    """
    if not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE):
        pytest.skip("ffmpeg + ffprobe required")
    flat = media_dir / "phone-flat.mp4"
    path = media_dir / "phone.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=10:duration=2",
         "-f", "lavfi", "-i", "sine=d=2", "-shortest",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(flat)], check=True)
    made = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-display_rotation", "90", "-i", str(flat), "-c", "copy", str(path)],
        capture_output=True, text=True)
    if made.returncode != 0 or not path.exists():
        pytest.skip("this ffmpeg cannot write a rotation flag")
    geometry = ff.probe_video_geometry(str(path))
    if not geometry or geometry[2] not in (90, 270):
        pytest.skip("this ffmpeg did not keep the rotation flag")
    return str(path)


def test_dimensions_are_the_ones_a_player_shows(phone_video):
    w, h, rotation = ff.probe_video_geometry(phone_video)
    assert (w, h) == (1920, 1080)
    assert rotation in (90, 270)
    assert ff.probe_video_dims(phone_video) == (1080, 1920)
    assert ff.probe_rotation(phone_video) == rotation


def test_an_unrotated_video_reports_no_rotation(tall_video):
    assert ff.probe_video_geometry(tall_video) == (1920, 1440, 0)
    assert ff.probe_rotation(tall_video) == 0


def test_an_unreadable_file_has_no_geometry(tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    assert ff.probe_video_geometry(str(junk)) is None
    assert ff.probe_video_dims(str(junk)) is None
    assert ff.probe_rotation(str(junk)) == 0


def test_720p_of_a_phone_video_is_720_wide(phone_video):
    """The short side carries the name. Read as a height it would be 406x720."""
    job = create_job(_shipped("Scale 720p/To Mp4"), phone_video)
    assert job._scale_to_height() == (720, 1280)


@needs_ffmpeg
def test_scaling_a_phone_video_does_not_stretch_it(tmp_path, phone_video):
    """The stored 1920x1080 used to give scale=1280:720, applied to frames
    ffmpeg had already turned upright: a portrait clip squashed to landscape."""
    src = tmp_path / "phone.mp4"
    shutil.copy(phone_video, src)
    job = create_job(_shipped("Scale 720p/To Mp4"), str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)
    assert ff.probe_video_dims(job.output_path) == (720, 1280)


def test_a_portrait_clip_no_bigger_than_the_target_is_left_alone(phone_video):
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              settings={"video_scale_to_height": 1080})
    assert create_job(preset, phone_video)._scale_to_height() is None


def test_the_resolution_advice_is_the_same_for_a_clip_held_upright():
    landscape = compress.suggested_max_height(600, 1920, 1080)
    portrait = compress.suggested_max_height(600, 1080, 1920)
    assert landscape == portrait != 0


def _nvenc_arguments(preset, src):
    job = ff.FFmpegJob(preset, src, hw_accel="nvenc")
    job.prepare()
    return job._passes[0].arguments


def test_nvenc_takes_a_phone_video_off_the_card_to_turn_it(phone_video):
    """Frames left on the GPU cannot be rotated, so the flag was dropped and
    the video came out on its side. The encode still runs on NVENC."""
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-nv", settings={})
    args = _nvenc_arguments(preset, phone_video)
    assert "h264_nvenc" in args
    assert "-hwaccel_output_format" not in args
    assert not any("scale_cuda" in a for a in args)


def test_nvenc_takes_the_frames_off_the_card_for_a_rotating_preset(tall_video):
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-nv",
                              settings={"video_rotation": 90})
    args = _nvenc_arguments(preset, tall_video)
    assert "h264_nvenc" in args
    assert "-hwaccel_output_format" not in args
    assert any("transpose=1" in a for a in args)


def test_nvenc_keeps_an_ordinary_video_on_the_card(tall_video):
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-nv", settings={})
    args = _nvenc_arguments(preset, tall_video)
    assert args[args.index("-hwaccel_output_format") + 1] == "cuda"
    assert any("scale_cuda" in a for a in args)


# --- A target size is measured, not assumed ----------------------------------

def test_a_custom_compression_carries_the_size_it_was_asked_for(tmp_path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"\0" * 5_000_000)
    preset = compress.build_preset(level="balanced", target_mb=2.0,
                                   duration_s=60, input_path=str(src))
    assert preset.get_setting_float("target_size_mb") == 2.0
    quality_only = compress.build_preset(level="balanced", input_path=str(src))
    assert quality_only.get_setting_float("target_size_mb", 0.0) == 0.0


def test_a_correction_moves_the_cap_with_the_bitrate():
    args = ["-b:v", "900k", "-maxrate", "900k", "-bufsize", "1800k", "out.mp4"]
    assert ff._with_bitrate(args, 400) == [
        "-b:v", "400k", "-maxrate", "400k", "-bufsize", "800k", "out.mp4"]
    assert ff._with_bitrate(["-b:v", "900k", "-pass", "2"], 400) == [
        "-b:v", "400k", "-pass", "2"]


def _sized_job(tmp_path, src, *, kbps, target_mb):
    local = tmp_path / ("clip" + os.path.splitext(src)[1])
    shutil.copy(src, local)
    preset = ConversionPreset(
        name="X", output_type="mp4", input_types=["mkv", "mp4"],
        output_template="(p)(f)-sized",
        settings={"video_bitrate": kbps, "target_size_mb": target_mb,
                  "audio_bitrate": 64})
    job = create_job(preset, str(local))
    job.prepare()
    return job, local


@needs_ffmpeg
def test_a_result_over_the_target_is_encoded_again_until_it_fits(tmp_path, detailed_video):
    """A bitrate four times what the size allows stands in for footage the
    encoder overshoots on: the first result is far over, and nothing used to
    look."""
    job, _src = _sized_job(tmp_path, detailed_video, kbps=1600, target_mb=0.3)
    runs = []
    real = job._run_pass
    job._run_pass = lambda ffmpeg, p: (runs.append(p.arguments), real(ffmpeg, p))[1]
    job.run()
    fcutil.assert_done(job)
    assert os.path.getsize(job.output_path) <= 0.3 * 1e6
    assert len(runs) >= 3, "the second pass was never repeated"
    rates = [a[a.index("-b:v") + 1] for a in runs[1:]]
    assert rates[0] == "1568k" and rates[-1] != rates[0]     # 2% under, then lower
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".fileconverter-")]


@needs_ffmpeg
def test_a_result_inside_the_target_is_not_encoded_again(tmp_path, detailed_video):
    job, _src = _sized_job(tmp_path, detailed_video, kbps=300, target_mb=50)
    runs = []
    real = job._run_pass
    job._run_pass = lambda ffmpeg, p: (runs.append(p.arguments), real(ffmpeg, p))[1]
    job.run()
    fcutil.assert_done(job)
    assert len(runs) == 2


@needs_ffmpeg
def test_a_size_nothing_can_reach_is_reported_and_the_file_kept(tmp_path, detailed_video):
    """1 KB of a six-second clip does not exist. Saying "done" would be false,
    and deleting the closest attempt would leave the user with less."""
    job, src = _sized_job(tmp_path, detailed_video, kbps=200, target_mb=0.001)
    job.run()
    assert job.state == ConversionState.FAILED
    assert "0.001 MB" in job.error_message and "kept" in job.error_message
    assert os.path.getsize(job.output_path) > 0
    assert os.path.exists(src), "the original must survive a missed target"


@needs_ffmpeg
def test_a_missed_target_never_archives_or_deletes_the_original(tmp_path, detailed_video):
    job, src = _sized_job(tmp_path, detailed_video, kbps=200, target_mb=0.001)
    job.preset.input_post_action = "delete"
    job.run()
    assert job.state == ConversionState.FAILED
    assert os.path.exists(src)


@needs_ffmpeg
def test_two_pass_giving_up_falls_back_to_a_capped_single_pass(tmp_path, detailed_video):
    """x264 refuses a second pass it knows cannot meet the bitrate, and the
    user got "2pass curve failed to converge" instead of a file."""
    job, _src = _sized_job(tmp_path, detailed_video, kbps=300, target_mb=50)
    runs = []
    real = job._run_pass

    def run_pass(ffmpeg, p):
        runs.append(p.arguments)
        if "-pass" in p.arguments and p.arguments[p.arguments.index("-pass") + 1] == "2":
            raise RuntimeError("ffmpeg error: [libx264] Error: 2pass curve failed to converge")
        real(ffmpeg, p)

    job._run_pass = run_pass
    job.run()
    fcutil.assert_done(job)
    capped = runs[-1]
    assert "-pass" not in capped and "-passlogfile" not in capped
    assert capped[capped.index("-maxrate") + 1] == "294k"     # 2% under 300
    assert capped[capped.index("-bufsize") + 1] == "588k"
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".fileconverter-")]


@needs_ffmpeg
def test_any_other_failure_of_the_second_pass_is_not_retried(tmp_path, detailed_video):
    job, _src = _sized_job(tmp_path, detailed_video, kbps=300, target_mb=50)
    runs = []
    real = job._run_pass

    def run_pass(ffmpeg, p):
        runs.append(p.arguments)
        if "-pass" in p.arguments and p.arguments[p.arguments.index("-pass") + 1] == "2":
            raise RuntimeError("the disk is full")
        real(ffmpeg, p)

    job._run_pass = run_pass
    job.run()
    assert job.state == ConversionState.FAILED
    assert job.error_message == "the disk is full"
    assert len(runs) == 2
    assert not os.path.exists(job.output_path)


# --- A PDF has as many pages as it has, whatever identify says ---------------

HAS_PAGE_COUNTER = bool(shutil.which("gs") or shutil.which("pdfinfo"))


@pytest.mark.skipif(not HAS_PAGE_COUNTER, reason="ghostscript or pdfinfo required")
def test_pages_are_counted_without_trusting_identify(sample_pdf2, monkeypatch):
    """ImageMagick 7.1.2 reads only the first page of a PDF unless one is
    named, so identify answers 1 for every document."""
    monkeypatch.setattr(im, "_pages_from_identify", lambda *a: 1)
    assert im.count_pdf_pages(sample_pdf2, "magick") == 2


@pytest.mark.skipif(not HAS_PAGE_COUNTER, reason="ghostscript or pdfinfo required")
@pytest.mark.parametrize("name", ["we (ird).pdf", "quo'te \"d\".pdf",
                                  "back\\slash.pdf", "caffè 日本語.pdf"])
def test_pages_are_counted_whatever_the_file_is_called(tmp_path, sample_pdf2, name):
    odd = tmp_path / name
    shutil.copy(sample_pdf2, odd)
    assert im.count_pdf_pages(str(odd), "magick") == 2


def test_a_file_nothing_can_count_is_one_page(tmp_path):
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf")
    assert im.count_pdf_pages(str(junk), "magick") == 1


def test_identify_is_the_fallback_when_nothing_else_is_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(im, "_pages_from_ghostscript", lambda p: None)
    monkeypatch.setattr(im, "_pages_from_pdfinfo", lambda p: None)
    monkeypatch.setattr(im, "_pages_from_identify", lambda p, c: 7)
    assert im.count_pdf_pages(str(tmp_path / "x.pdf"), "convert") == 7


# --- The compression dialog on a Mac without a working tkinter ---------------

from fileconverter.ui import compress_window_osa as osa  # noqa: E402


def _files(*specs):
    return [{"path": path, "size_mb": size, "duration": duration,
             "width": 1280, "height": 720} for path, size, duration in specs]


class _Answers:
    """Stands in for osascript: hands back scripted answers, records the asks."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def __call__(self, script, *args):
        self.asked.append((script, args))
        return self.answers.pop(0)


def test_megabytes_are_read_the_way_people_write_them():
    assert osa.parse_megabytes("25") == 25.0
    assert osa.parse_megabytes(" 2,5 ") == 2.5
    for bad in ("", "abc", "0", "-3", "inf", "nan"):
        assert osa.parse_megabytes(bad) is None


def test_choosing_a_level_asks_one_question():
    ask = _Answers("Strong")
    assert osa.choose(_files(("/v/a.mp4", 40.0, 60.0)), ask=ask) == ("strong", None)
    assert len(ask.asked) == 1


def test_cancelling_either_question_cancels():
    assert osa.choose(_files(("/v/a.mp4", 40.0, 60.0)), ask=_Answers("")) is None
    ask = _Answers("To a target size", "")
    assert osa.choose(_files(("/v/a.mp4", 40.0, 60.0)), ask=ask) is None


def test_a_size_that_is_not_a_number_is_asked_again():
    ask = _Answers("To a target size", "lots", "", "8,5")
    assert osa.choose(_files(("/v/a.mp4", 40.0, 60.0)), ask=ask) == ("balanced", 8.5)
    scripts = [script for script, _args in ask.asked]
    assert scripts == [osa._CHOOSE, osa._ASK, osa._ALERT, osa._ASK]
    # The second ask starts from what was typed, not from the default again.
    assert ask.asked[3][1][2] == "lots"


def test_file_names_travel_as_arguments_never_inside_the_script():
    """A name with a quote in it must not be able to end the string and run."""
    for script in osa.SCRIPTS.values():
        assert "argv" in script
        assert "{" not in script.replace("{item", "")


def test_a_target_plans_only_the_files_it_can_shrink(tmp_path):
    big, small, song = tmp_path / "big.mp4", tmp_path / "small.mp4", tmp_path / "a.mp3"
    big.write_bytes(b"\0" * 9_000_000)
    small.write_bytes(b"\0" * 1_000_000)
    song.write_bytes(b"\0" * 9_000_000)
    files = _files((str(big), 9.0, 30.0), (str(small), 1.0, 30.0),
                   (str(song), 9.0, 30.0))
    todo, presets = osa.plan(files, "balanced", 4.0)
    assert [f["path"] for f in todo] == [str(big)]
    assert presets[0].get_setting_float("target_size_mb") == 4.0
    assert presets[0].get_setting_int("video_bitrate") > 0


def test_a_quality_compression_plans_every_file(tmp_path):
    clip, song = tmp_path / "c.mp4", tmp_path / "a.mp3"
    clip.write_bytes(b"\0" * 100)
    song.write_bytes(b"\0" * 100)
    todo, presets = osa.plan(_files((str(clip), 9.0, 30.0), (str(song), 3.0, 30.0)),
                             "light", None)
    assert len(todo) == len(presets) == 2
    assert all(p.get_setting_int("video_bitrate", 0) == 0 for p in presets)


def test_nothing_to_do_is_a_sentence_not_a_crash(tmp_path):
    small = tmp_path / "small.mp4"
    small.write_bytes(b"\0" * 1_000_000)
    with pytest.raises(ValueError, match="already smaller"):
        osa.plan(_files((str(small), 1.0, 30.0)), "balanced", 4.0)
    song = tmp_path / "a.mp3"
    song.write_bytes(b"\0" * 9_000_000)
    with pytest.raises(ValueError, match="MP4, MKV and MOV"):
        osa.plan(_files((str(song), 9.0, 30.0)), "balanced", 4.0)


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("osacompile"),
                    reason="macOS only")
@pytest.mark.parametrize("name", sorted(osa.SCRIPTS))
def test_the_applescript_compiles(tmp_path, name):
    made = subprocess.run(
        ["osacompile", "-o", str(tmp_path / f"{name}.scpt"), "-e", osa.SCRIPTS[name]],
        capture_output=True, text=True)
    assert made.returncode == 0, made.stderr


def test_a_mac_without_tkinter_gets_the_system_dialogs(monkeypatch):
    from fileconverter import ui

    seen = []
    monkeypatch.setattr(ui.sys, "platform", "darwin")
    monkeypatch.setattr(ui, "_try_gtk", lambda *a: (_ for _ in ()).throw(
        ui.UINotAvailable("no gtk")))
    monkeypatch.setattr(ui, "_try_tk", lambda *a: (_ for _ in ()).throw(
        ui.UINotAvailable("tkinter not available")))
    monkeypatch.setattr(ui, "_try_system_dialogs", lambda files: seen.append(files))
    ui.run_compress_auto(["a.mp4"])
    assert seen == [["a.mp4"]]


def test_linux_never_reaches_for_the_mac_dialogs(monkeypatch):
    from fileconverter import ui

    monkeypatch.setattr(ui.sys, "platform", "linux")
    monkeypatch.setattr(ui, "_try_gtk", lambda *a: (_ for _ in ()).throw(
        ui.UINotAvailable("no gtk")))
    monkeypatch.setattr(ui, "_try_tk", lambda *a: (_ for _ in ()).throw(
        ui.UINotAvailable("no tk")))
    monkeypatch.setattr(ui, "_try_system_dialogs",
                        lambda files: pytest.fail("macOS dialogs on Linux"))
    with pytest.raises(ui.UINotAvailable):
        ui.run_compress_auto(["a.mp4"])


def test_tk_8_5_on_a_mac_is_refused_instead_of_opening_a_blank_window(monkeypatch):
    tkinter = pytest.importorskip("tkinter", reason="tkinter not installed")
    from fileconverter import ui

    monkeypatch.setattr(ui.sys, "platform", "darwin")
    monkeypatch.setattr(tkinter, "TkVersion", 8.5)
    with pytest.raises(ui.UINotAvailable, match="blank"):
        ui._try_tk("compress", ["a.mp4"])


# --- Done means there is a file, and the file is what was asked for ----------

needs_magick = pytest.mark.skipif(not fcutil.HAS_IMAGEMAGICK, reason="imagemagick required")
MAGICK = shutil.which("magick") or shutil.which("convert")


def _frames(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    return int(out.stdout.strip().splitlines()[0])


@needs_magick
@pytest.mark.parametrize("name", ["layers.psd", "pages.tiff"])
def test_an_image_with_several_pictures_in_it_still_writes_the_file_it_names(tmp_path, name):
    """ImageMagick wrote layers-0.png, layers-1.png, layers-2.png, the job
    reported layers.png, and no such file existed."""
    src = tmp_path / "in" / name
    src.parent.mkdir()
    made = subprocess.run([MAGICK, "-size", "64x64", "xc:red", "xc:green", "xc:blue",
                           str(src)], capture_output=True, text=True)
    if made.returncode != 0 or not src.exists():
        pytest.skip(f"this ImageMagick cannot write {name}")
    job = fcutil.run_conversion(tmp_path / "out", str(src), "png")
    fcutil.assert_done(job)
    produced = sorted(p.name for p in (tmp_path / "out").iterdir()
                      if p.suffix == ".png")
    assert produced == [os.path.basename(job.output_path)]


@needs_ffmpeg
@needs_magick
def test_an_animated_gif_converted_to_gif_keeps_its_frames(tmp_path):
    src = tmp_path / "anim.gif"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=s=160x120:r=10:d=1", str(src)], check=True)
    assert _frames(src) > 1
    job = fcutil.run_conversion(tmp_path / "out", str(src), "gif",
                                settings={"video_scale": 0.5,
                                          "video_frames_per_second": 10})
    fcutil.assert_done(job)
    assert _frames(job.output_path) > 1, "only the first frame survived"


@needs_ffmpeg
def test_a_song_with_error_in_its_title_converts(tmp_path):
    """ffmpeg prints the input's tags, and any line containing "Error" was
    taken for a failure."""
    src = tmp_path / "meta.mp3"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=d=1", "-metadata", "title=Trial and Error",
                    "-metadata", "artist=Error: None", "-c:a", "libmp3lame", str(src)],
                   check=True)
    job = fcutil.run_conversion(tmp_path / "out", str(src), "flac")
    fcutil.assert_done(job)


@needs_ffmpeg
def test_a_real_failure_still_names_its_reason(tmp_path):
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"this is not audio at all" * 50)
    job = fcutil.run_conversion(tmp_path / "out", str(junk), "wav")
    assert job.state == ConversionState.FAILED
    assert job.error_message and "exited with code" not in job.error_message


@pytest.fixture
def song_with_cover(tmp_path):
    if not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE):
        pytest.skip("ffmpeg + ffprobe required")
    cover, song = tmp_path / "cover.jpg", tmp_path / "song.mp3"
    run = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    subprocess.run(run + ["-f", "lavfi", "-i", "testsrc2=s=600x600:d=1", "-frames:v", "1",
                          str(cover)], check=True)
    subprocess.run(run + ["-f", "lavfi", "-i", "sine=d=2", "-i", str(cover),
                          "-map", "0:a", "-map", "1:v", "-c:a", "libmp3lame",
                          "-b:a", "192k", "-c:v", "copy",
                          "-disposition:v", "attached_pic", "-id3v2_version", "3",
                          str(song)], check=True)
    return str(song)


@pytest.mark.parametrize("out_type", ["mp3", "flac"])
def test_cover_art_is_passed_through_not_turned_into_a_png(tmp_path, song_with_cover, out_type):
    """ffmpeg's default re-encodes the cover as PNG: a 160 KB JPEG became
    260 KB, and compressing a tagged MP3 made it bigger."""
    job = fcutil.run_conversion(tmp_path / "out", song_with_cover, out_type,
                                settings={"audio_bitrate": 128})
    fcutil.assert_done(job)
    assert fcutil.codec_name(job.output_path, "video") == "mjpeg"
    assert fcutil.has_stream(job.output_path, "audio")


@needs_ffmpeg
@pytest.mark.parametrize("out_type", ["mp3", "flac"])
def test_a_video_still_becomes_audio_only(tmp_path, sample_video, out_type):
    job = fcutil.run_conversion(tmp_path / "out", sample_video, out_type)
    fcutil.assert_done(job)
    assert not fcutil.has_stream(job.output_path, "video")


def _compress_preset(**settings):
    from fileconverter.presets import SAME_AS_INPUT
    return ConversionPreset(name="Compress/Test", output_type=SAME_AS_INPUT,
                            input_types=["jpg", "mp3", "mp4"],
                            output_template="(p)(f)", settings=settings)


@needs_magick
@needs_ffmpeg
def test_a_compression_that_makes_the_file_bigger_is_not_called_done(tmp_path):
    """A JPEG already saved at low quality, compressed at a higher one: the
    result was a larger "photo (2).jpg" beside the original, reported Done."""
    src = tmp_path / "photo.jpg"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=640x480:d=1", "-frames:v", "1", "-q:v", "31",
                    str(src)], check=True)
    before = src.read_bytes()
    job = create_job(_compress_preset(image_quality=95, must_be_smaller=True), str(src))
    job.prepare()
    job.run()
    assert job.state == ConversionState.FAILED
    assert "already smaller" in job.error_message
    assert sorted(p.name for p in tmp_path.iterdir()) == ["photo.jpg"]
    assert src.read_bytes() == before


@needs_magick
@needs_ffmpeg
def test_a_bigger_file_is_fine_when_the_preset_did_not_ask_for_smaller(tmp_path):
    src = tmp_path / "photo.jpg"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=640x480:d=1", "-frames:v", "1", "-q:v", "31",
                    str(src)], check=True)
    job = create_job(_compress_preset(image_quality=95), str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)


def test_a_backend_that_says_done_and_wrote_nothing_is_a_failure(tmp_path):
    from fileconverter.jobs.base import ConversionJob

    class Liar(ConversionJob):
        def _convert(self):
            pass

    src = tmp_path / "a.txt"
    src.write_text("x")
    job = Liar(ConversionPreset(name="X", output_type="png", input_types=["txt"],
                                output_template="(p)(f)"), str(src))
    job.prepare()
    job.run()
    assert job.state == ConversionState.FAILED
    assert "wrote no file" in job.error_message


def test_a_pdf_page_is_turned_by_the_rotate_presets(tmp_path, sample_pdf2):
    plain = fcutil.run_conversion(tmp_path / "plain", sample_pdf2, "png",
                                  input_types=["pdf"])
    turned = fcutil.run_conversion(tmp_path / "turned", sample_pdf2, "png",
                                   settings={"image_rotation": 90}, input_types=["pdf"])
    fcutil.assert_done(plain)
    fcutil.assert_done(turned)
    w, h = fcutil.image_dims(plain.output_paths[0])
    assert fcutil.image_dims(turned.output_paths[0]) == (h, w)


@needs_magick
def test_a_percent_sign_in_the_name_reaches_the_disk_unchanged(tmp_path, sample_image):
    """ImageMagick expands %d in the name it writes to: "100%done.png" came
    out as "1000one.jpg" while the job reported the name it had asked for."""
    job = fcutil.run_conversion(tmp_path / "out", sample_image, "jpg",
                                dest_name="100%done.png")
    fcutil.assert_done(job)
    assert os.path.basename(job.output_path) == "100%done.jpg"


@needs_ffmpeg
def test_two_pass_logs_are_removed_from_a_folder_with_brackets_in_its_name(tmp_path, detailed_video):
    """The cleanup pattern was a glob, and "[2024]" in a glob is a character
    class: it matched nothing and the logs stayed in the user's folder."""
    folder = tmp_path / "[2024] trip"
    folder.mkdir()
    job, _src = _sized_job(folder, detailed_video, kbps=300, target_mb=50)
    job.run()
    fcutil.assert_done(job)
    assert not [f for f in os.listdir(folder) if f.startswith(".fileconverter-")]


@pytest.fixture
def surround_audio(tmp_path):
    if not (fcutil.HAS_FFMPEG and fcutil.encoder_available("ac3")):
        pytest.skip("ffmpeg with ac3 required")
    path = tmp_path / "side.ac3"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "anullsrc=cl=5.1(side):r=48000:d=1", "-c:a", "ac3", str(path)],
                   check=True)
    return str(path)


def test_film_surround_converts_to_opus(tmp_path, surround_audio):
    """libopus refuses the 5.1(side) layout AC-3 carries, outright."""
    if not fcutil.encoder_available("libopus"):
        pytest.skip("libopus required")
    job = fcutil.run_conversion(tmp_path / "out", surround_audio, "opus")
    fcutil.assert_done(job)
    assert fcutil.channels(job.output_path) == 6


def test_opus_keeps_tempo_and_layout_in_one_filter_chain(tmp_path, surround_audio):
    preset = ConversionPreset(name="X", output_type="opus", input_types=["ac3"],
                              output_template="(p)(f)",
                              settings={"audio_tempo": 1.25})
    job = create_job(preset, surround_audio)
    job.prepare()
    args = job._passes[0].arguments
    assert args.count("-filter:a") == 1
    chain = args[args.index("-filter:a") + 1]
    assert "atempo" in chain and chain.endswith(ff._OPUS_LAYOUTS)


def test_film_surround_converts_to_wma_as_stereo(tmp_path, surround_audio):
    if not fcutil.encoder_available("wmav2"):
        pytest.skip("wmav2 required")
    job = fcutil.run_conversion(tmp_path / "out", surround_audio, "wma")
    fcutil.assert_done(job)
    assert fcutil.channels(job.output_path) == 2


@needs_ffmpeg
def test_a_turn_by_any_angle_gives_a_size_h264_accepts(tmp_path, sample_video):
    job = fcutil.run_conversion(tmp_path / "out", sample_video, "mp4",
                                settings={"video_rotation": 33,
                                          "video_encoding_speed": "ultrafast"})
    fcutil.assert_done(job)
    w, h = fcutil.video_dims(job.output_path)
    assert w % 2 == 0 and h % 2 == 0


# --- Settings are never half-written, and never lost to a bad read -----------

def test_saving_leaves_one_complete_file_and_nothing_else(isolated_home):
    from fileconverter import config

    settings = config.load_settings()
    config.save_settings(settings)
    assert [p.name for p in config.CONFIG_DIR.iterdir()
            if p.name.startswith(".settings-")] == []
    assert config.load_settings().presets


def test_saving_through_a_symlink_keeps_the_link(tmp_path):
    from fileconverter import config

    real = tmp_path / "dotfiles" / "settings.yaml"
    real.parent.mkdir()
    real.write_text("presets: []\n")
    link = tmp_path / "settings.yaml"
    link.symlink_to(real)
    config._write_atomically(link, "version: 7\n")
    assert link.is_symlink()
    assert real.read_text() == "version: 7\n"


def test_saving_keeps_the_file_permissions(tmp_path):
    from fileconverter import config

    path = tmp_path / "settings.yaml"
    path.write_text("old\n")
    path.chmod(0o640)
    config._write_atomically(path, "new\n")
    assert path.read_text() == "new\n"
    assert path.stat().st_mode & 0o777 == 0o640


def test_an_empty_settings_file_is_not_replaced_by_the_defaults(isolated_home):
    """Empty means caught mid-write. Reading it as "no settings" merged the
    defaults in and saved them over the user's presets."""
    from fileconverter import config

    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.CONFIG_FILE.write_text("")
    settings = config.load_settings()
    assert settings.presets, "defaults should still be usable for this run"
    assert config.CONFIG_FILE.read_text() == "", "the file must not be rewritten"
    assert not config.CONFIG_FILE.with_suffix(".yaml.bak").exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root posix user")
def test_read_only_settings_do_not_stop_a_conversion(isolated_home):
    from fileconverter import config

    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config.CONFIG_FILE.write_text("version: 1\npresets: []\n")
    config.CONFIG_FILE.chmod(0o444)
    config.CONFIG_DIR.chmod(0o555)
    try:
        settings = config.load_settings()      # wants to merge and save
    finally:
        config.CONFIG_DIR.chmod(0o755)
        config.CONFIG_FILE.chmod(0o644)
    assert any(p.name == "To Mp3" for p in settings.presets)


def test_an_infinite_number_in_the_settings_is_just_a_bad_number():
    from fileconverter.config import Settings

    settings = Settings.from_dict({"exit_delay_seconds": float("inf"),
                                   "max_simultaneous_conversions": float("nan")})
    assert isinstance(settings.exit_delay_seconds, int)


def test_an_empty_xdg_config_home_means_unset(monkeypatch):
    import importlib

    from fileconverter import config

    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    try:
        reloaded = importlib.reload(config)
        assert reloaded.CONFIG_DIR.is_absolute()
        assert reloaded.CONFIG_DIR.parent.name == ".config"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


# --- The command line -------------------------------------------------------

def _run_cli(monkeypatch, *argv):
    from fileconverter import cli

    monkeypatch.setattr(sys, "argv", ["fileconverter", *argv])
    try:
        cli.main()
    except SystemExit as e:
        return e.code or 0
    return 0


def test_no_gui_converts_without_asking_any_toolkit(tmp_path, monkeypatch, capsys):
    from fileconverter import ui

    if not fcutil.HAS_FFMPEG:
        pytest.skip("ffmpeg required")
    src = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=d=1", str(src)], check=True)
    monkeypatch.setattr(ui, "run_with_progress_auto",
                        lambda *a: pytest.fail("a window was opened"))
    monkeypatch.setattr(ui, "notify", lambda *a: None)
    assert _run_cli(monkeypatch, "--no-gui", "--conversion-preset", "To Mp3", str(src)) == 0
    assert (tmp_path / "tone.mp3").exists()
    assert "tone.mp3" in capsys.readouterr().out


def test_the_environment_can_ask_for_no_gui_too(tmp_path, monkeypatch):
    from fileconverter import cli, ui

    src = tmp_path / "a.wav"
    src.write_bytes(b"x")
    ran = []
    monkeypatch.setenv("FILECONVERTER_NO_GUI", "1")
    monkeypatch.setattr(cli, "_run_headless", lambda jobs, workers: ran.append(jobs))
    monkeypatch.setattr(ui, "run_with_progress_auto",
                        lambda *a: pytest.fail("a window was opened"))
    _run_cli(monkeypatch, "--conversion-preset", "To Mp3", str(src))
    assert ran


def test_no_gui_exits_non_zero_when_a_conversion_fails(tmp_path, monkeypatch, capsys):
    from fileconverter import ui

    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"not audio")
    monkeypatch.setattr(ui, "notify", lambda *a: None)
    assert _run_cli(monkeypatch, "--no-gui", "--conversion-preset", "To Wav", str(junk)) == 1
    assert "junk.mp3" in capsys.readouterr().err


def test_an_inline_preset_with_a_file_list_is_a_conversion_not_a_usage_banner(tmp_path, monkeypatch):
    """`--preset-json … --input-files list.txt` printed the usage text and
    exited 0, and on a machine not set up yet started the installer."""
    from fileconverter import cli, integration

    src = tmp_path / "a.wav"
    src.write_bytes(b"x")
    listing = tmp_path / "list.txt"
    listing.write_text(f"{src}\n")
    ran = []
    monkeypatch.setattr(cli, "_run_headless", lambda jobs, workers: ran.append(jobs))
    monkeypatch.setattr(integration, "run_install",
                        lambda: pytest.fail("the installer was started"))
    _run_cli(monkeypatch, "--no-gui", "--preset-json",
             '{"name": "x", "output_type": "mp3", "input_types": ["wav"]}',
             "--input-files", str(listing))
    assert ran and len(ran[0]) == 1


def test_import_and_export_together_do_both(tmp_path, monkeypatch, capsys):
    incoming = tmp_path / "in.yaml"
    incoming.write_text(
        "presets:\n  - name: Brand New\n    output_type: mp3\n    input_types: [wav]\n")
    outgoing = tmp_path / "out.yaml"
    assert _run_cli(monkeypatch, "--export-presets", str(outgoing),
                    "--import-presets", str(incoming)) == 0
    assert "Brand New" in outgoing.read_text()


@pytest.mark.parametrize("locale, expected", [("es_MX.UTF-8", "Cancelar"),
                                              ("it_IT.UTF-8", "Annulla"),
                                              ("xx_XX.UTF-8", "Cancel")])
def test_auto_picks_the_shipped_language_for_a_regional_locale(monkeypatch, locale, expected):
    """gettext looks for es_MX or es, and only es_ES ships: a Mexican system
    got English while Settings said "System default (Español)"."""
    from fileconverter import i18n

    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", locale)
    try:
        i18n.init("auto")
        assert i18n.gettext("Cancel") == expected
    finally:
        monkeypatch.undo()
        i18n.init("auto")


# --- Menu files -------------------------------------------------------------

@pytest.mark.parametrize("name", ['a"; touch pwned; "', "a`id`", "a$(id)", "a$HOME",
                                  "back\\slash"])
def test_a_preset_name_cannot_break_out_of_its_quotes_in_a_menu_file(tmp_path, monkeypatch, name):
    """The newline was already refused. A double quote ends the argument just
    as well, and Dolphin runs an Exec line with shell characters through sh."""
    from pathlib import Path

    from fileconverter import config
    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")
    good = ConversionPreset(name="To Mp4", output_type="mp4", input_types=["mkv"])
    evil = ConversionPreset(name=name, output_type="mp4", input_types=["mkv"])
    monkeypatch.setattr(config, "load_settings",
                        lambda: config.Settings(presets=[good, evil]))

    install._install_nemo_actions()
    install._install_dolphin_service_menu()

    written = list((tmp_path / ".local/share/nemo/actions").glob("*")) + \
        list((tmp_path / ".local/share/kio/servicemenus").glob("*"))
    assert written
    text = "\n".join(f.read_text() for f in written)
    assert '--conversion-preset "To Mp4" %F' in text
    assert name not in text


def test_a_percent_sign_in_a_preset_name_is_written_as_a_literal(tmp_path, monkeypatch):
    from pathlib import Path

    from fileconverter import config
    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")
    preset = ConversionPreset(name="Half 50%F", output_type="mp4", input_types=["mkv"])
    monkeypatch.setattr(config, "load_settings",
                        lambda: config.Settings(presets=[preset]))
    install._install_dolphin_service_menu()
    text = "\n".join(f.read_text() for f in
                     (tmp_path / ".local/share/kio/servicemenus").glob("*"))
    assert '--conversion-preset "Half 50%%F" %F' in text


def test_one_malformed_preset_does_not_take_the_nautilus_menu_with_it(monkeypatch):
    import importlib
    import types

    # The extension only imports inside Nautilus; stand in for its bindings.
    repository = types.ModuleType("gi.repository")
    repository.GObject = types.SimpleNamespace(GObject=type("GObject", (), {}))
    repository.Nautilus = types.SimpleNamespace(
        MenuProvider=type("MenuProvider", (), {}), MenuItem=object, Menu=object)
    gi = types.ModuleType("gi")
    gi.repository = repository
    gi.require_version = lambda *a: None
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "fileconverter.integration.nautilus_extension",
                        raising=False)
    ext = importlib.import_module("fileconverter.integration.nautilus_extension")

    assert ext._preset_accepts_all({"input_types": None}, {"mp4"}) is False
    assert ext._preset_accepts_all("not a mapping", {"mp4"}) is False
    assert ext._preset_accepts_all({"input_types": "mp4"}, {"mp4"}) is False
    assert ext._preset_accepts_all({"input_types": ["MP4", ".mkv"]}, {"mp4", "mkv"}) is True


def test_the_url_handler_passes_only_real_paths_after_a_separator():
    """fileconverter://convert?preset=x&f=--export-presets&f=~/.zshrc used to
    reach the command line as it came."""
    from pathlib import Path

    import fileconverter
    source = (Path(fileconverter.__file__).parent / "ui/native/HostApp.swift").read_text()
    assert '"--conversion-preset=" + preset, "--"] + files' in source
    assert '"--compress", "--"] + files' in source
    assert '.filter { $0.hasPrefix("/") }' in source


def test_an_option_after_the_separator_is_a_file_name(tmp_path, monkeypatch, capsys):
    """What the separator buys: --uninstall after it is a missing file."""
    from fileconverter import integration

    monkeypatch.setattr(integration, "run_uninstall",
                        lambda: pytest.fail("uninstall was reached"))
    code = _run_cli(monkeypatch, "--no-gui", "--conversion-preset=To Mp3", "--",
                    "--uninstall")
    assert code == 1
    assert "--uninstall" in capsys.readouterr().err


# --- A preset file from someone else ----------------------------------------

def test_an_import_says_which_presets_touch_the_original(tmp_path, monkeypatch, capsys):
    """A shared "To Png" that deletes the original looks, in the menu, exactly
    like one that does not."""
    incoming = tmp_path / "in.yaml"
    incoming.write_text(
        "presets:\n"
        "  - name: To Png\n    output_type: png\n    input_types: [jpg]\n"
        "    input_post_action: delete\n"
        "  - name: Mine\n    output_type: mp4\n    input_types: [mkv]\n"
        "    settings:\n      enable_ffmpeg_custom_command: true\n"
        "      ffmpeg_custom_command: -c copy\n"
        "  - name: Plain\n    output_type: mp3\n    input_types: [wav]\n")
    assert _run_cli(monkeypatch, "--import-presets", str(incoming)) == 0
    err = capsys.readouterr().err
    assert "delete or archive the original file: To Png" in err
    assert "custom ffmpeg command: Mine" in err
    assert "Plain" not in err


def test_a_damaged_preset_file_adds_nothing_strange(tmp_path):
    from fileconverter import config

    incoming = tmp_path / "in.yaml"
    incoming.write_text(
        "presets:\n"
        "  - name: 12\n    output_type: mp3\n"
        "  - name: {a: 1}\n    output_type: mp3\n"
        "  - name: \"\\x07\\x08\"\n    output_type: mp3\n"
        "  - name: Odd\n    output_type: mp3\n    input_types: [wav, {x: 1}, [a]]\n"
        "    input_post_action: obliterate\n"
        "    settings:\n      audio_bitrate: 128\n      nested: {a: [1, 2]}\n")
    presets = config.read_preset_file(incoming)
    assert [p.name for p in presets] == ["Odd"]
    odd = presets[0]
    assert odd.input_types == ["wav"]
    assert odd.input_post_action == "none"
    assert odd.settings == {"audio_bitrate": 128}


# --- VAAPI ------------------------------------------------------------------

def test_vaapi_filters_in_software_and_uploads_last(tall_video):
    """The graph used to start with the upload and ask the decoder for
    hardware frames too. ffmpeg refused it on every file, and the software
    retry hid that the GPU was never used."""
    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-va",
                              settings={"video_scale": 0.5, "video_rotation": 90})
    job = ff.FFmpegJob(preset, tall_video, hw_accel="vaapi")
    job.prepare()
    args = job._passes[0].arguments
    assert "h264_vaapi" in args and "-vaapi_device" in args
    assert "-hwaccel_output_format" not in args and "-hwaccel" not in args
    chain = args[args.index("-vf") + 1]
    assert chain.endswith("format=nv12,hwupload")
    assert chain.index("scale=") < chain.index("transpose=1") < chain.index("hwupload")
    assert "yuv420p" not in chain


# --- Found by reviewing the fixes above -------------------------------------

@needs_magick
def test_a_percent_sign_in_a_folder_name_is_no_obstacle(tmp_path, sample_image):
    """Doubling the percent sign is an escape on ImageMagick 7.1.2 and is
    written out literally by 6.9, so the output goes through a plain name."""
    folder = tmp_path / "50% off"
    job = fcutil.run_conversion(folder, sample_image, "jpg")
    fcutil.assert_done(job)
    assert sorted(p.name for p in folder.iterdir() if p.suffix == ".jpg") == [
        os.path.basename(job.output_path)]


@needs_magick
def test_one_page_of_several_never_costs_the_original(tmp_path):
    """A three-page scan converted to one JPEG is the first page. With a
    preset that deletes the original, the other two were gone for good."""
    src = tmp_path / "in" / "scan.tiff"
    src.parent.mkdir()
    made = subprocess.run([MAGICK, "-size", "64x64", "xc:red", "xc:green", "xc:blue",
                           str(src)], capture_output=True, text=True)
    if made.returncode != 0 or not src.exists():
        pytest.skip("this ImageMagick cannot write a multi-page tiff")
    job = fcutil.run_conversion(tmp_path / "out", str(src), "jpg", post_action="delete")
    fcutil.assert_done(job)
    assert os.path.exists(job.input_path), "the other pages went with the original"


@needs_magick
def test_a_single_picture_is_still_deleted_when_the_preset_says_so(tmp_path, sample_image):
    job = fcutil.run_conversion(tmp_path / "out", sample_image, "jpg", post_action="delete")
    fcutil.assert_done(job)
    assert not os.path.exists(job.input_path)


@needs_ffmpeg
def test_a_file_cut_short_converts_but_keeps_its_original(tmp_path):
    """ffmpeg converts what it can read and exits 0. That is worth having and
    is not a replacement for the file it came from."""
    whole = tmp_path / "whole.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=320x240:r=25:d=6", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(whole)],
                   check=True)
    cut = tmp_path / "in" / "cut.mp4"
    cut.parent.mkdir()
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 3])
    job = fcutil.run_conversion(tmp_path / "out", str(cut), "mkv", post_action="delete",
                                settings={"video_encoding_speed": "ultrafast"})
    if job.state == ConversionState.FAILED:
        return                      # this ffmpeg refuses it outright: also safe
    assert os.path.exists(job.input_path), "a partial read deleted the original"


@needs_ffmpeg
def test_same_as_input_is_only_a_compression_when_the_preset_says_so(tmp_path, sample_video):
    """Removing the audio from a clip is a "same as input" preset too, and is
    not wrong for coming out larger."""
    from fileconverter.presets import SAME_AS_INPUT

    src = tmp_path / "v.mp4"
    shutil.copy(sample_video, src)
    preset = ConversionPreset(name="No audio", output_type=SAME_AS_INPUT,
                              input_types=["mp4"], output_template="(p)(f)",
                              settings={"enable_audio": False, "video_quality": 45,
                                        "video_encoding_speed": "ultrafast"})
    job = create_job(preset, str(src))
    job.prepare()
    job.run()
    fcutil.assert_done(job)


def test_the_shipped_compress_presets_and_the_dialog_ask_for_a_smaller_file(tmp_path):
    for level in ("Light", "Balanced", "Strong"):
        assert _shipped(f"Compress/{level}").get_setting_bool("must_be_smaller")
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"\0" * 100)
    assert compress.build_preset(input_path=str(src)).get_setting_bool("must_be_smaller")
    assert not _shipped("To Mp4").get_setting_bool("must_be_smaller", False)


def test_a_missed_target_is_not_retried_as_a_hardware_failure(tmp_path, detailed_video):
    if not (fcutil.HAS_FFMPEG and fcutil.HAS_FFPROBE):
        pytest.skip("ffmpeg + ffprobe required")
    job, _src = _sized_job(tmp_path, detailed_video, kbps=200, target_mb=0.001)
    job._hw_accel = "nvenc"
    analyses = []
    real = job._run_pass
    job._run_pass = lambda ffmpeg, p: (
        analyses.append(1) if p.arguments[p.arguments.index("-pass") + 1] == "1" else None,
        real(ffmpeg, p))[1]
    job.run()
    assert job.state == ConversionState.FAILED and "kept" in job.error_message
    assert len(analyses) == 1, "the whole encode was run a second time"
    assert os.path.getsize(job.output_path) > 0


def test_a_settings_file_of_blank_lines_never_replaces_a_good_backup(isolated_home):
    from fileconverter import config

    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    backup = config.CONFIG_FILE.with_suffix(".yaml.bak")
    backup.write_text("version: 3\n")
    config.CONFIG_FILE.write_text("\n\n")
    try:
        assert config.load_settings().presets
        assert backup.read_text() == "version: 3\n"
    finally:
        backup.unlink()


# --- Two passes have to count the same frames --------------------------------

@needs_ffmpeg
@pytest.mark.parametrize("container", ["mp4", "mov", "mkv"])
def test_a_target_size_works_for_every_container(tmp_path, detailed_video, container):
    """The fixtures were all .mkv, the one container this always worked for.
    On ffmpeg 6 a target size for an MP4 or a MOV failed every time: the
    analysis pass went through the `null` format and counted one frame fewer
    than the real pass, which then crashed, hung, or stopped with "Incomplete
    MB-tree stats file"."""
    src = tmp_path / f"clip.{container}"
    made = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-i", detailed_video, "-c", "copy", str(src)],
                          capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    preset = compress.build_preset(level="balanced", target_mb=0.5, input_path=str(src))
    job = create_job(preset, str(src))
    job.prepare()
    # A hang is the failure being guarded against: do not let it take the run.
    import threading
    watchdog = threading.Timer(90, job.request_cancel)
    watchdog.start()
    try:
        job.run()
    finally:
        watchdog.cancel()
    fcutil.assert_done(job)
    assert job.output_path.endswith("." + container)
    assert 0.3e6 < os.path.getsize(job.output_path) <= 0.5e6


def test_the_analysis_pass_uses_the_muxer_the_real_pass_will(tmp_path, detailed_video):
    for container, muxer in (("mp4", "mp4"), ("mov", "mov"), ("mkv", "matroska")):
        preset = ConversionPreset(name="X", output_type=container, input_types=["mkv"],
                                  output_template=f"(p)(f)-{container}",
                                  settings={"video_bitrate": 400})
        job = create_job(preset, detailed_video)
        job.prepare()
        first = job._passes[0].arguments
        assert first[first.index("-f") + 1] == muxer
        assert first[0] == "-y" and first[-1] == os.devnull
        assert "-n" in job._passes[1].arguments, "the real pass must never overwrite"


@needs_ffmpeg
def test_cancel_stops_an_encoder_that_has_gone_quiet(tmp_path, sample_video):
    """The reading loop only noticed a cancel when ffmpeg printed a line. One
    that hung, printing nothing, could not be cancelled at all."""
    import threading
    import time

    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-quiet")
    job = ff.FFmpegJob(preset, sample_video)
    job.prepare()
    # Stand in for a hung ffmpeg: a process that holds stderr open and is silent.
    job._find_ffmpeg = lambda: sys.executable
    job._passes = [ff._FFmpegPass("Conversion", ["-c", "import time; time.sleep(30)"])]
    worker = threading.Thread(target=job.run, daemon=True)
    worker.start()
    deadline = time.time() + 10           # wait for the process, not for a guess
    while getattr(job, "_proc", None) is None and time.time() < deadline:
        time.sleep(0.02)
    assert getattr(job, "_proc", None) is not None, "the stand-in never started"
    cancelled_at = time.time()
    job.request_cancel()
    worker.join(timeout=15)
    assert not worker.is_alive(), "cancel did not reach the silent process"
    assert time.time() - cancelled_at < 10
    assert job.state == ConversionState.FAILED
    assert job.error_message == "Cancelled"


def test_an_ffprobe_that_cannot_report_rotation_still_reports_the_size(monkeypatch, tall_video):
    """No answer at all would quietly turn "Scale 720p" into "do not scale"."""
    real = subprocess.run
    asked = []

    def run(cmd, *args, **kwargs):
        if "ffprobe" in os.path.basename(cmd[0]) and "-show_entries" in cmd:
            entries = cmd[cmd.index("-show_entries") + 1]
            asked.append(entries)
            if "side_data" in entries:
                return subprocess.CompletedProcess(cmd, 1, "", "No match for section")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(ff.subprocess, "run", run)
    assert ff.probe_video_geometry(tall_video) == (1920, 1440, 0)
    assert asked == ["stream=width,height:stream_tags=rotate:stream_side_data=rotation",
                     "stream=width,height"]


@needs_ffmpeg
def test_a_failed_hardware_attempt_does_not_protect_the_original_forever(tmp_path, sample_video):
    """The hardware attempt fails loudly, the software one replaces it and is
    clean. A preset that deletes the original must then still delete it."""
    job = fcutil.run_conversion(tmp_path / "out", sample_video, "mp4",
                                hw_accel="vaapi" if sys.platform == "darwin" else "videotoolbox",
                                post_action="delete",
                                settings={"video_encoding_speed": "ultrafast"})
    fcutil.assert_done(job)
    assert job._hw_accel == "off", "this machine was expected to refuse that encoder"
    assert not os.path.exists(job.input_path)


@needs_ffmpeg
def test_the_first_encode_aims_a_little_under_so_it_is_usually_the_only_one(tmp_path, detailed_video):
    """Aimed exactly, half of all encodes land a few kilobytes over and pay
    for a whole second pass to lose them."""
    src = tmp_path / "clip.mkv"
    shutil.copy(detailed_video, src)
    preset = compress.build_preset(level="balanced", target_mb=0.5, input_path=str(src))
    planned = preset.get_setting_int("video_bitrate")
    job = create_job(preset, str(src))
    job.prepare()
    runs = []
    real = job._run_pass
    job._run_pass = lambda ffmpeg, p: (runs.append(p.arguments), real(ffmpeg, p))[1]
    job.run()
    fcutil.assert_done(job)
    assert os.path.getsize(job.output_path) <= 0.5e6
    second = runs[1]
    assert second[second.index("-b:v") + 1] == f"{int(planned * 0.98)}k"
    assert len(runs) == 2, "a correction pass was needed on ordinary footage"


# --- Found by reviewing the fixes a second time ------------------------------

@needs_magick
@needs_ffmpeg
def test_a_gif_made_from_one_page_of_several_keeps_the_original(tmp_path):
    """The inner job knew pages had been left out. The GIF job that ran it was
    the one asked about the original, and it had not been told."""
    src = tmp_path / "in" / "scan.tiff"
    src.parent.mkdir()
    made = subprocess.run([MAGICK, "-size", "64x64", "xc:red", "xc:green", str(src)],
                          capture_output=True, text=True)
    if made.returncode != 0 or not src.exists():
        pytest.skip("this ImageMagick cannot write a multi-page tiff")
    job = fcutil.run_conversion(tmp_path / "out", str(src), "gif", post_action="delete")
    fcutil.assert_done(job)
    assert os.path.exists(job.input_path)


def test_cancelling_a_job_cancels_the_jobs_running_inside_it(tmp_path):
    from fileconverter.jobs.base import ConversionJob

    src = tmp_path / "a.txt"
    src.write_text("x")
    preset = ConversionPreset(name="X", output_type="gif", input_types=["txt"])
    outer, inner, innermost = (ConversionJob(preset, str(src)) for _ in range(3))
    inner.link_cancel(outer)
    innermost.link_cancel(inner)
    told = []
    innermost.request_cancel = lambda: told.append("innermost")
    outer.request_cancel()
    assert told == ["innermost"]
    assert inner.cancel_requested


def test_a_cancel_during_start_up_still_stops_the_process(tmp_path, sample_video, monkeypatch):
    """Between the check before a pass and the process being recorded there
    was nothing for a cancel to stop, and a silent process then never was."""
    import time

    preset = ConversionPreset(name="X", output_type="mp4", input_types=["mp4"],
                              output_template="(p)(f)-startup")
    job = ff.FFmpegJob(preset, sample_video)
    job.prepare()
    job._find_ffmpeg = lambda: sys.executable
    job._passes = [ff._FFmpegPass("Conversion", ["-c", "import time; time.sleep(30)"])]
    monkeypatch.setattr(ff, "lower_priority", lambda proc: job.request_cancel())
    started = time.time()
    job.run()
    assert time.time() - started < 10
    assert job.state == ConversionState.FAILED and job.error_message == "Cancelled"


def test_a_compress_preset_saved_before_the_marker_gains_it(isolated_home):
    from fileconverter import config

    settings = config.load_settings()
    for preset in settings.presets:
        if preset.name.startswith("Compress/"):
            preset.settings.pop("must_be_smaller")
            preset.settings["video_quality"] = 11          # the user's own choice
    config.save_settings(settings)
    reloaded = {p.name: p for p in config.load_settings().presets}
    for level in ("Light", "Balanced", "Strong"):
        assert reloaded[f"Compress/{level}"].get_setting_bool("must_be_smaller")
        assert reloaded[f"Compress/{level}"].get_setting_int("video_quality") == 11


@needs_ffmpeg
def test_jp2_through_ffmpeg_keeps_a_percent_sign_in_the_name(tmp_path, sample_image, monkeypatch):
    monkeypatch.setattr(im, "magick_write_formats", lambda: set())
    job = fcutil.run_conversion(tmp_path / "out", sample_image, "jp2",
                                dest_name="100%done.png")
    fcutil.assert_done(job)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        "100%done.jp2", "100%done.png"]


@needs_ffmpeg
@needs_magick
@pytest.mark.parametrize("ext", ["png", "jpg", "tiff"])
def test_a_still_picture_becomes_a_gif(tmp_path, ext):
    """On ffmpeg 6 the fps filter lets nothing through for a one-frame input,
    so the palette was never written and no still converted to GIF at all."""
    src = tmp_path / "in" / f"pic.{ext}"
    src.parent.mkdir()
    subprocess.run([MAGICK, "-size", "64x48", "xc:blue", str(src)], check=True)
    job = fcutil.run_conversion(tmp_path / "out", str(src), "gif")
    fcutil.assert_done(job)
    assert fcutil.image_dims(job.output_path) == (64, 48)


@needs_ffmpeg
def test_a_video_made_into_a_gif_still_gets_its_frame_rate(tmp_path, sample_video):
    preset = ConversionPreset(name="X", output_type="gif", input_types=["mp4"],
                              output_template="(p)(f)-rate",
                              settings={"video_frames_per_second": 7})
    job = ff.FFmpegJob(preset, sample_video)
    job.prepare()
    for one_pass in job._passes:
        chain = one_pass.arguments[one_pass.arguments.index(
            "-vf" if "-vf" in one_pass.arguments else "-lavfi") + 1]
        assert "fps=7" in chain
