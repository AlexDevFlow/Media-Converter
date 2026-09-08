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
    """Nemo actions, Dolphin's single-level submenu and macOS Quick Actions are
    all flat lists. Two presets sharing a label there is a coin flip for the
    user."""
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

def test_nemo_actions_are_distinguishable(tmp_path, monkeypatch):
    """Really runs the writer and reads what it put on disk — the labels are
    built there, so recomputing them in the test would prove nothing."""
    from pathlib import Path

    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")

    assert install._install_nemo_actions() is True

    written = list((tmp_path / ".local/share/nemo/actions").glob("*.nemo_action"))
    assert len(written) == len(_presets()), "one action per preset"

    names = []
    for f in written:
        for line in f.read_text().splitlines():
            if line.startswith("Name="):
                names.append(line[5:])
    dupes = {k: v for k, v in Counter(names).items() if v > 1}
    assert not dupes, f"Nemo would show identical actions: {dupes}"
    assert "File Converter: Scale 720p → To Mp4" in names


def test_a_preset_that_needs_no_folder_reads_naturally():
    """The disambiguation must not disfigure the common case."""
    plain = [p for p in _presets() if not p.folder_path]
    assert plain, "expected some top-level presets"
    for p in plain:
        assert "→" not in p.menu_label
