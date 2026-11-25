"""Conversion preset model — ported from ConversionPreset.cs."""

from __future__ import annotations
import os
from dataclasses import dataclass, field


def sanitise_name(name: str) -> str:
    """A preset name with nothing in it that can escape a menu file.

    Preset names are interpolated straight into `Name=` and `Exec=` lines of
    .desktop and .nemo_action files, which are line-based ini formats. A name
    containing a newline therefore closes the value it is in and opens a new
    key — and because the injected line lands after the real `Exec=`, it is the
    one the file manager runs. That turns "import this preset file I made for
    you" into arbitrary command execution from the right-click menu.

    Control characters are stripped rather than rejected: a name is a label,
    the user meant the visible part of it, and refusing the whole preset would
    lose the other nineteen in a shared file over one bad character.
    """
    cleaned = "".join(c for c in str(name) if c.isprintable() or c == " ")
    return cleaned.strip()


# A preset whose output_type is this converts to whatever the input already is.
# Spelled as a phrase rather than a code word so it can be its own label: the
# three settings windows all show output_type verbatim in a dropdown, and a
# bare "same" sitting between "rtf" and "tga" reads as a format nobody knows.
SAME_AS_INPUT = "same as input"

# What a preset may do with the original once the conversion is done.
POST_ACTIONS = ("none", "archive", "delete")

# Extensions with no builder of their own, mapped to the one that writes them.
# Without this, compressing a .jpeg or a .tif would look for a "_build_jpeg".
_SAME_ALIASES = {
    "jpeg": "jpg", "tif": "tiff", "jfif": "jpg", "m4v": "mp4",
    "qt": "mov", "oga": "ogg", "aif": "aiff", "mpeg": "mpg",
}


@dataclass
class ConversionPreset:
    name: str
    output_type: str
    input_types: list[str] = field(default_factory=list)
    input_post_action: str = "none"  # none | archive | delete
    output_template: str = "(p)(f)"
    settings: dict = field(default_factory=dict)

    @property
    def folder_path(self) -> list[str]:
        """Return folder hierarchy from preset name (e.g. 'Video/To Mp4' -> ['Video'])."""
        parts = self.name.split("/")
        return parts[:-1]

    @property
    def short_name(self) -> str:
        """Return the leaf name (e.g. 'Video/To Mp4' -> 'To Mp4')."""
        return self.name.split("/")[-1]

    @property
    def menu_label(self) -> str:
        """Label for a menu that cannot nest (e.g. 'Scale 720p → To Mp4').

        Nested menus should use folder_path and short_name and show the leaf on
        its own. This is for the flat ones — Nemo actions, Dolphin's single-level
        service submenu, macOS Quick Actions — where short_name alone would
        print "To Mp4" seven times with nothing to tell the entries apart.
        """
        if not self.folder_path:
            return self.short_name
        return " → ".join(self.folder_path + [self.short_name])

    def get_setting(self, key: str, default=None):
        return self.settings.get(key, default)

    def get_setting_bool(self, key: str, default: bool = False) -> bool:
        val = self.settings.get(key, default)
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.lower() in ("true", "1", "yes")
        return bool(val)

    def get_setting_int(self, key: str, default: int = 0) -> int:
        """The setting as an int, falling back to `default` if it isn't one.

        Settings come from a YAML file a user is invited to edit by hand, so a
        value that won't convert is a typo, not a programming error. Raising
        here would abort the conversion with a bare ValueError from deep inside
        an argument builder; the caller asked for an int with a default and is
        entitled to get one.
        """
        try:
            return int(self.settings.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_setting_float(self, key: str, default: float = 0.0) -> float:
        """The setting as a float, falling back to `default` if it isn't one.

        See get_setting_int: a hand-edited value must degrade to the default
        rather than take the conversion down.
        """
        try:
            return float(self.settings.get(key, default))
        except (TypeError, ValueError):
            return default

    def resolved_output_type(self, input_path: str) -> str:
        """The output format for this input.

        Normally just `output_type`. A preset that says SAME_AS_INPUT answers
        with the input's own extension instead, which is what "compress this"
        means: a smaller file of the kind you already had. Anything else would
        be a conversion wearing a compression label — handing back an .mp4 for
        the .mkv you right-clicked.
        """
        if self.output_type != SAME_AS_INPUT:
            return self.output_type
        ext = os.path.splitext(input_path)[1].lower().lstrip(".")
        # Aliases: the encoder is picked by output type, and these spellings
        # have no builder of their own.
        return _SAME_ALIASES.get(ext, ext)

    def accepts_extension(self, ext: str) -> bool:
        return ext.lower().lstrip(".") in self.input_types

    def accepts_all_extensions(self, extensions: list[str]) -> bool:
        """True only if every given extension is accepted.

        An empty list means the selection had no usable extension (a file
        named `README`, a folder): nothing can be converted, so no preset
        accepts it. Plain `all([])` would be True and offer every preset.
        """
        if not extensions:
            return False
        return all(self.accepts_extension(e) for e in extensions)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "output_type": self.output_type,
            "input_types": self.input_types,
            "input_post_action": self.input_post_action,
            "output_template": self.output_template,
            "settings": self.settings,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ConversionPreset:
        # Coerce container fields: a hand-edited config can carry `settings:`
        # or `input_types:` as null, which would later raise deep in a
        # conversion (get_setting on None, iterating None).
        input_types = data.get("input_types")
        if not isinstance(input_types, list):
            input_types = []
        settings = data.get("settings")
        if not isinstance(settings, dict):
            settings = {}
        template = data.get("output_template")
        if not isinstance(template, str) or not template:
            template = "(p)(f)"
        # Every setting is a number, a string or a switch. Anything nested is
        # not one of ours, and a shared file can use YAML aliases to make ten
        # lines unfold into megabytes that would then be saved on every write.
        settings = {str(k): v for k, v in settings.items()
                    if v is None or isinstance(v, (str, int, float, bool))}
        # An unknown action must not be kept as written: "delete" is one of
        # the three, and a typo beside it should never be read as it.
        post_action = data.get("input_post_action", "none")
        if post_action not in POST_ACTIONS:
            post_action = "none"
        return cls(
            name=sanitise_name(data["name"]),
            output_type=str(data["output_type"]),
            input_types=[str(e).lower().lstrip(".") for e in input_types
                         if isinstance(e, (str, int))],
            input_post_action=post_action,
            output_template=template,
            settings=settings,
        )
