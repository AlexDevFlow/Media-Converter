"""Conversion job factory — ported from ConversionJobFactory.cs."""

from __future__ import annotations
import os

from fileconverter.helpers import LIBREOFFICE_OUTPUTS, OFFICE_EXTENSIONS
from fileconverter.presets import ConversionPreset
from fileconverter.jobs.base import ConversionJob

# Output types handled by ImageMagick (raster image outputs + pdf rasterisation).
# ICO is here (not on ffmpeg): ImageMagick both writes ICO and decodes the
# vector/raw/layered inputs (svg, psd, camera raw, pdf) that ffmpeg cannot,
# and caps the size to the 256px ICO limit itself.
_IMAGEMAGICK_OUTPUTS = {"avif", "bmp", "ico", "jp2", "jpg", "png", "tga", "tiff", "webp", "pdf"}

# Video codecs that can use GPU acceleration (the others are CPU-only here).
_HW_CAPABLE_CODECS = {"h264", "h265", "hevc"}


def create_job(preset: ConversionPreset, input_path: str, hw_accel: str = "off") -> ConversionJob:
    """Route to the correct conversion backend based on input extension and output type.

    Args:
        preset: The conversion preset to use.
        input_path: Path to the input file.
        hw_accel: Resolved hardware acceleration mode ("off", "nvenc", "vaapi").
    """
    from fileconverter.jobs.ffmpeg import FFmpegJob
    from fileconverter.jobs.imagemagick import ImageMagickJob
    from fileconverter.jobs.libreoffice import LibreOfficeJob
    from fileconverter.jobs.gif import GifJob

    ext = os.path.splitext(input_path)[1].lower().lstrip(".")
    # A SAME_AS_INPUT preset has a different answer per file, and the backend
    # has to be chosen for the format actually being written.
    out_type = preset.resolved_output_type(input_path)

    # Office document outputs always use LibreOffice (regardless of input).
    if out_type in LIBREOFFICE_OUTPUTS:
        return LibreOfficeJob(preset, input_path)

    # Office document inputs go through LibreOffice (which may chain to ImageMagick for raster outputs).
    if ext in OFFICE_EXTENSIONS:
        return LibreOfficeJob(preset, input_path)

    # GIF output → special two-pass pipeline
    if out_type == "gif":
        return GifJob(preset, input_path)

    # Raster image outputs → ImageMagick (which handles the JP2-without-delegate
    # case internally by rasterising, then chaining to ffmpeg's JPEG-2000
    # encoder — so even svg/raw/pdf inputs work).
    if out_type in _IMAGEMAGICK_OUTPUTS:
        return ImageMagickJob(preset, input_path)

    # Video outputs (mp4, mkv, mov) get hardware acceleration — but only for
    # H.264/H.265. ProRes and AV1 are encoded on the CPU here, and audio-only
    # outputs and other video containers never use hw accel.
    codec = (preset.get_setting("video_codec") or "h264").lower()
    hw_ok = out_type in ("mp4", "mkv", "mov") and codec in _HW_CAPABLE_CODECS
    effective_hw = hw_accel if hw_ok else "off"
    return FFmpegJob(preset, input_path, hw_accel=effective_hw)
