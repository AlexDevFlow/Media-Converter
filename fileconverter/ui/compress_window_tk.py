"""tkinter compression dialog — the granular half of Compress.

The menu's Compress family answers "make this smaller" in one click. This
answers the other question: "make this fit in 25 MB", or "make this smaller but
keep it 1080p". It builds a one-off preset and hands it to a fresh
`fileconverter --preset-json` the way the picker hands over a preset name, so
the conversion gets the ordinary progress window and this dialog can close.

Usage: fileconverter --compress file1.mkv file2.mp4
"""

from __future__ import annotations

import os
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from fileconverter import i18n
from fileconverter.compress import (
    LEVELS, build_preset, plan_for_target_size, probe_files, spawn_conversion,
    supports_compression, supports_target_size,
)
from fileconverter.i18n import _

# Built as functions, not module constants: a _() at import time resolves
# against whatever catalogue happens to be loaded then, which is the C locale —
# i18n.init() has not run yet. Every label here would ship in English.

def _heights():
    """label → max height. 0 leaves the picture alone."""
    return [(_("Original"), 0), ("1080p", 1080), ("720p", 720),
            ("480p", 480), ("360p", 360)]


def _audio_rates():
    """label → kbps. None means "whatever the quality level says"."""
    return [(_("Default"), None), ("160 kbps", 160), ("128 kbps", 128),
            ("96 kbps", 96), ("64 kbps", 64)]


def _levels():
    return [(_("Light"), "light"), (_("Balanced"), "balanced"),
            (_("Strong"), "strong")]


class CompressWindow:
    def __init__(self, root: tk.Tk, files: list[dict]):
        self.root = root
        self.files = files

        self._heights = _heights()
        self._audio_rates = _audio_rates()
        self._levels = _levels()

        root.title(_("File Converter — Compress"))
        root.geometry("430x380")
        root.minsize(400, 360)

        total = sum(f["size_mb"] for f in files)
        n = len(files)
        header = (_("{count} file, {size:.1f} MB") if n == 1
                  else _("{count} files, {size:.1f} MB total"))
        ttk.Label(root, text=header.format(count=n, size=total),
                  foreground="gray", padding=(12, 10, 12, 2)).pack(anchor="w")

        body = ttk.Frame(root, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        # ── How much ──
        self.mode = tk.StringVar(value="quality")
        ttk.Radiobutton(body, text=_("By quality"), value="quality",
                        variable=self.mode, command=self._refresh).grid(
            row=0, column=0, columnspan=2, sticky="w")

        self.level = tk.StringVar(value=self._levels[1][0])
        self.level_combo = ttk.Combobox(
            body, textvariable=self.level, state="readonly", width=14,
            values=[label for label, _v in self._levels])
        self.level_combo.grid(row=1, column=1, sticky="w", padx=(20, 0), pady=2)
        self.level_combo.bind("<<ComboboxSelected>>", lambda e: self._refresh())

        ttk.Radiobutton(body, text=_("To a target size"), value="size",
                        variable=self.mode, command=self._refresh).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

        size_row = ttk.Frame(body)
        size_row.grid(row=3, column=1, sticky="w", padx=(20, 0), pady=2)
        self.target = tk.StringVar(value="25")
        self.target.trace_add("write", lambda *a: self._refresh())
        self.size_entry = ttk.Entry(size_row, textvariable=self.target, width=8)
        self.size_entry.grid(row=0, column=0)
        # Per file, not for the batch: a shared budget would mean the size of
        # each output depended on which other files happened to be selected.
        ttk.Label(size_row, text=_("MB per file")).grid(row=0, column=1, padx=(6, 0))

        # ── Limits ──
        ttk.Separator(body).grid(row=4, column=0, columnspan=2,
                                 sticky="ew", pady=10)

        ttk.Label(body, text=_("Resolution:")).grid(row=5, column=0, sticky="w")
        self.height = tk.StringVar(value=self._heights[0][0])
        h_combo = ttk.Combobox(body, textvariable=self.height, state="readonly",
                               width=14, values=[l for l, _v in self._heights])
        h_combo.grid(row=5, column=1, sticky="w", pady=2)
        h_combo.bind("<<ComboboxSelected>>", lambda e: self._refresh())

        ttk.Label(body, text=_("Audio:")).grid(row=6, column=0, sticky="w")
        self.audio = tk.StringVar(value=self._audio_rates[0][0])
        a_combo = ttk.Combobox(body, textvariable=self.audio, state="readonly",
                               width=14, values=[l for l, _v in self._audio_rates])
        a_combo.grid(row=6, column=1, sticky="w", pady=2)
        a_combo.bind("<<ComboboxSelected>>", lambda e: self._refresh())

        # ── What you will get ──
        self.estimate = ttk.Label(body, text="", wraplength=380,
                                  justify="left", padding=(0, 12, 0, 0))
        self.estimate.grid(row=7, column=0, columnspan=2, sticky="w")

        buttons = ttk.Frame(root, padding=(12, 0, 12, 12))
        buttons.pack(fill="x")
        ttk.Button(buttons, text=_("Cancel"),
                   command=root.destroy).pack(side="right")
        self.go = ttk.Button(buttons, text=_("Compress"), command=self._on_go)
        self.go.pack(side="right", padx=(0, 8))

        self._refresh()

    # ── State ──

    def _level(self) -> str:
        return dict(self._levels).get(self.level.get(), "balanced")

    def _max_height(self) -> int:
        return dict(self._heights).get(self.height.get(), 0)

    def _audio_kbps(self):
        return dict(self._audio_rates).get(self.audio.get())

    def _target_mb(self):
        try:
            value = float(self.target.get().replace(",", "."))
        except ValueError:
            return None
        return value if value > 0 else None

    def _refresh(self, *_args) -> None:
        by_size = self.mode.get() == "size"
        self.size_entry.state(["!disabled"] if by_size else ["disabled"])
        self.level_combo.state(["disabled"] if by_size else ["!disabled"])

        if not by_size:
            skipped = len(self.files) - len(self._compressible())
            note = (_(" {count} cannot be re-encoded and will be skipped.")
                    .format(count=skipped) if skipped else "")
            self.estimate.config(
                text=_("Re-encodes at a fixed quality. The result is as small "
                       "as that quality allows, which depends on the file.") + note)
            self.go.state(["!disabled"])
            return

        target = self._target_mb()
        if target is None:
            self.estimate.config(text=_("Enter a size in megabytes."))
            self.go.state(["disabled"])
            return

        self.go.state(["!disabled"])
        self.estimate.config(text=self._describe(target))

    def _compressible(self) -> list[dict]:
        """The selected files re-encoding can actually do something with."""
        return [f for f in self.files if supports_compression(f["path"])]

    def _sizeable(self) -> list[dict]:
        """The selected files a target size can actually be honoured for.

        A duration is part of that: without one there is no way to turn a size
        into a bitrate. The estimate used to say the target "will be ignored"
        while _presets_for raised on the first such file and abandoned the
        whole selection — two different answers to the same question.
        """
        return [f for f in self._compressible()
                if supports_target_size(f["path"]) and f["duration"] > 0]

    def _describe(self, target: float) -> str:
        """The sentence under the controls: what this will actually do."""
        sizeable = self._sizeable()
        if not sizeable:
            return _("A target size only works for MP4, MKV and MOV. Choose a "
                     "quality instead.")

        lines = []
        if len(sizeable) < len(self.files):
            lines.append(_("{count} of these are not MP4, MKV or MOV and will "
                           "be skipped.")
                         .format(count=len(self.files) - len(sizeable)))

        already = [f for f in sizeable if f["size_mb"] <= target]
        if len(already) == len(sizeable):
            lines.append(_("Every selected file is already smaller than that."))
            return " ".join(lines)
        if already:
            lines.append(_("{count} of these are already smaller and will be "
                           "skipped.").format(count=len(already)))

        # The advice only makes sense per file, so show it for the one it bites
        # hardest — the longest, which gets the lowest bitrate.
        worst = max((f for f in sizeable if f["size_mb"] > target),
                    key=lambda f: f["duration"], default=None)
        if worst and worst["duration"] > 0:
            plan = plan_for_target_size(
                worst["duration"], target, self._audio_kbps() or
                LEVELS[self._level()][2], worst["width"], worst["height"])
            if not plan.feasible:
                lines.append(_("That size is too small for these files; the "
                               "result will be as close as the encoder can get."))
            elif plan.suggested_height and not self._max_height():
                lines.append(_("At that size the picture needs to be about "
                               "{height}p to stay watchable — pick it above, or "
                               "leave it and accept a soft image.")
                             .format(height=plan.suggested_height))
            else:
                lines.append(_("Video about {kbps} kbps, audio {audio} kbps.")
                             .format(kbps=plan.video_kbps, audio=plan.audio_kbps))
        return " ".join(lines)

    # ── Go ──

    def _presets_for(self, files: list[dict], target_mb) -> list:
        """One preset per file.

        They differ: a size target hands every file a different bitrate,
        because the one that lands a 30-second clip on 25 MB is not the one
        that lands a 10-minute clip there.

        The target is passed in rather than read back off the widget. Reading
        it here ignored the mode — the size box keeps its value while "by
        quality" is selected, so a quality compression quietly became a 25 MB
        one, and on a file already smaller than that it stopped at an error
        dialog instead of converting.
        """
        return [build_preset(level=self._level(), target_mb=target_mb,
                             max_height=self._max_height(),
                             audio_kbps=self._audio_kbps(),
                             duration_s=f["duration"] or None,
                             input_path=f["path"])
                for f in files]

    def _on_go(self) -> None:
        target = self._target_mb() if self.mode.get() == "size" else None
        if target is None:
            todo = self._compressible()
        else:
            todo = [f for f in self._sizeable() if f["size_mb"] > target]
        if not todo:
            messagebox.showinfo(
                _("Nothing to do"),
                _("Every selected file is already smaller than that."))
            return

        try:
            presets = self._presets_for(todo, target)
            spawn_conversion(presets, [f["path"] for f in todo])
        except (ValueError, OSError) as e:
            # OSError: the batch travels on one command line, and a few
            # hundred files are more than the system accepts on one.
            messagebox.showerror(_("Cannot compress"), str(e))
            return
        self.root.destroy()


def run_compress(files: list) -> None:
    paths = [os.path.abspath(f) for f in files]
    probed = probe_files(paths)

    root = tk.Tk()
    if sys.platform == "darwin":
        try:
            root.lift()
            root.attributes("-topmost", True)
            root.after(700, lambda: root.attributes("-topmost", False))
        except tk.TclError:
            pass
    CompressWindow(root, probed)
    root.mainloop()


def main():
    files = sys.argv[1:]
    if not files:
        print("Usage: fileconverter --compress file1 file2 ...", file=sys.stderr)
        sys.exit(1)
    from fileconverter.config import load_settings
    i18n.init(load_settings().language)
    run_compress(files)
