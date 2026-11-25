"""CLI entry point — mirrors the original's interface plus --install/--uninstall."""

from __future__ import annotations
import argparse
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from fileconverter import __version__
from fileconverter.config import load_settings
from fileconverter import i18n
from fileconverter.i18n import _
from fileconverter.jobs.base import ConversionJob, ConversionState, prepare_all
from fileconverter.jobs.factory import create_job


class AmbiguousPreset(LookupError):
    """More than one preset matches, and only the capitalisation differs."""

    def __init__(self, candidates: list[str]):
        super().__init__(", ".join(candidates))
        self.candidates = candidates


def find_preset(presets, wanted: str):
    """The preset called `wanted`, or None.

    Case-insensitively, after an exact match fails. The shipped names are
    capitalised "To Mp4", and MP4 is how anyone writes that format — so typing
    the name from memory misses on the one character nobody would think to
    check, and the reward is 97 lines of "available presets" on stderr.

    Exact wins first, so a user who has deliberately made both "My Preset" and
    "MY PRESET" still gets the one they typed. If only the loose match hits and
    it hits twice, that is a question, not a guess: converting with the wrong
    preset is worse than not converting.
    """
    for preset in presets:
        if preset.name == wanted:
            return preset

    folded = wanted.casefold()
    matches = [p for p in presets if p.name.casefold() == folded]
    if len(matches) > 1:
        raise AmbiguousPreset([p.name for p in matches])
    return matches[0] if matches else None


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="fileconverter",
        description="File Converter for Linux and macOS — convert files from the command line or context menu.",
    )
    p.add_argument("--version", action="version", version=f"fileconverter {__version__}")
    p.add_argument("--conversion-preset", dest="preset_name",
                    help="Name of the conversion preset to use")
    p.add_argument("--input-files", dest="input_files_list",
                    help="Path to a text file containing input file paths (one per line)")
    p.add_argument("--settings", action="store_true",
                    help="Open the settings window")
    p.add_argument("--pick", action="store_true",
                    help="Open the preset picker for the given files")
    p.add_argument("--compress", action="store_true",
                    help="Open the compression dialog for the given files")
    p.add_argument("--preset-json", dest="preset_json", metavar="JSON",
                    help="Convert with a preset given inline, instead of by name. "
                         "Used by the compression dialog for its one-off preset, "
                         "and usable from a script that would rather not save one.")
    p.add_argument("--export-presets", dest="export_presets", metavar="FILE",
                    help="Write your conversion presets to a shareable file")
    p.add_argument("--import-presets", dest="import_presets", metavar="FILE",
                    help="Merge conversion presets from a file into your settings")
    p.add_argument("--install", action="store_true",
                    help="Set up context menu integration and dependencies")
    p.add_argument("--uninstall", action="store_true",
                    help="Remove all File Converter integration files")
    p.add_argument("--no-gui", dest="no_gui", action="store_true",
                    help="Convert without opening the progress window: results "
                         "and errors are printed, and the exit code is non-zero "
                         "if anything failed. Also FILECONVERTER_NO_GUI=1.")
    p.add_argument("--verbose", action="store_true",
                    help="Show verbose output")
    p.add_argument("--self-check", dest="self_check", action="store_true",
                    help="Verify the bundled presets load, then exit (diagnostic)")
    p.add_argument("files", nargs="*", help="Input files to convert")
    return p.parse_args()


# Presets that must be present for a build to be considered correctly bundled.
# The foldered ones are here too: they are the entries most likely to be lost
# to a YAML mistake, and losing them shows up only as a missing submenu.
_REQUIRED_PRESETS = {
    "To Mp4", "To Mp3", "To Png", "To Pdf",
    "To Mp4 (H.265)", "To Mp4 (AV1)", "To Mov (ProRes)",
    "To Aiff", "To Wma", "To Ac3", "To M4a (Apple Lossless)",
    "To Jp2", "To Tga", "To Epub", "To Rtf", "To Txt", "To Html", "To Csv",
    "Tempo - Pitch/To Mp3 (25% slower)", "Tempo - Pitch/To Mp3 (pitched +1st)",
    "Rotate left/To Mp4", "Rotate left/To Png",
    "Rotate right/To Mp4", "Rotate right/To Png",
    "Scale 25%/To Mp4", "Scale 25%/To Png",
    "Scale 75%/To Mp4", "Scale 75%/To Png",
    "Scale 720p/To Mp4", "Scale 1080p/To Mp4",
}


# Modules nothing imports at start-up — they are reached from inside a function
# when a window is opened or a file is picked. PyInstaller finds nested imports
# by scanning bytecode, so they do get bundled, but nothing in the build proves
# it: a module that went missing would work in every source install and raise
# ImportError the first time a user of the release binary clicked the menu
# entry that needs it. Checking them here is what makes that a build failure.
_LAZY_MODULES = (
    "fileconverter.compress",
    "fileconverter.ui.picker",
    "fileconverter.ui.preset_picker",
    "fileconverter.ui.preset_picker_tk",
    "fileconverter.ui.progress_window",
    "fileconverter.ui.progress_window_tk",
    "fileconverter.ui.settings_window",
    "fileconverter.ui.settings_window_tk",
    "fileconverter.ui.compress_window",
    "fileconverter.ui.compress_window_tk",
    "fileconverter.ui.compress_window_osa",
)


def _missing_lazy_modules() -> list[str]:
    """Which of the above are not in the bundle.

    find_spec rather than import: importing them pulls in GTK or tkinter, and
    this has to run on a headless CI box where neither may be usable. A spec
    is enough to prove the module travelled with the binary.
    """
    import importlib.util

    missing = []
    for name in _LAZY_MODULES:
        try:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
        except (ImportError, ValueError):
            missing.append(name)
    return missing


def _self_check() -> None:
    """Load settings (which loads the bundled default presets) and confirm the
    expected presets and the lazily-imported modules are present. Exits
    non-zero on a bundling regression.

    Deliberately avoids GTK and ffmpeg so it runs in a headless CI runner."""
    settings = load_settings()
    names = {p.name for p in settings.presets}
    missing = sorted(_REQUIRED_PRESETS - names)
    print(f"fileconverter {__version__}: {len(settings.presets)} presets loaded")
    if missing:
        print(f"self-check FAILED — missing presets: {missing}", file=sys.stderr)
        sys.exit(1)

    absent = _missing_lazy_modules()
    if absent:
        print(f"self-check FAILED — modules not bundled: {absent}", file=sys.stderr)
        sys.exit(1)
    print(f"self-check OK ({len(_LAZY_MODULES)} lazily-imported modules present)")


def _export_presets(path: str) -> None:
    from fileconverter.config import export_presets
    settings = load_settings()
    try:
        n = export_presets(path, settings.presets)
    except (ValueError, OSError) as e:
        print(_("Could not export presets: {error}").format(error=e), file=sys.stderr)
        sys.exit(1)
    print(_("Exported {count} presets to {path}").format(count=n, path=path))


def _summarise_names(names: list[str], limit: int = 8) -> str:
    """Names, or the first few and a count — importing a whole exported set
    would otherwise print ninety of them."""
    if len(names) <= limit:
        return ", ".join(names)
    return _("{names} and {count} more").format(
        names=", ".join(names[:limit]), count=len(names) - limit)


def _import_presets(path: str) -> None:
    from fileconverter.config import import_presets
    try:
        added, updated, unchanged = import_presets(path)
    except (ValueError, OSError) as e:
        print(_("Could not import presets: {error}").format(error=e), file=sys.stderr)
        sys.exit(1)
    if added:
        print(_("Added {count}: {names}").format(
            count=len(added), names=_summarise_names(added)))
    if updated:
        print(_("Replaced {count}: {names}").format(
            count=len(updated), names=_summarise_names(updated)))
    # Only worth a line when something else did change: on its own it says the
    # same thing as the "nothing to import" message below.
    if unchanged and (added or updated):
        print(_("Already identical: {count}").format(count=len(unchanged)))
    if not added and not updated:
        print(_("Nothing to import — those presets are already in your settings."))
        return
    # Said out loud, because nothing else would: the menu shows a name, and a
    # "To Png" that deletes the original looks exactly like one that does not.
    from fileconverter.config import load_settings, presets_worth_a_warning
    changed = set(added) | set(updated)
    moves, custom = presets_worth_a_warning(
        [p for p in load_settings().presets if p.name in changed])
    if moves:
        print("Note: after converting, these delete or archive the original "
              "file: " + _summarise_names(moves), file=sys.stderr)
    if custom:
        print("Note: these run a custom ffmpeg command: "
              + _summarise_names(custom), file=sys.stderr)
    # The menus are built from the presets, so new ones are not there to click
    # until they are rebuilt. The settings windows do this after every save.
    try:
        if sys.platform == "darwin":
            from fileconverter.integration import macos
            # Only where the Finder integration exists: refreshing builds it.
            if (macos.LOCAL_BIN / "fileconverter").exists():
                macos.refresh_services(quiet=True)
        else:
            from fileconverter.integration.install import refresh_menus
            refresh_menus()
    except Exception:                         # noqa: BLE001 - best effort
        pass


def _collect_files(args: argparse.Namespace) -> list[str]:
    """Gather input files from arguments and/or --input-files list."""
    files = list(args.files)
    if args.input_files_list:
        try:
            with open(args.input_files_list, "r") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        files.append(line)
        except OSError as e:
            print(_("Error reading input file list: {error}").format(error=e), file=sys.stderr)
            sys.exit(1)
    return [os.path.abspath(f) for f in files]


def _run_headless(jobs: list[ConversionJob], max_workers: int) -> None:
    """Run conversions without GUI (fallback when no toolkit is available)."""
    def _worker(job: ConversionJob) -> None:
        try:
            if job.state != ConversionState.FAILED:   # prepare() may have failed
                job.run()
        except Exception as e:
            job.error_message = str(e)
            job.state = ConversionState.FAILED

    # Claim every output path before any conversion starts (see prepare_all).
    prepare_all(jobs)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_worker, j) for j in jobs]
        for f in futures:
            f.result()

    failed = [j for j in jobs if j.state == ConversionState.FAILED]
    _notify_headless_result(jobs, failed)
    if failed:
        for j in failed:
            print(_("FAILED: {name} — {error}").format(
                name=j.input_filename, error=j.error_message), file=sys.stderr)
        sys.exit(1)
    else:
        for j in jobs:
            print(_("Done: {name} → {path}").format(
                name=j.input_filename, path=j.output_path))


def _notify_headless_result(jobs: list[ConversionJob], failed: list[ConversionJob]) -> None:
    """Desktop notification when launched without a terminal (e.g. from the
    file manager with no GUI toolkit) — otherwise the user gets no feedback."""
    if sys.stdout.isatty():
        return
    try:
        from fileconverter.ui import notify
        if failed:
            notify("File Converter",
                   _("{done}/{total} completed, {failed} failed").format(
                       done=len(jobs) - len(failed), total=len(jobs),
                       failed=len(failed)))
        else:
            done = len(jobs)
            if done == 1:
                notify("File Converter", _("Done: {name} → {path}").format(
                    name=jobs[0].input_filename,
                    path=os.path.basename(jobs[0].output_path)))
            else:
                notify("File Converter",
                       _("{done}/{total} completed").format(done=done, total=done))
    except Exception:
        pass


def _apply_language_from_settings() -> None:
    """Apply the saved UI language as early as possible."""
    try:
        s = load_settings()
        i18n.init(s.language)
    except Exception:
        pass


def main() -> None:
    _apply_language_from_settings()
    args = _parse_args()

    # --self-check (diagnostic: verify bundled presets load)
    if args.self_check:
        _self_check()
        return

    # --export-presets / --import-presets
    # Both may be given, and then both happen, import first: "merge this
    # file, then write out what I now have". Stopping after the export used to
    # leave the import undone with exit code 0.
    if args.import_presets:
        _import_presets(args.import_presets)
    if args.export_presets:
        _export_presets(args.export_presets)
    if args.import_presets or args.export_presets:
        return

    # --install
    if args.install:
        from fileconverter.integration import run_install
        run_install()
        return

    # --uninstall
    if args.uninstall:
        from fileconverter.integration import run_uninstall
        run_uninstall()
        return

    # --settings
    if args.settings:
        from fileconverter.ui import UINotAvailable, run_settings_auto
        try:
            run_settings_auto()
        except UINotAvailable:
            print(_("A GUI toolkit (GTK 4 or tkinter) is required for the settings window."),
                  file=sys.stderr)
            sys.exit(1)
        return

    # --pick (the frozen binary has no separate fileconverter-pick executable,
    # so the picker has to be reachable through this flag — it is what the
    # Thunar/PCManFM custom actions call)
    if args.compress:
        files = _collect_files(args)
        if not files:
            print(_("Error: no input files specified."), file=sys.stderr)
            sys.exit(1)
        from fileconverter.ui import UINotAvailable, run_compress_auto
        try:
            run_compress_auto(files)
        except UINotAvailable:
            print(_("A GUI toolkit (GTK 4 or tkinter) is required for the "
                    "compression dialog."), file=sys.stderr)
            sys.exit(1)
        return

    if args.pick:
        files = _collect_files(args)
        if not files:
            print(_("Error: no input files specified."), file=sys.stderr)
            sys.exit(1)
        from fileconverter.ui.picker import main as pick_main
        sys.argv = [sys.argv[0]] + files
        pick_main()
        return

    # No arguments at all → first-run check, then show help or run install
    if not (args.preset_name or args.preset_json or args.files
            or args.input_files_list):
        from fileconverter.integration import is_installed
        if not is_installed():
            print(_("File Converter is not set up yet. Running setup..."))
            print()
            from fileconverter.integration import run_install
            run_install()
            return
        else:
            print(f"File Converter {__version__}")
            print()
            print(_("Usage:"))
            print("  fileconverter --conversion-preset 'To Mp4' file.avi  " + _("Convert files"))
            print("  fileconverter --settings                             " + _("Open settings"))
            print("  fileconverter --install                              " + _("Re-run setup"))
            print("  fileconverter --uninstall                            " + _("Remove integration"))
            print()
            print(_("Or right-click files in your file manager!"))
            return

    if not args.preset_name and not args.preset_json:
        print(_("Error: --conversion-preset is required."), file=sys.stderr)
        print("Usage: fileconverter --conversion-preset 'To Mp4' file1.avi file2.mkv", file=sys.stderr)
        sys.exit(1)

    files = _collect_files(args)
    if not files:
        print(_("Error: no input files specified."), file=sys.stderr)
        sys.exit(1)

    for f in files:
        if not os.path.exists(f):
            print(_("Error: file not found: {path}").format(path=f), file=sys.stderr)
            sys.exit(1)

    settings = load_settings()
    preset = None
    per_file_presets = None
    if args.preset_json:
        # Presets that exist for one conversion and are never saved — what the
        # compression dialog builds after the user has chosen a size. A list is
        # accepted alongside a single object because a size target gives every
        # file a different bitrate: the alternative was one process per file,
        # which puts a progress window per file on screen and runs them all at
        # once regardless of max_simultaneous_conversions.
        import json

        from fileconverter.presets import ConversionPreset
        try:
            data = json.loads(args.preset_json)
            # from_dict indexes straight into the mapping, so a payload that
            # is a bare string or null reaches it as one and comes back as an
            # AttributeError — a traceback where this block is trying to print
            # a sentence. Check the shape before handing it over.
            if not isinstance(data, (dict, list)):
                raise TypeError(f"expected an object or a list, got "
                                f"{type(data).__name__}")
            if isinstance(data, list) and not all(
                    isinstance(d, dict) for d in data):
                raise TypeError("every entry must be an object")
            if isinstance(data, list):
                per_file_presets = [ConversionPreset.from_dict(d) for d in data]
                if len(per_file_presets) != len(files):
                    print(_("Error: --preset-json has {presets} presets for "
                            "{files} files.").format(presets=len(per_file_presets),
                                                     files=len(files)),
                          file=sys.stderr)
                    sys.exit(1)
                preset = per_file_presets[0]
            else:
                preset = ConversionPreset.from_dict(data)
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            print(_("Error: --preset-json is not a valid preset: {error}")
                  .format(error=e), file=sys.stderr)
            sys.exit(1)
    else:
        try:
            preset = find_preset(settings.presets, args.preset_name)
        except AmbiguousPreset as e:
            print(_("Error: '{name}' matches more than one preset.")
                  .format(name=args.preset_name), file=sys.stderr)
            for candidate in e.candidates:
                print(f"  - {candidate}", file=sys.stderr)
            sys.exit(1)

    if preset is None:
        print(_("Error: preset '{name}' not found.").format(name=args.preset_name), file=sys.stderr)
        print(_("Available presets:"), file=sys.stderr)
        for p in settings.presets:
            print(f"  - {p.name}", file=sys.stderr)
        sys.exit(1)

    # Resolve hardware acceleration
    from fileconverter.jobs.ffmpeg import resolve_hwaccel
    hw_accel = resolve_hwaccel(settings.hardware_acceleration)
    if args.verbose and hw_accel != "off":
        print(_("Hardware acceleration: {mode}").format(mode=hw_accel), file=sys.stderr)

    if per_file_presets:
        jobs = [create_job(p, f, hw_accel=hw_accel)
                for p, f in zip(per_file_presets, files)]
    else:
        jobs = [create_job(preset, f, hw_accel=hw_accel) for f in files]

    # Asked for by name (#12): a script, a cron job or a terminal user who
    # does not want a window appearing over their work.
    if args.no_gui or os.environ.get("FILECONVERTER_NO_GUI", "") not in ("", "0"):
        _run_headless(jobs, settings.max_simultaneous_conversions)   # exits 1 on failure
        return

    from fileconverter.ui import UINotAvailable, run_with_progress_auto
    try:
        run_with_progress_auto(jobs, settings)
    except UINotAvailable:
        if args.verbose:
            print(_("No GUI toolkit available, running headless."), file=sys.stderr)
        _run_headless(jobs, settings.max_simultaneous_conversions)   # exits 1 on failure
        return

    # The window closed without any job starting, and nobody cancelled: the UI
    # failed in a way it couldn't tell us about (a GUI toolkit that swallows
    # its own errors). Do the work rather than exit silently having converted
    # nothing.
    untouched = all(j.state in (ConversionState.UNKNOWN, ConversionState.READY)
                    for j in jobs)
    if untouched and not any(j.cancel_requested for j in jobs):
        if args.verbose:
            print(_("The progress window did not run the conversion; "
                    "falling back to headless."), file=sys.stderr)
        _run_headless(jobs, settings.max_simultaneous_conversions)
        return

    # The window reports failures visually, but a terminal or a script that
    # called us gets nothing back — so mirror the headless behaviour: print
    # what failed and exit non-zero.
    failed = [j for j in jobs if j.state == ConversionState.FAILED]
    if failed:
        for j in failed:
            print(_("FAILED: {name} — {error}").format(
                name=j.input_filename, error=j.error_message), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
