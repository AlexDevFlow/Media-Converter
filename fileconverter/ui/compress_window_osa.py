"""The compression dialog as plain macOS system dialogs.

The last resort on a Mac, and the only one that needs nothing installed. The
real dialog there is tkinter, and tkinter is exactly what a Mac may not have in
working order: Apple's own Python ships Tk 8.5, which opens a blank window on
current macOS, and Homebrew's Python has no tkinter at all unless python-tk was
installed beside it. On those machines "Compress…" either showed an empty
window or did nothing whatsoever.

`osascript` is on every Mac. Two questions are asked, how hard to compress and,
for a target size, how many megabytes. The resolution and audio choices of the
full dialog are left at their defaults.
"""

from __future__ import annotations

import os
import subprocess
import sys

from fileconverter.compress import (
    build_preset, probe_files, spawn_conversion, supports_compression,
    supports_target_size,
)
from fileconverter.i18n import _

# Every piece of text reaches AppleScript as an argument (`argv`), never pasted
# into the script: a file name or a translation with a quote in it would
# otherwise end the string early and be run as code.

_CHOOSE = '''
on run argv
    activate
    set picked to choose from list (items 4 thru -1 of argv) ¬
        with title (item 1 of argv) with prompt (item 2 of argv) ¬
        default items {item 3 of argv}
    if picked is false then return ""
    return item 1 of picked
end run
'''

_ASK = '''
on run argv
    activate
    try
        set answer to display dialog (item 2 of argv) with title (item 1 of argv) ¬
            default answer (item 3 of argv) ¬
            buttons {item 4 of argv, item 5 of argv} ¬
            default button 2 cancel button 1
    on error number -128
        return ""
    end try
    return text returned of answer
end run
'''

_ALERT = '''
on run argv
    activate
    display alert (item 1 of argv) message (item 2 of argv)
end run
'''

SCRIPTS = {"choose": _CHOOSE, "ask": _ASK, "alert": _ALERT}


class DialogUnavailable(RuntimeError):
    """osascript is missing, or there is no window server to draw on."""


def _osascript(script: str, *args: str) -> str:
    """Run one dialog and return what it answered ("" when dismissed)."""
    try:
        out = subprocess.run(["osascript", "-e", script, *args],
                             capture_output=True, text=True)
    except OSError as e:
        raise DialogUnavailable(str(e))
    if out.returncode != 0:
        raise DialogUnavailable(out.stderr.strip() or "osascript failed")
    return out.stdout.rstrip("\n")


def _alert(message: str) -> None:
    _osascript(_ALERT, _("Cannot compress"), message)


def parse_megabytes(text: str):
    """A positive number of megabytes, or None.

    A comma is read as a decimal point: in most of the languages this is
    translated into, "2,5" is how two and a half is written.
    """
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError:
        return None
    return value if value > 0 and value != float("inf") else None


def _header(files: list[dict]) -> str:
    total = sum(f["size_mb"] for f in files)
    text = (_("{count} file, {size:.1f} MB") if len(files) == 1
            else _("{count} files, {size:.1f} MB total"))
    return text.format(count=len(files), size=total)


def choose(files: list[dict], ask=_osascript):
    """Ask what to do. Returns (level, target_mb), or None when cancelled.

    `target_mb` is None for a compression by quality.
    """
    title = _("File Converter — Compress")
    levels = [(_("Light"), "light"), (_("Balanced"), "balanced"),
              (_("Strong"), "strong")]
    by_size = _("To a target size")
    labels = [label for label, _key in levels] + [by_size]

    picked = ask(_CHOOSE, title, _header(files), levels[1][0], *labels)
    if not picked:
        return None
    if picked != by_size:
        return (dict(levels).get(picked, "balanced"), None)

    default = "25"
    while True:
        answer = ask(_ASK, title, _("MB per file"), default,
                     _("Cancel"), _("Compress"))
        if not answer:
            return None
        target = parse_megabytes(answer)
        if target is not None:
            return ("balanced", target)
        ask(_ALERT, _("Cannot compress"), _("Enter a size in megabytes."))
        default = answer


def plan(files: list[dict], level: str, target_mb):
    """The files to convert and a preset for each: (files, presets).

    Raises ValueError with a sentence for the user when there is nothing to do.
    """
    compressible = [f for f in files if supports_compression(f["path"])]
    if target_mb is None:
        todo = compressible
        if not todo:
            raise ValueError(
                _("{name}: this format cannot be re-encoded into itself.")
                .format(name=os.path.basename(files[0]["path"])))
    else:
        sizeable = [f for f in compressible
                    if supports_target_size(f["path"]) and f["duration"] > 0]
        if not sizeable:
            raise ValueError(_("A target size only works for MP4, MKV and MOV. "
                               "Choose a quality instead."))
        todo = [f for f in sizeable if f["size_mb"] > target_mb]
        if not todo:
            raise ValueError(
                _("Every selected file is already smaller than that."))

    presets = [build_preset(level=level, target_mb=target_mb,
                            duration_s=f["duration"] or None,
                            input_path=f["path"])
               for f in todo]
    return todo, presets


def run_compress(files: list) -> None:
    if sys.platform != "darwin":
        raise DialogUnavailable("system dialogs are macOS-only")
    probed = probe_files([os.path.abspath(f) for f in files])

    choice = choose(probed)
    if choice is None:
        return
    level, target_mb = choice
    try:
        todo, presets = plan(probed, level, target_mb)
        spawn_conversion(presets, [f["path"] for f in todo])
    except (ValueError, OSError) as e:
        # OSError: the batch travels on one command line, and a few hundred
        # files are more than the system accepts on one.
        _alert(str(e))
