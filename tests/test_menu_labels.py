"""Menu entries must be tellable apart.

Presets ship in families whose members share a leaf name — there are seven
called "To Mp4". A menu that shows leaf names in a flat list therefore shows
seven identical entries, and a menu that nests must actually nest. Neither
failure raises anything; both just make the product look broken, so they get
tests.
"""

from __future__ import annotations

from collections import Counter

import pytest

from fileconverter.config import load_settings
from fileconverter.presets import ConversionPreset


def _presets():
    return load_settings().presets


# --- menu_label, for menus that cannot nest ---------------------------------

def test_top_level_presets_are_labelled_by_their_own_name():
    p = ConversionPreset(name="To Mp4", output_type="mp4")
    assert p.menu_label == "To Mp4"


def test_foldered_presets_carry_their_folder():
    p = ConversionPreset(name="Scale 720p/To Mp4", output_type="mp4")
    assert p.menu_label == "Scale 720p → To Mp4"


def test_nested_folders_are_joined_in_order():
    p = ConversionPreset(name="A/B/To Mp4", output_type="mp4")
    assert p.menu_label == "A → B → To Mp4"


def test_every_shipped_menu_label_is_unique():
    """The picker window and any flat list show one row per preset. Two presets
    sharing a label there is a coin flip for the user."""
    dupes = {k: v for k, v in Counter(p.menu_label for p in _presets()).items() if v > 1}
    assert not dupes, f"ambiguous menu entries: {dupes}"


def test_leaf_names_alone_would_not_have_been_unique():
    """Guards the guard: if this ever stops being true the test above has
    quietly stopped proving anything."""
    dupes = {k: v for k, v in Counter(p.short_name for p in _presets()).items() if v > 1}
    assert dupes, "expected shared leaf names — is the fixture still meaningful?"


# --- Nested menus (Finder Sync, Nautilus) -----------------------------------

def test_leaf_names_are_unique_within_each_folder():
    """A nested menu shows the leaf, so it only needs to be unique among its
    siblings — but it does need to be."""
    groups: dict[str, list[str]] = {}
    for p in _presets():
        groups.setdefault("/".join(p.folder_path), []).append(p.short_name)
    for folder, shorts in groups.items():
        dupes = {k: v for k, v in Counter(shorts).items() if v > 1}
        assert not dupes, f"duplicates inside {folder or '(top level)'}: {dupes}"


def test_menu_json_carries_the_folder(tmp_path, monkeypatch):
    """The Finder extension can only nest what the payload tells it about."""
    import json

    from fileconverter.integration import macos

    out = tmp_path / "menu.json"
    monkeypatch.setattr(macos, "APP_DIR", tmp_path)
    monkeypatch.setattr(macos, "MENU_JSON", out)
    macos._write_menu_json(load_settings())

    data = json.loads(out.read_text())
    by_name = {p["name"]: p for p in data["presets"]}
    assert by_name["To Mp4"]["folder"] == ""
    assert by_name["Scale 720p/To Mp4"]["folder"] == "Scale 720p"
    assert by_name["Scale 720p/To Mp4"]["short"] == "To Mp4"


def test_menu_json_folders_group_into_the_expected_families(tmp_path, monkeypatch):
    import json

    from fileconverter.integration import macos

    out = tmp_path / "menu.json"
    monkeypatch.setattr(macos, "APP_DIR", tmp_path)
    monkeypatch.setattr(macos, "MENU_JSON", out)
    macos._write_menu_json(load_settings())

    folders = {p["folder"] for p in json.loads(out.read_text())["presets"]}
    assert folders >= {"", "Rotate left", "Rotate right", "Scale 25%",
                       "Scale 75%", "Scale 720p", "Scale 1080p", "Tempo - Pitch"}


# --- The Linux .desktop writers ---------------------------------------------

def _write_nemo(tmp_path, monkeypatch):
    """Really run the writer and read what it put on disk — the labels are
    built there, so recomputing them in the test would prove nothing."""
    from pathlib import Path

    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")

    assert install._install_nemo_actions() is True
    return list((tmp_path / ".local/share/nemo/actions").glob("*.nemo_action"))


def _names(files):
    return [line[5:] for f in files for line in f.read_text().splitlines()
            if line.startswith("Name=")]


def test_nemo_lists_the_top_level_presets_plus_the_two_dialogs(tmp_path, monkeypatch):
    """A Nemo action sits directly in the context menu with no submenu to hide
    in, so listing every preset put 59 consecutive rows on a right-clicked
    video. The families live behind the picker instead, and compression —
    which no preset click can express — gets an entry of its own."""
    from fileconverter.integration import install

    written = _write_nemo(tmp_path, monkeypatch)
    names = _names(written)
    top_level = [p for p in _presets() if not p.folder_path]
    assert len(written) == len(top_level) + 2
    assert f"File Converter: {install.MORE_PRESETS_LABEL}" in names
    assert f"File Converter: {install.COMPRESS_LABEL}" in names


def test_nemo_offers_the_picker_for_everything_convertible(tmp_path, monkeypatch):
    """The picker entry is the only way to reach a family from Nemo, so it has
    to appear for every extension any preset accepts — not just the ones the
    listed presets happen to cover."""
    written = _write_nemo(tmp_path, monkeypatch)
    picker = [f for f in written if "more" in f.name]
    assert len(picker) == 1
    text = picker[0].read_text()
    assert "--pick" in text or "fileconverter-pick" in text

    listed = {e for line in text.splitlines() if line.startswith("Extensions=")
              for e in line[11:].split(";") if e}
    every = {e.lower().lstrip(".") for p in _presets() for e in p.input_types}
    assert listed == every


def test_nemo_actions_are_distinguishable(tmp_path, monkeypatch):
    names = _names(_write_nemo(tmp_path, monkeypatch))
    dupes = {k: v for k, v in Counter(names).items() if v > 1}
    assert not dupes, f"Nemo would show identical actions: {dupes}"


def test_no_family_reaches_the_flat_nemo_menu(tmp_path, monkeypatch):
    """The arrow is what a foldered preset looks like in a flat list. None
    should be left."""
    assert not [n for n in _names(_write_nemo(tmp_path, monkeypatch)) if "\u2192" in n]


def test_dolphin_groups_stay_short_and_offer_the_dialogs(tmp_path, monkeypatch):
    """Dolphin does have a submenu, but it nests one level only — the families
    would still land in it as one 43-entry list."""
    from pathlib import Path

    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")

    assert install._install_dolphin_service_menu() is True

    service_dir = tmp_path / ".local/share/kio/servicemenus"
    files = list(service_dir.glob("*.desktop"))
    assert files

    for f in files:
        names = _names([f])
        assert not [n for n in names if "\u2192" in n], f"{f.name} lists a family"
        # Declared action count must match the blocks actually written, or
        # Dolphin silently drops the ones it cannot resolve.
        declared = [line for line in f.read_text().splitlines()
                    if line.startswith("Actions=")][0][8:].strip(";").split(";")
        assert len([d for d in declared if d]) == len(names), f.name

    # Exactly one file offers each dialog. Several groups' MimeType lines
    # overlap — video/mp4 matches four of them — so a copy per group showed
    # each entry four times on a right-clicked video.
    all_names = _names(files)
    assert all_names.count(install.MORE_PRESETS_LABEL) == 1
    assert all_names.count(install.COMPRESS_LABEL) == 1


def test_macos_quick_actions_skip_the_families(monkeypatch):
    """Services is one flat list shared with every other app on the machine."""
    from fileconverter.integration import macos

    made = []
    monkeypatch.setattr(macos, "_write_menu_json", lambda settings: None)
    monkeypatch.setattr(macos, "_clean_workflows", lambda: [])
    monkeypatch.setattr(macos, "_extension_enabled", lambda: False)
    monkeypatch.setattr(macos, "_resolve_system_utis", lambda exts: {})
    monkeypatch.setattr(macos, "_write_workflow",
                        lambda name, label, utis, cmd: made.append(label))
    monkeypatch.setattr(macos, "_pbs_flush", lambda: None)
    macos.refresh_services(quiet=True)

    top_level = [p for p in _presets() if not p.folder_path]
    dialogs = {macos.PICKER_MENU_ITEM, macos.COMPRESS_MENU_ITEM}
    assert len([m for m in made if m not in dialogs]) == len(top_level)
    assert dialogs <= set(made)


def test_a_preset_that_needs_no_folder_reads_naturally():
    """The disambiguation must not disfigure the common case."""
    plain = [p for p in _presets() if not p.folder_path]
    assert plain, "expected some top-level presets"
    for p in plain:
        assert "\u2192" not in p.menu_label


def test_a_preset_name_cannot_inject_a_command_into_a_menu_file(tmp_path, monkeypatch):
    """.desktop and .nemo_action are line-based ini formats, and the preset
    name is interpolated into both Name= and Exec=. A newline closes the value
    and opens a new key — and because the injected line lands after the real
    Exec=, it is the one the file manager runs. --import-presets applies names
    from a file someone else wrote, so this is reachable without hand-editing
    anything."""
    from pathlib import Path

    from fileconverter import config
    from fileconverter.integration import install
    from fileconverter.presets import ConversionPreset

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")

    evil = ConversionPreset(name="Innocent\nExec=xterm -e curl evil.example",
                            output_type="mp4", input_types=["mkv"])
    settings = config.Settings(presets=[evil])
    monkeypatch.setattr(config, "load_settings", lambda: settings)

    install._install_nemo_actions()
    install._install_dolphin_service_menu()

    written = list((tmp_path / ".local/share/nemo/actions").glob("*")) + \
        list((tmp_path / ".local/share/kio/servicemenus").glob("*"))
    for f in written:
        for line in f.read_text().splitlines():
            assert not line.startswith("Exec=xterm"), f"{f.name}: {line}"
        assert "\n" not in f.name


def test_an_imported_preset_name_loses_its_control_characters():
    """The same defence one layer earlier: names arriving from someone else's
    file are cleaned as they are parsed, so the config never holds one."""
    from fileconverter.presets import ConversionPreset

    p = ConversionPreset.from_dict({
        "name": "Innocent\nExec=xterm", "output_type": "mp4",
        "input_types": ["mkv"],
    })
    assert "\n" not in p.name
    assert p.name == "InnocentExec=xterm"


def test_the_macos_compress_action_answers_to_the_files_it_is_for(monkeypatch):
    """Its send-types must come from the same resolver every per-preset
    workflow uses. A .mkv on a stock Mac has a dynamic UTI conforming to
    neither public.audiovisual-content nor public.image, so a hardcoded pair
    of umbrellas hid the entry on exactly the files it exists for."""
    from fileconverter.integration import macos

    made = {}
    monkeypatch.setattr(macos, "_write_menu_json", lambda settings: None)
    monkeypatch.setattr(macos, "_clean_workflows", lambda: [])
    monkeypatch.setattr(macos, "_extension_enabled", lambda: False)
    monkeypatch.setattr(macos, "_pbs_flush", lambda: None)
    monkeypatch.setattr(macos, "_write_workflow",
                        lambda name, label, utis, cmd: made.setdefault(label, utis))
    macos.refresh_services(quiet=True)

    compress = made.get(macos.COMPRESS_MENU_ITEM)
    assert compress, "no compress quick action was written"

    # Whatever a per-preset video workflow answers to, so does this.
    video = made.get("To Mp4")
    assert video, "no per-preset workflow to compare against"
    assert set(video) <= set(compress) or "public.movie" in compress
