"""Configuration loading and saving — YAML-based settings in ~/.config/fileconverter/."""

from __future__ import annotations
import os
import shutil
import tempfile
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from fileconverter.i18n import _
from fileconverter.presets import ConversionPreset

# The nice level the settings checkbox turns on. 10 is a real yield without
# being the 19 that starves a conversion behind any busy background task.
DEFAULT_NICENESS = 10

# `or`, not a default: XDG_CONFIG_HOME set but empty means "unset" by the spec,
# and read literally it put the settings in ./fileconverter of whatever folder
# the command was run from.
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "fileconverter"
CONFIG_FILE = CONFIG_DIR / "settings.yaml"

# resources/ lives INSIDE the package so a pip install ships it too (outside,
# it was simply not installed and the tool started with zero presets).
# PyInstaller bundles data files into sys._MEIPASS.
_BASE_DIR = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
DEFAULT_PRESETS_FILE = _BASE_DIR / "resources" / "default_presets.yaml"


HWACCEL_MODES = ["off", "auto", "nvenc", "vaapi", "videotoolbox"]

# Human-readable labels for HWACCEL_MODES, index-aligned — shared by the GTK
# and tkinter settings windows so the dropdowns can't drift apart.
HWACCEL_LABELS = ["Off", "Auto-detect", "NVENC (NVIDIA)", "VAAPI (AMD/Intel)",
                  "VideoToolbox (Apple)"]


CURRENT_VERSION = 2


@dataclass
class Settings:
    max_simultaneous_conversions: int = 2
    exit_when_done: bool = True
    exit_delay_seconds: int = 3
    hardware_acceleration: str = "off"  # off | auto | nvenc | vaapi | videotoolbox
    language: str = "auto"  # auto (system) | locale code like "it_IT"
    # Nice value for the tools we spawn. 0 is "same as us"; positive yields CPU
    # to everything else, which only costs anything while something else wants
    # it. Off by default so a conversion behaves as it always has unless asked.
    conversion_niceness: int = 0
    presets: list[ConversionPreset] = field(default_factory=list)
    # Bundled presets the user deleted. Without this, the additive merge in
    # load_settings() would re-add them on the very next load, making "Remove"
    # in the settings window impossible.
    removed_presets: list[str] = field(default_factory=list)
    version: int = CURRENT_VERSION

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "max_simultaneous_conversions": self.max_simultaneous_conversions,
            "exit_when_done": self.exit_when_done,
            "exit_delay_seconds": self.exit_delay_seconds,
            "hardware_acceleration": self.hardware_acceleration,
            "language": self.language,
            "conversion_niceness": self.conversion_niceness,
            "removed_presets": list(self.removed_presets),
            "presets": [p.to_dict() for p in self.presets],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        # Tolerate a hand-edited or crash-truncated config: coerce every field
        # instead of trusting it. A wrong type here used to be a raw traceback
        # at startup that bricked the app until the YAML was fixed by hand.
        if not isinstance(data, dict):
            data = {}

        hw = data.get("hardware_acceleration", "off")
        if hw not in HWACCEL_MODES:
            hw = "off"

        def _int(key, default, lo, hi):
            try:
                return max(lo, min(hi, int(data.get(key, default))))
            except (TypeError, ValueError, OverflowError):   # .inf overflows
                return default

        def _bool(key, default):
            val = data.get(key, default)
            return bool(val) if isinstance(val, (bool, int)) else default

        raw_presets = data.get("presets")
        if not isinstance(raw_presets, list):
            raw_presets = []
        presets = []
        for p in raw_presets:
            if not isinstance(p, dict) or not p.get("name") or not p.get("output_type"):
                continue   # skip a malformed preset rather than crash the load
            try:
                presets.append(ConversionPreset.from_dict(p))
            except (TypeError, ValueError, KeyError):
                continue

        removed = data.get("removed_presets")
        removed = [str(n) for n in removed] if isinstance(removed, list) else []

        lang = data.get("language", "auto")
        if not isinstance(lang, str):
            lang = "auto"

        return cls(
            max_simultaneous_conversions=_int("max_simultaneous_conversions", 2, 1, 16),
            exit_when_done=_bool("exit_when_done", True),
            exit_delay_seconds=_int("exit_delay_seconds", 3, 0, 3600),
            # Floor of 0: a negative nice value raises priority, which only root
            # may do — a well-meant -5 in a config would make every conversion
            # fail to launch instead of running faster.
            conversion_niceness=_int("conversion_niceness", 0, 0, 19),
            hardware_acceleration=hw,
            language=lang,
            presets=presets,
            removed_presets=removed,
            version=_int("version", 1, 1, 9999),
        )


def ensure_config() -> None:
    """Create config directory and copy default presets if settings.yaml doesn't exist."""
    # A config directory that cannot be written (owned by root, managed
    # read-only by a dotfile tool) is not a reason to convert nothing: the
    # bundled defaults are loaded from the package instead.
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not CONFIG_FILE.exists() and DEFAULT_PRESETS_FILE.exists():
            shutil.copy2(DEFAULT_PRESETS_FILE, CONFIG_FILE)
    except OSError:
        pass


def _load_default_settings() -> Settings | None:
    if not DEFAULT_PRESETS_FILE.exists():
        return None
    with open(DEFAULT_PRESETS_FILE, "r") as f:
        data = yaml.safe_load(f) or {}
    return Settings.from_dict(data)


def load_settings() -> Settings:
    """Load settings from YAML config, falling back to defaults.

    Every load runs an additive merge: any default preset whose name is
    missing from the user config is appended.

    When the user config version is older than the bundled default version,
    we also union the input_types of presets that exist in both — so a user
    who hasn't customised inputs picks up newly supported formats. User
    settings (quality, scale, etc.) are never touched.
    """
    ensure_config()
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r") as f:
                text = f.read()
            # Empty is not "no settings", it is a file caught mid-write or cut
            # short by a crash. Read as an empty mapping it was merged with the
            # defaults and saved back, which replaced every preset the user
            # had made with the stock list, for good.
            if not text.strip():
                raise ValueError("settings.yaml is empty")
            data = yaml.safe_load(text)
            if data is None:
                data = {}             # comments only: a file with no settings
            if not isinstance(data, dict):
                raise ValueError("settings.yaml is not a mapping")
        except (yaml.YAMLError, ValueError, OSError) as e:
            # A corrupt config (hand-edited, or truncated by a crash/power
            # loss) must not brick the app. Preserve the bad file for the
            # user, then fall back to bundled defaults.
            try:
                backup = CONFIG_FILE.with_suffix(".yaml.bak")
                if not CONFIG_FILE.read_text(errors="replace").strip():
                    # Nothing worth keeping, and an older backup may be.
                    raise OSError("empty")
                shutil.copy2(CONFIG_FILE, backup)
                print(f"fileconverter: settings.yaml unreadable ({e}); "
                      f"backed up to {backup}, using defaults", file=sys.stderr)
            except OSError:
                pass
            defaults = _load_default_settings()
            return defaults if defaults is not None else Settings()

        settings = Settings.from_dict(data)

        defaults = _load_default_settings()
        if defaults is not None:
            changed = False
            existing = {p.name: p for p in settings.presets}
            removed = set(settings.removed_presets)

            for d in defaults.presets:
                if d.name in removed:
                    continue          # the user deleted it — stay deleted
                if d.name not in existing:
                    settings.presets.append(d)
                    changed = True
                elif (d.get_setting_bool("must_be_smaller", False)
                      and "must_be_smaller" not in existing[d.name].settings):
                    # A Compress preset saved before the marker existed keeps
                    # every setting the user gave it and gains the one thing
                    # it could not have had.
                    existing[d.name].settings["must_be_smaller"] = True
                    changed = True
                elif settings.version < CURRENT_VERSION:
                    # Union input_types so older configs gain newly supported inputs.
                    user_p = existing[d.name]
                    merged = sorted(set(user_p.input_types) | set(d.input_types))
                    if merged != user_p.input_types:
                        user_p.input_types = merged
                        changed = True

            if settings.version < CURRENT_VERSION:
                settings.version = CURRENT_VERSION
                changed = True

            if changed:
                try:
                    save_settings(settings)
                except OSError:
                    # Read-only settings: the merge still applies to this
                    # run, it just is not remembered.
                    pass
        return settings

    defaults = _load_default_settings()
    if defaults is not None:
        return defaults

    return Settings()


PRESET_FILE_KEY = "fileconverter_presets"
PRESET_FILE_VERSION = 1


def export_presets(path, presets: list[ConversionPreset]) -> int:
    """Write presets to a shareable file. Returns how many were written.

    A standalone file rather than a copy of settings.yaml: it carries no paths,
    no language, no window preferences — nothing personal, and nothing that
    would make sense only on the machine it came from.
    """
    if not presets:
        raise ValueError(_("There are no presets to export."))
    data = {
        PRESET_FILE_KEY: PRESET_FILE_VERSION,
        "presets": [p.to_dict() for p in presets],
    }
    path = Path(path).expanduser()
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False,
                  allow_unicode=True)
    return len(presets)


def read_preset_file(path) -> list[ConversionPreset]:
    """Parse an exported preset file into presets.

    Also accepts a whole settings.yaml, because "send me your settings file" is
    what people will actually do. Malformed entries are skipped rather than
    fatal — one bad preset in a shared file shouldn't cost the user the other
    nineteen. Raises ValueError, with a message worth showing, when there is
    nothing usable at all.
    """
    path = Path(path).expanduser()
    try:
        with open(path, "r") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        raise ValueError(_("File not found: {path}").format(path=path))
    except (OSError, yaml.YAMLError) as e:
        raise ValueError(_("Could not read {path}: {error}").format(path=path, error=e))

    if not isinstance(data, dict):
        raise ValueError(_("{path} is not a preset file.").format(path=path))
    raw = data.get("presets")
    if not isinstance(raw, list) or not raw:
        raise ValueError(_("{path} contains no presets.").format(path=path))

    presets = []
    for p in raw:
        if not isinstance(p, dict) or not p.get("name") or not p.get("output_type"):
            continue
        # A name and a type are words. A number or a mapping in their place is
        # a damaged file, and str() of it would become a menu entry.
        if not isinstance(p["name"], str) or not isinstance(p["output_type"], str):
            continue
        try:
            preset = ConversionPreset.from_dict(p)
        except (TypeError, ValueError, KeyError):
            continue
        if not preset.name.strip():
            continue          # nothing left once the control characters went
        presets.append(preset)
    if not presets:
        raise ValueError(_("{path} contains no usable presets.").format(path=path))
    return presets


def presets_worth_a_warning(presets) -> tuple[list[str], list[str]]:
    """Names of the presets that do more than convert: (moves_original, custom).

    The first delete or archive the file they are run on. The second pass an
    ffmpeg command line of the author's choosing. Both are legitimate, and
    both are things to know before clicking a preset someone else wrote.
    """
    moves = [p.name for p in presets if p.input_post_action in ("delete", "archive")]
    custom = [p.name for p in presets
              if p.get_setting_bool("enable_ffmpeg_custom_command", False)
              and p.get_setting("ffmpeg_custom_command", "")]
    return moves, custom


def import_presets(path, settings: Settings | None = None):
    """Merge presets from a file into the settings, and save.

    Matching is by name: an imported preset replaces the one it shares a name
    with, and is appended otherwise. Replacing is the point — the reason to
    import someone's "To Mp4" is to get their "To Mp4" — and a preset the user
    had previously deleted comes back, since save_settings derives the removed
    list from what is present.

    A preset identical to the one already there counts as unchanged, not as a
    replacement. This is not cosmetic: the realistic way to share presets is to
    send the whole exported set, so of 94 incoming presets 92 are the untouched
    defaults and 2 are the ones worth knowing about. Reporting "replaced 94"
    buries exactly the information the user opened the terminal for.

    Returns (added, updated, unchanged) as lists of names.
    """
    incoming = read_preset_file(path)
    settings = settings if settings is not None else load_settings()

    by_name = {p.name: i for i, p in enumerate(settings.presets)}
    added, updated, unchanged = [], [], []
    for p in incoming:
        if p.name in by_name:
            current = settings.presets[by_name[p.name]]
            if current.to_dict() == p.to_dict():
                unchanged.append(p.name)
                continue
            settings.presets[by_name[p.name]] = p
            updated.append(p.name)
        else:
            by_name[p.name] = len(settings.presets)
            settings.presets.append(p)
            added.append(p.name)

    save_settings(settings)
    return added, updated, unchanged


def save_settings(settings: Settings) -> None:
    """Save settings to YAML config file.

    Records which bundled presets are currently absent, so the additive merge
    in load_settings() doesn't resurrect the ones the user removed. Deleting a
    preset and re-adding it by name later simply clears it from the list.
    """
    defaults = _load_default_settings()
    if defaults is not None:
        present = {p.name for p in settings.presets}
        settings.removed_presets = sorted(
            {d.name for d in defaults.presets} - present
        )

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _write_atomically(
        CONFIG_FILE,
        yaml.dump(settings.to_dict(), default_flow_style=False,
                  sort_keys=False, allow_unicode=True))


def _write_atomically(path: Path, text: str) -> None:
    """Replace `path` with `text` so that no reader ever sees half of it.

    Written beside the file and renamed over it. Opening the real file for
    writing empties it first, and for the length of the write (tens of
    milliseconds for a hundred presets) another File Converter starting up
    reads an empty or cut-off file: two right-clicks in a row were enough.

    A symlinked settings file (dotfile managers) is followed, so the link
    stays a link and its target is what gets replaced.
    """
    target = Path(os.path.realpath(path))
    try:
        mode = target.stat().st_mode & 0o777
    except OSError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
