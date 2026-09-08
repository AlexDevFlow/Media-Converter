"""UI components — GTK 4 on Linux; native SwiftUI (with a tkinter fallback)
on macOS.

`run_with_progress_auto` / `run_settings_auto` try the platform's preferred
front-ends in order and raise `UINotAvailable` when no GUI can be shown, so
the CLI can fall back to headless mode (GH #5: a missing toolkit must never
crash a conversion).
"""

from __future__ import annotations
import subprocess
import sys


class UINotAvailable(RuntimeError):
    """No usable GUI toolkit (or no display) — callers should go headless."""


def _try_native(fn_name: str, *args):
    if sys.platform != "darwin":
        raise UINotAvailable("native UI is macOS-only")
    try:
        from fileconverter.ui import native_ui
    except ImportError as e:
        raise UINotAvailable(f"native UI not importable: {e}")
    if not native_ui.available():
        raise UINotAvailable("fileconverter-ui binary not built")
    try:
        if fn_name == "progress":
            native_ui.run_with_progress(*args)
        else:
            native_ui.run_settings(*args)
    except native_ui.NativeUIUnavailable as e:
        raise UINotAvailable(str(e))


def _try_tk(fn_name: str, *args):
    try:
        from fileconverter.ui import (compress_window_tk, progress_window_tk,
                                      settings_window_tk)
        module = {"progress": progress_window_tk, "settings": settings_window_tk,
                  "compress": compress_window_tk}[fn_name]
    except ImportError as e:
        raise UINotAvailable(f"tkinter not available: {e}")
    try:
        if fn_name == "progress":
            module.run_with_progress(*args)
        elif fn_name == "compress":
            module.run_compress(*args)
        else:
            module.run_settings(*args)
    except Exception as e:
        # tkinter raises TclError when there's no window server session
        # (ssh, cron); anything raised while *creating* the root window
        # means "no GUI", not "conversion failed".
        if type(e).__name__ == "TclError":
            raise UINotAvailable(f"no display: {e}")
        raise


def _gtk_can_open_a_display() -> bool:
    """Whether GTK can actually talk to a display server.

    Importing GTK succeeds on a headless box (over SSH, in a container, from
    cron) — it's opening the display that fails, and it fails *inside* the
    Application's "activate" handler, where GObject prints the traceback and
    swallows it. app.run() then returns as if all was well, so the batch was
    reported as finished having converted nothing. Ask GTK up front instead.
    """
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
    except (ImportError, ValueError):
        return False
    try:
        ok = Gtk.init_check()
    except Exception:
        return False
    # GTK 4 returns a bool; GTK 3 returned (ok, argv).
    if isinstance(ok, tuple):
        ok = ok[0]
    return bool(ok)


def _try_gtk(fn_name: str, *args):
    if not _gtk_can_open_a_display():
        raise UINotAvailable("GTK cannot open a display")
    try:
        if fn_name == "progress":
            from fileconverter.ui.progress_window import run_with_progress
            run_with_progress(*args)
        elif fn_name == "compress":
            from fileconverter.ui.compress_window import run_compress
            run_compress(*args)
        else:
            from fileconverter.ui.settings_window import run_settings
            run_settings(*args)
    except (ImportError, ValueError, RuntimeError) as e:
        # RuntimeError: "Gtk couldn't be initialized" can still surface here
        # if a display disappears between the check and the window.
        raise UINotAvailable(f"GTK not available: {e}")


def run_with_progress_auto(jobs, settings) -> None:
    """Show the progress window with whichever front-end this platform has."""
    order = ["native", "tk"] if sys.platform == "darwin" else ["gtk", "tk"]
    last = None
    for toolkit in order:
        try:
            if toolkit == "native":
                return _try_native("progress", jobs, settings)
            if toolkit == "gtk":
                return _try_gtk("progress", jobs, settings)
            return _try_tk("progress", jobs, settings)
        except UINotAvailable as e:
            last = e
    raise last or UINotAvailable("no GUI toolkit available")


def run_compress_auto(files) -> None:
    """Show the compression dialog with whichever front-end this platform has.

    No native branch: the macOS panel is Swift and has no compression window
    yet, so macOS falls through to tkinter, which is the same fallback the
    settings and progress windows already use there.
    """
    last = None
    for toolkit in ("gtk", "tk"):
        try:
            if toolkit == "gtk":
                return _try_gtk("compress", files)
            return _try_tk("compress", files)
        except UINotAvailable as e:
            last = e
    raise last or UINotAvailable("no GUI toolkit available")


def run_settings_auto() -> None:
    order = ["native", "tk"] if sys.platform == "darwin" else ["gtk", "tk"]
    last = None
    for toolkit in order:
        try:
            if toolkit == "native":
                return _try_native("settings")
            if toolkit == "gtk":
                return _try_gtk("settings")
            return _try_tk("settings")
        except UINotAvailable as e:
            last = e
    raise last or UINotAvailable("no GUI toolkit available")


def notify(title: str, message: str) -> None:
    """Best-effort desktop notification (used by headless file-manager launches).

    notify-send is a system binary linked against glib/pango/harfbuzz — the
    very libraries a frozen build bundles — so it needs the sanitised
    environment too, or it dies with the GH #6 symbol-lookup error and the
    user silently never sees the notification.
    """
    from fileconverter.jobs.proc import system_env
    try:
        if sys.platform == "darwin":
            def esc(s: str) -> str:
                return s.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e",
                 f'display notification "{esc(message)}" with title "{esc(title)}"'],
                capture_output=True, timeout=10, env=system_env(),
            )
        else:
            subprocess.run(["notify-send", title, message],
                           capture_output=True, timeout=10, env=system_env())
    except (subprocess.SubprocessError, OSError, FileNotFoundError):
        pass
