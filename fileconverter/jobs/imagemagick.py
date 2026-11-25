"""ImageMagick conversion backend — ported from ConversionJob_ImageMagick.cs."""

from __future__ import annotations
import os
import shutil
import subprocess
import tempfile

from fileconverter.i18n import _
from fileconverter.integration import install_hint
from fileconverter.jobs.base import ConversionJob
from fileconverter.jobs.proc import run_cancellable, system_env
from fileconverter.presets import ConversionPreset

BASE_DPI_FOR_PDF = 200

# Formats that can hold more than one picture: frames, layers, pages or sizes.
# Read into a format that holds one, ImageMagick writes name-0.png, name-1.png
# and so on, and nothing at the name it was given.
_MULTI_FRAME_INPUTS = {"gif", "webp", "apng", "tif", "tiff", "psd", "psb",
                       "ico", "cur", "heic", "heif", "avif", "mng", "xcf",
                       "dcm", "djvu"}
_MULTI_FRAME_OUTPUTS = {"gif", "webp", "avif", "tif", "tiff", "pdf", "ico",
                        "psd", "mng", "apng"}


class _WritablePath:
    """A name ImageMagick can be given to write to, when the real one is not.

    ImageMagick expands printf-style sequences in the name it writes: a file
    called "100%done.png" came out as "1000one.jpg" while the job reported the
    name it had asked for. Escaping is not an answer: doubling the percent
    sign works on ImageMagick 7.1.2 and is written out literally by 6.9, which
    is what Debian and Ubuntu ship. So a path with a percent sign in it is
    written under a plain temporary name and moved into place afterwards.
    """

    def __init__(self, path: str):
        self.final = path
        self._tmpdir = None
        self.path = path
        if "%" in path:
            self._tmpdir = tempfile.mkdtemp(prefix="fileconverter-")
            self.path = os.path.join(
                self._tmpdir, "out" + os.path.splitext(path)[1])

    def __enter__(self) -> str:
        return self.path

    def __exit__(self, exc_type, *_rest) -> None:
        if not self._tmpdir:
            return
        try:
            if exc_type is None and os.path.exists(self.path):
                shutil.move(self.path, self.final)
        finally:
            shutil.rmtree(self._tmpdir, ignore_errors=True)


def _pages_from_ghostscript(path: str):
    gs = shutil.which("gs")
    if not gs:
        return None
    # The path travels as a parameter, never inside the PostScript: a file
    # name with a parenthesis or a backslash in it would otherwise end the
    # string early and run whatever came after it. --permit-file-read keeps
    # Ghostscript's sandbox on and opens it for this one file only.
    result = subprocess.run(
        [gs, "-q", "-dNODISPLAY", "-dBATCH", f"--permit-file-read={path}",
         f"-sFCInput={path}",
         "-c", "FCInput (r) file runpdfbegin pdfpagecount = quit"],
        capture_output=True, text=True, timeout=30, env=system_env(),
    )
    if result.returncode != 0:
        return None
    return int(result.stdout.strip().splitlines()[-1])


def _pages_from_pdfinfo(path: str):
    pdfinfo = shutil.which("pdfinfo")
    if not pdfinfo:
        return None
    result = subprocess.run([pdfinfo, path], capture_output=True, text=True,
                            timeout=30, env=system_env())
    for line in result.stdout.splitlines():
        if line.startswith("Pages:"):
            return int(line.split(":", 1)[1])
    return None


def _pages_from_identify(path: str, convert_cmd: str):
    if os.path.basename(convert_cmd).startswith("magick"):
        cmd = [convert_cmd, "identify"]
    else:
        cmd = [shutil.which("identify") or "identify"]
    result = subprocess.run(cmd + [path], capture_output=True, text=True,
                            timeout=30, env=system_env())
    return result.stdout.count("\n") or None


def count_pdf_pages(path: str, convert_cmd: str) -> int:
    """How many pages a PDF has. 1 when nothing can tell.

    Ghostscript is asked first because it is the one that knows: ImageMagick
    only ever reads a PDF through it. `identify` used to be the whole answer,
    one line per page, until ImageMagick 7.1.2 started reading just the first
    page of a PDF unless a page is named. It then reports one page for any
    document, and a 40-page PDF became a single image with no error at all.
    It stays as the last resort, for a machine with neither of the others:
    besides undercounting on new builds, it rasterises every page to count
    them, which on a long document outlasts the 30 seconds it is given.
    """
    for probe in (lambda: _pages_from_ghostscript(path),
                  lambda: _pages_from_pdfinfo(path),
                  lambda: _pages_from_identify(path, convert_cmd)):
        try:
            pages = probe() or 0
        except (subprocess.SubprocessError, OSError, ValueError, IndexError):
            pages = 0
        if pages > 0:
            return pages
    return 1

# What `identify -format %m` should report per output type. ImageMagick
# builds missing a write delegate can exit 0 while silently writing the
# *input* format under the requested extension — validate instead of trusting.
_EXPECTED_FORMAT = {
    "avif": "AVIF", "bmp": "BMP", "jp2": "JP2", "jpg": "JPEG", "png": "PNG",
    "tga": "TGA", "tiff": "TIFF", "webp": "WEBP", "pdf": "PDF",
}

_write_formats_cache = None


def magick_write_formats() -> set:
    """Formats the local ImageMagick can encode (from `magick -list format`).

    Cached per process. Empty set when ImageMagick is missing entirely.
    """
    global _write_formats_cache
    if _write_formats_cache is None:
        formats = set()
        try:
            cmd = ImageMagickJob._find_convert()
            args = [cmd, "-list", "format"] if cmd.endswith("magick") \
                else [cmd.replace("convert", "identify"), "-list", "format"]
            out = subprocess.run(args, capture_output=True, text=True,
                                 timeout=30, env=system_env()).stdout
            for line in out.splitlines():
                #      "     JP2* JP2       rw-   JPEG-2000 ..." — mode has
                # r=read, w=write; strip the native-blob marker '*'.
                parts = line.split()
                if len(parts) >= 3 and "w" in parts[2] and parts[2][0] in "rw-":
                    formats.add(parts[0].rstrip("*"))
        except (FileNotFoundError, subprocess.SubprocessError, OSError):
            pass
        _write_formats_cache = formats
    return _write_formats_cache


class ImageMagickJob(ConversionJob):
    def __init__(self, preset: ConversionPreset, input_path: str):
        super().__init__(preset, input_path)
        self._is_pdf_input = False
        self._convert_cmd = ""

    @staticmethod
    def _find_convert() -> str:
        # ImageMagick 7 uses 'magick', ImageMagick 6 uses 'convert' or 'convert-im6'
        for cmd in ("magick", "convert", "convert-im6", "convert-im6.q16",
                     "convert-im6.q16hdri"):
            path = shutil.which(cmd)
            if path:
                return path
        raise FileNotFoundError(
            f"ImageMagick not found. {install_hint('imagemagick')}"
        )

    def _initialize(self) -> None:
        self._is_pdf_input = self.input_path.lower().endswith(".pdf")
        self._convert_cmd = self._find_convert()

    def _get_output_files_count(self) -> int:
        if not self.input_path.lower().endswith(".pdf"):
            return 1
        return count_pdf_pages(self.input_path, self._find_convert())

    def _jp2_needs_ffmpeg(self) -> bool:
        return (self.output_type == "jp2"
                and "JP2" not in magick_write_formats())

    def _convert(self) -> None:
        if self._is_pdf_input:
            self._convert_pdf()
        elif self._jp2_needs_ffmpeg():
            # This build can't write JP2 — let ImageMagick decode/rasterise the
            # input (svg, raw, psd, ... which ffmpeg can't) to a temp PNG, then
            # ffmpeg's native JPEG-2000 encoder produces the file.
            with tempfile.TemporaryDirectory(prefix="fileconverter-") as tmpdir:
                tmp_png = os.path.join(tmpdir, "raster.png")
                self._convert_image(self.input_path, tmp_png)
                self._png_to_jp2(tmp_png, self.output_path)
        else:
            self._convert_image(self.input_path, self.output_path)

    def _convert_pdf(self) -> None:
        """Convert each PDF page to an image."""
        scale = self.preset.get_setting_float("image_scale", 1.0)
        dpi = int(BASE_DPI_FOR_PDF * scale) if abs(scale - 1.0) >= 0.005 else BASE_DPI_FOR_PDF

        # Builds without the OpenJPEG delegate can't write JP2 (and would
        # silently keep another format) — rasterise the page to PNG, then wrap
        # it with ffmpeg's native JPEG-2000 encoder instead.
        jp2_via_ffmpeg = (self.output_type == "jp2"
                          and "JP2" not in magick_write_formats())

        num_pages = len(self.output_paths)
        for i, out_path in enumerate(self.output_paths):
            if self.cancel_requested:
                return
            self.user_state = _("Page {current}/{total}").format(current=i + 1, total=num_pages)
            self.progress = i / num_pages

            args = [self._convert_cmd]
            if self._convert_cmd.endswith("magick"):
                args.append("convert")
            args += ["-density", str(dpi), f"{self.input_path}[{i}]"]
            # The Rotate presets accept a PDF, and used to hand its pages back
            # exactly as they were, reported Done.
            rotation = self.preset.get_setting_float("image_rotation", 0)
            if abs(rotation) >= 0.05:
                args += ["-rotate", str(rotation)]

            if jp2_via_ffmpeg:
                with tempfile.TemporaryDirectory(prefix="fileconverter-") as tmpdir:
                    tmp_png = os.path.join(tmpdir, f"page-{i}.png")
                    result = run_cancellable(args + [tmp_png], self, timeout=300)
                    if result.returncode != 0:
                        raise RuntimeError(f"ImageMagick error: {result.stderr}")
                    self._png_to_jp2(tmp_png, out_path)
            else:
                if out_path.lower().endswith(".ico"):
                    args += ["-resize", "256x256>"]   # ICO caps at 256px
                args += self._quality_args()
                with _WritablePath(out_path) as writable:
                    result = run_cancellable(args + [writable], self, timeout=300)
                if result.returncode != 0:
                    raise RuntimeError(f"ImageMagick error: {result.stderr}")

            self.current_output_index = i

    def _png_to_jp2(self, png_path: str, out_path: str) -> None:
        from fileconverter.jobs.ffmpeg import FFmpegJob, jp2_quality_to_qv
        ffmpeg = FFmpegJob._find_ffmpeg()
        quality = self.preset.get_setting_int("image_quality", 85)
        # ffmpeg's image writer expands %d in the name too, and this call
        # overwrites: "100%done.jp2" became "1001one.jp2", on top of whatever
        # was already called that.
        with _WritablePath(out_path) as writable:
            result = run_cancellable(
                [ffmpeg, "-y", "-i", png_path, "-c:v", "jpeg2000", "-format", "jp2",
                 "-q:v", str(jp2_quality_to_qv(quality)), writable], self, timeout=300)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg error (JP2): {result.stderr[-400:]}")

    def _frame_count(self, path: str) -> int:
        """How many pictures the file holds; 0 when that cannot be told."""
        if os.path.basename(self._convert_cmd).startswith("magick"):
            cmd = [self._convert_cmd, "identify"]
        else:
            cmd = [shutil.which("identify") or "identify"]
        try:
            out = subprocess.run(cmd + ["-format", "%n\n", path],
                                 capture_output=True, text=True, timeout=60,
                                 env=system_env())
            return int(out.stdout.strip().splitlines()[0])
        except (subprocess.SubprocessError, OSError, ValueError, IndexError):
            return 0

    def _convert_image(self, input_path: str, output_path: str) -> None:
        """Convert a single image file."""
        args = [self._convert_cmd]
        if self._convert_cmd.endswith("magick"):
            args.append("convert")

        # Animated inputs (gif) to a still format would otherwise explode into
        # out-0.png, out-1.png, ... and leave the expected output path empty —
        # take the first frame instead.
        #
        # Not only GIF: a layered PSD, an animated WebP, a multi-page TIFF and
        # a multi-size ICO all do the same, and each was reported Done with
        # nothing at the path the job named. [0] of a PSD is the flattened
        # picture, which is the one meant.
        in_ext = os.path.splitext(input_path)[1].lower().lstrip(".")
        out_ext = os.path.splitext(output_path)[1].lower().lstrip(".")
        if in_ext in _MULTI_FRAME_INPUTS and out_ext not in _MULTI_FRAME_OUTPUTS:
            args += [f"{input_path}[0]"]
            # One picture out of several is a conversion, not a replacement:
            # a preset that deletes or archives the original must leave a
            # scan with more pages than the one that was kept.
            if self._frame_count(input_path) != 1:
                self._keep_original = True
        else:
            args += [input_path]

        # Scale
        scale = self.preset.get_setting_float("image_scale", 1.0)
        if abs(scale - 1.0) >= 0.005:
            pct = f"{scale * 100:.1f}%"
            args += ["-resize", pct]

        # Rotation
        rotation = self.preset.get_setting_float("image_rotation", 0)
        if abs(rotation) >= 0.05:
            args += ["-rotate", str(rotation)]

        # ICO tops out at 256x256 — shrink larger sources (only if bigger),
        # keeping aspect ratio, or ImageMagick writes an invalid icon.
        if os.path.splitext(output_path)[1].lower() == ".ico":
            args += ["-resize", "256x256>"]

        # Quality and format-specific args
        args += self._quality_args()
        with _WritablePath(output_path) as writable:
            result = run_cancellable(args + [writable], self, timeout=300)
        if result.returncode != 0:
            raise RuntimeError(f"ImageMagick error: {result.stderr}")
        # The temp-PNG step of a JP2-via-ffmpeg conversion writes a PNG, not
        # the final format — only validate real single-step outputs.
        if not output_path.lower().endswith(".png") or self.output_type == "png":
            self._validate_output_format(output_path)

    def _validate_output_format(self, output_path: str) -> None:
        """Reject outputs whose actual format doesn't match the extension —
        a build without the needed write delegate exits 0 but keeps the input
        format (e.g. PNG bytes in a .jp2 file)."""
        expected = _EXPECTED_FORMAT.get(self.output_type)
        if not expected:
            return
        try:
            args = [self._convert_cmd]
            if self._convert_cmd.endswith("magick"):
                args.append("identify")
            else:
                args = [self._convert_cmd.replace("convert", "identify")]
            out = subprocess.run(args + ["-format", "%m\n", output_path],
                                 capture_output=True, text=True, timeout=60,
                                 env=system_env())
            actual = out.stdout.strip().splitlines()[0] if out.stdout.strip() else ""
        except (subprocess.SubprocessError, OSError, IndexError):
            return  # can't verify — don't fail a conversion that may be fine
        if actual and actual != expected:
            raise RuntimeError(
                f"ImageMagick wrote {actual} data instead of {expected} — this "
                f"build lacks the {expected} write delegate. "
                f"{install_hint('imagemagick')}"
            )

    def _quality_args(self) -> list[str]:
        out = self.output_type
        if out in ("jpg", "webp", "avif", "jp2"):
            q = self.preset.get_setting_int("image_quality", 85)
            return ["-quality", str(q)]
        elif out == "png":
            return ["-quality", "95"]
        elif out == "tiff":
            # LZW is broadly supported and lossless; smaller than uncompressed.
            return ["-compress", "LZW"]
        elif out == "bmp":
            return []
        elif out == "pdf":
            return ["-density", str(BASE_DPI_FOR_PDF)]
        return []
