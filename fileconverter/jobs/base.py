"""Base ConversionJob — ported from ConversionJob.cs."""

from __future__ import annotations
import os
import shutil
import threading
import time
from enum import Enum
from pathlib import Path

from fileconverter.i18n import _
from fileconverter.jobs.proc import Cancelled
from fileconverter.path_helpers import (
    generate_output_path, generate_unique_path, release_path,
)
from fileconverter.presets import ConversionPreset


class ConversionState(Enum):
    UNKNOWN = "unknown"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    FAILED = "failed"


class ConversionJob:
    def __init__(self, preset: ConversionPreset, input_path: str):
        self.preset = preset
        self.input_path = os.path.abspath(input_path)
        # Resolved once, here, rather than read off the preset at each use: a
        # SAME_AS_INPUT preset answers differently per file, and the output
        # path, the backend choice and the encoder arguments all have to agree
        # on one answer for the file in hand.
        self.output_type = preset.resolved_output_type(self.input_path)
        self.output_paths: list[str] = []
        self.current_output_index: int = 0
        self.state = ConversionState.UNKNOWN
        self.progress: float = 0.0
        self.start_time: float = 0.0
        self.error_message: str = ""
        self.user_state: str = _("Preparing...")
        self._cancel_requested = False
        self._cancel_parent: ConversionJob | None = None
        # Internal jobs linked to this one with link_cancel (the two steps of
        # a GIF, the PDF a document is rendered through).
        self._children: list[ConversionJob] = []
        self._lock = threading.Lock()

    @property
    def output_path(self) -> str:
        if not self.output_paths:
            return ""
        idx = max(0, min(self.current_output_index, len(self.output_paths) - 1))
        return self.output_paths[idx]

    @property
    def input_filename(self) -> str:
        return os.path.basename(self.input_path)

    @property
    def cancel_requested(self) -> bool:
        if self._cancel_requested:
            return True
        # Sub-jobs (GIF's two-step pipeline, document → PDF → image) are
        # separate objects; without following the link, cancelling the visible
        # job would leave the inner tool running.
        parent = self._cancel_parent
        return parent.cancel_requested if parent is not None else False

    def request_cancel(self) -> None:
        self._cancel_requested = True
        # Told directly, not left to notice: an inner ffmpeg job stops its
        # encoder in request_cancel, and a parent that only set its own flag
        # left a silent one running.
        for child in list(self._children):
            child.request_cancel()

    def _must_keep_original(self) -> bool:
        """Whether this job, or one it ran inside itself, said the original is
        still the only complete copy (pages left out, an input read in part)."""
        return bool(getattr(self, "_keep_original", False)
                    or any(c._must_keep_original() for c in self._children))

    def link_cancel(self, parent: ConversionJob) -> None:
        """Make this (internal) job cancel together with the user-facing one."""
        self._cancel_parent = parent
        parent._children.append(self)

    def prepare(self) -> None:
        """Generate output paths and validate.

        For multi-output conversions (e.g. one image per PDF page) the template
        may not differentiate pages — the default ``(p)(f)`` has no page token,
        so every page would resolve to the same path and clobber the previous
        one. When that happens we append a 1-based page number, and we reserve
        each chosen path so no two outputs in the batch ever collide.
        """
        num_outputs = self._get_output_files_count()
        self.output_paths = []

        differentiates = True
        if num_outputs > 1:
            first = generate_output_path(
                self.input_path, self.output_type,
                self.preset.output_template, number_index=0, number_max=num_outputs)
            second = generate_output_path(
                self.input_path, self.output_type,
                self.preset.output_template, number_index=1, number_max=num_outputs)
            differentiates = first != second

        reserved: set[str] = set()
        try:
            for i in range(num_outputs):
                path = generate_output_path(
                    self.input_path,
                    self.output_type,
                    self.preset.output_template,
                    number_index=i,
                    number_max=num_outputs,
                )
                if num_outputs > 1 and not differentiates:
                    base, ext = os.path.splitext(path)
                    path = f"{base}-{i + 1}{ext}"
                path = generate_unique_path(path, reserved=reserved)
                reserved.add(path)
                out_dir = os.path.dirname(path)
                os.makedirs(out_dir, exist_ok=True)
                self.output_paths.append(path)

            self.state = ConversionState.READY
            self._initialize()
        except Exception:
            # Preparation is atomic: if anything fails after we've claimed
            # output paths (a blocked directory, an unknown codec raising in
            # _initialize), release every claim so a same-name job later in
            # the batch isn't needlessly bumped to "name (2).ext".
            for p in reserved:
                release_path(p)
            self.output_paths = []
            raise

    def run(self) -> None:
        """Execute the conversion. Called from a worker thread."""
        # prepare() already failed (bad codec, no audio track, unwritable
        # directory): there is nothing to run. Without this, a caller that
        # runs the job anyway would execute an empty pass list and report
        # DONE for a conversion that never happened.
        if self.state == ConversionState.FAILED:
            return

        # A cancelled job that is still queued must not start: closing the
        # window on a 50-file batch used to convert every remaining file
        # anyway (and then delete the results).
        if self.cancel_requested:
            self.state = ConversionState.FAILED
            self.error_message = _("Cancelled")
            self.user_state = _("Cancelled")
            self._cleanup_outputs()
            return

        # Files that were already on disk before this job ran. On failure we
        # must not delete them: they belong to someone else (a previous run,
        # or another job that already finished writing to the same name).
        self._preexisting = {p for p in self.output_paths if os.path.exists(p)}

        self.state = ConversionState.IN_PROGRESS
        self.start_time = time.time()
        self.user_state = _("Converting...")
        try:
            self._convert()
            if self.cancel_requested:
                self.state = ConversionState.FAILED
                self.error_message = _("Cancelled")
                self._cleanup_outputs()
            else:
                self._check_result()
                self.progress = 1.0
                self.state = ConversionState.DONE
                self.user_state = _("Done")
                self._post_conversion()
                # The outputs now exist on disk, so os.path.exists() guards
                # them from here on — drop the in-memory claims. Without this
                # the set grows for the life of the process, and re-converting
                # the same file after deleting its result (same session) would
                # needlessly produce "name (2).ext".
                for p in self.output_paths:
                    release_path(p)
        except Cancelled:
            self.state = ConversionState.FAILED
            self.error_message = _("Cancelled")
            self.user_state = _("Cancelled")
            self._cleanup_outputs()
        except Exception as e:
            self.state = ConversionState.FAILED
            self.error_message = str(e)
            self.user_state = _("Failed")
            if getattr(e, "keep_output", False):
                # The job says its output is worth more than nothing (see
                # OverTargetSize). It is on disk and complete, so only the
                # in-memory claims go, as they do after a success.
                for p in self.output_paths:
                    release_path(p)
            else:
                self._cleanup_outputs()

    def _get_output_files_count(self) -> int:
        return 1

    def _initialize(self) -> None:
        """Subclass hook for initialization after prepare()."""
        pass

    def _convert(self) -> None:
        """Subclass must implement the actual conversion."""
        raise NotImplementedError

    def _outputs_are_real(self) -> bool:
        """Every declared output exists and is non-empty."""
        if not self.output_paths:
            return False
        for p in self.output_paths:
            try:
                if os.path.getsize(p) <= 0:
                    return False
            except OSError:
                return False
        return True

    def _is_pure_compression(self) -> bool:
        """Whether a smaller file is the only thing this preset is for.

        Said by the preset, with `must_be_smaller`, and never guessed from
        its output type: "same as input" is also how someone removes the
        audio from a clip or turns a mono recording into stereo, and neither
        of those is wrong for coming out the same size or larger.
        """
        return (len(self.output_paths) == 1
                and self.preset.get_setting_bool("must_be_smaller", False))

    def _check_result(self) -> None:
        """Refuse to call a conversion done when it plainly is not.

        Two cases a backend's exit code does not cover. The tool said it
        succeeded and the file is not there: ImageMagick, given a name it
        rewrote or an input it split into several. And a compression that
        made the file bigger: a JPEG already saved at low quality, a video
        already squeezed harder than the level asks. Handing back
        "photo (2).jpg", larger than the original, under the word Done is the
        opposite of what was asked for.
        """
        if not self._outputs_are_real():
            raise RuntimeError(
                "the converter reported success but wrote no file")
        if self._is_pure_compression():
            try:
                before = os.path.getsize(self.input_path)
                after = os.path.getsize(self.output_path)
            except OSError:
                return
            if after >= before:
                raise RuntimeError(
                    "this file is already smaller than this setting would "
                    "make it, so it was left as it is")

    def _post_conversion(self) -> None:
        """Handle post-conversion actions (archive/delete original)."""
        # NEVER touch the input unless the conversion really produced
        # something. A backend that exits 0 without writing (or a job whose
        # output was clobbered by another) would otherwise destroy the
        # original and leave the user with nothing.
        if self.preset.input_post_action in ("delete", "archive") \
                and not self._outputs_are_real():
            raise RuntimeError(
                "conversion reported success but produced no output — "
                "the original file was left untouched"
            )

        # Grab timestamps before potentially removing the input file
        try:
            stat = os.stat(self.input_path)
        except OSError:
            stat = None

        action = self.preset.input_post_action
        # A job can say the original is still the only complete copy: frames
        # or pages that were left out, an input that could only be read in
        # part. The conversion stands, the original stays.
        if self._must_keep_original():
            action = "none"
        if action == "delete":
            try:
                os.remove(self.input_path)
            except OSError:
                pass
        elif action == "archive":
            archive_dir = os.path.join(os.path.dirname(self.input_path), "Converted")
            os.makedirs(archive_dir, exist_ok=True)
            dest = os.path.join(archive_dir, os.path.basename(self.input_path))
            dest = generate_unique_path(dest)
            try:
                shutil.move(self.input_path, dest)
            except OSError:
                pass       # a failed archive must not fail a done conversion
            finally:
                # The dest now exists (or the move failed); either way the
                # in-memory claim is no longer needed.
                release_path(dest)

        # Match output timestamps to input timestamps
        if stat:
            for p in self.output_paths:
                try:
                    if os.path.exists(p):
                        os.utime(p, (stat.st_atime, stat.st_mtime))
                except OSError:
                    pass

    def _cleanup_outputs(self) -> None:
        """Remove the incomplete output files THIS job created.

        A path that already existed when the job started belongs to someone
        else — a previous run, or a concurrent job that finished writing it
        first. Deleting it here used to destroy a completed conversion (whose
        own input had already been deleted) while reporting success for it.
        """
        preexisting = getattr(self, "_preexisting", set())
        for p in self.output_paths:
            if p in preexisting:
                continue
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
            release_path(p)

    def _fail(self, message: str) -> None:
        self.state = ConversionState.FAILED
        self.error_message = message
        self.user_state = _("Failed")


def prepare_all(jobs: list) -> None:
    """Prepare every job before any of them starts converting.

    Output paths must be claimed one at a time: preparing inside the worker
    threads let two jobs (a.jpg and a.gif, both → a.png) each find the path
    free and claim it, so one silently overwrote the other. Failing to prepare
    marks that job FAILED and leaves the rest of the batch alone.
    """
    for job in jobs:
        try:
            job.prepare()
        except Exception as e:                    # noqa: BLE001 - reported per job
            job.state = ConversionState.FAILED
            job.error_message = str(e)
            job.user_state = _("Failed")
