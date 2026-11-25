"""GTK 4 compression dialog — feature parity with compress_window_tk.py.

The menu's Compress family answers "make this smaller" in one click. This
answers "make this fit in 25 MB", or "make this smaller but keep it 1080p".
It builds a one-off preset and hands it to a fresh `fileconverter
--preset-json`, so the conversion gets the ordinary progress window and this
dialog can close.
"""

from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

from fileconverter.compress import (  # noqa: E402
    LEVELS, build_preset, plan_for_target_size, probe_files, spawn_conversion,
    supports_compression, supports_target_size,
)
from fileconverter.i18n import _  # noqa: E402


class CompressWindow(Gtk.ApplicationWindow):
    def __init__(self, app, files: list[dict]):
        super().__init__(application=app)
        self.files = files

        # Same lazy-label reason as the tkinter dialog: a _() evaluated at
        # import time resolves before i18n.init() has run.
        self._heights = [(_("Original"), 0), ("1080p", 1080), ("720p", 720),
                         ("480p", 480), ("360p", 360)]
        self._audio_rates = [(_("Default"), None), ("160 kbps", 160),
                             ("128 kbps", 128), ("96 kbps", 96), ("64 kbps", 64)]
        self._levels = [(_("Light"), "light"), (_("Balanced"), "balanced"),
                        (_("Strong"), "strong")]

        self.set_title(_("File Converter — Compress"))
        self.set_default_size(440, 400)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        self.set_child(box)

        total = sum(f["size_mb"] for f in files)
        n = len(files)
        header = (_("{count} file, {size:.1f} MB") if n == 1
                  else _("{count} files, {size:.1f} MB total"))
        head = Gtk.Label(label=header.format(count=n, size=total), xalign=0)
        head.add_css_class("dim-label")
        box.append(head)

        self.by_quality = Gtk.CheckButton(label=_("By quality"), active=True)
        self.by_size = Gtk.CheckButton(label=_("To a target size"))
        self.by_size.set_group(self.by_quality)
        self.by_quality.connect("toggled", lambda *_a: self._refresh())
        box.append(self.by_quality)

        self.level_combo = Gtk.DropDown.new_from_strings(
            [label for label, _v in self._levels])
        self.level_combo.set_selected(1)
        self.level_combo.set_margin_start(24)
        self.level_combo.set_halign(Gtk.Align.START)
        self.level_combo.connect("notify::selected", lambda *_a: self._refresh())
        box.append(self.level_combo)

        box.append(self.by_size)
        size_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        size_row.set_margin_start(24)
        self.size_spin = Gtk.SpinButton.new_with_range(1, 100000, 1)
        self.size_spin.set_value(25)
        self.size_spin.connect("value-changed", lambda *_a: self._refresh())
        size_row.append(self.size_spin)
        # Per file, not for the batch: a shared budget would make each output's
        # size depend on which other files happened to be selected.
        size_row.append(Gtk.Label(label=_("MB per file")))
        box.append(size_row)

        box.append(Gtk.Separator())

        self.height_combo = self._labelled(
            box, _("Resolution:"), [l for l, _v in self._heights])
        self.audio_combo = self._labelled(
            box, _("Audio:"), [l for l, _v in self._audio_rates])

        self.estimate = Gtk.Label(label="", xalign=0, wrap=True)
        self.estimate.set_margin_top(8)
        box.append(self.estimate)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(8)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_a: self.close())
        buttons.append(cancel)
        self.go = Gtk.Button(label=_("Compress"))
        self.go.add_css_class("suggested-action")
        self.go.connect("clicked", self._on_go)
        buttons.append(self.go)
        box.append(buttons)

        self._refresh()

    def _labelled(self, box, text: str, values: list[str]) -> Gtk.DropDown:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = Gtk.Label(label=text, xalign=0)
        label.set_size_request(110, -1)
        row.append(label)
        combo = Gtk.DropDown.new_from_strings(values)
        combo.connect("notify::selected", lambda *_a: self._refresh())
        row.append(combo)
        box.append(row)
        return combo

    # ── State ──

    def _level(self) -> str:
        return self._levels[self.level_combo.get_selected()][1]

    def _max_height(self) -> int:
        return self._heights[self.height_combo.get_selected()][1]

    def _audio_kbps(self):
        return self._audio_rates[self.audio_combo.get_selected()][1]

    def _target_mb(self):
        return self.size_spin.get_value() if self.by_size.get_active() else None

    def _refresh(self) -> None:
        by_size = self.by_size.get_active()
        self.size_spin.set_sensitive(by_size)
        self.level_combo.set_sensitive(not by_size)
        if not by_size:
            skipped = len(self.files) - len(self._compressible())
            note = (_(" {count} cannot be re-encoded and will be skipped.")
                    .format(count=skipped) if skipped else "")
            self.estimate.set_text(
                _("Re-encodes at a fixed quality. The result is as small as "
                  "that quality allows, which depends on the file.") + note)
            self.go.set_sensitive(True)
            return
        self.go.set_sensitive(True)
        self.estimate.set_text(self._describe(self.size_spin.get_value()))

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

    def _error(self, message: str) -> None:
        # Gtk.AlertDialog arrived in GTK 4.10. Ubuntu 22.04 and Debian 12 ship
        # older, and there every error raised AttributeError inside the
        # handler: the button did nothing and nothing said why.
        if hasattr(Gtk, "AlertDialog"):
            dialog = Gtk.AlertDialog()
            dialog.set_message(_("Cannot compress"))
            dialog.set_detail(message)
            dialog.show(self)
            return
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.CLOSE, text=_("Cannot compress"),
            secondary_text=message)
        dialog.connect("response", lambda d, _r: d.destroy())
        dialog.present()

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

    def _on_go(self, *_args) -> None:
        target = self._target_mb()
        if target is None:
            todo = self._compressible()
        else:
            todo = [f for f in self._sizeable() if f["size_mb"] > target]
        if not todo:
            self._error(_("Every selected file is already smaller than that."))
            return

        try:
            presets = self._presets_for(todo, target)
            spawn_conversion(presets, [f["path"] for f in todo])
        except (ValueError, OSError) as e:
            # OSError: the batch travels on one command line, and a few
            # hundred files are more than the system accepts on one.
            self._error(str(e))
            return
        self.close()


def run_compress(files: list) -> None:
    probed = probe_files([os.path.abspath(f) for f in files])

    # NON_UNIQUE, like the progress window: a second "Compress…" while one
    # dialog is open would otherwise be forwarded to the first process, which
    # opens another window for the files it was started with.
    app = Gtk.Application(
        application_id="io.github.alexdevflow.fileconverter.compress",
        flags=Gio.ApplicationFlags.NON_UNIQUE)

    def on_activate(a):
        CompressWindow(a, probed).present()

    app.connect("activate", on_activate)
    app.run(None)
