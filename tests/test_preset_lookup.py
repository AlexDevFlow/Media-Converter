"""Finding a preset by the name someone typed.

The shipped names are capitalised "To Mp4", and MP4 is how anyone writes that
format — so typing the name from memory misses on the one character nobody
would think to check, and the reward is 97 lines of "available presets".
"""

from __future__ import annotations

import pytest

from fileconverter.cli import AmbiguousPreset, find_preset
from fileconverter.presets import ConversionPreset


def _p(name, output_type="mp4"):
    return ConversionPreset(name=name, output_type=output_type,
                            input_types=["mkv"])


@pytest.fixture
def presets():
    return [_p("To Mp4"), _p("To Mp3", "mp3"), _p("Compress/Light")]


@pytest.mark.parametrize("typed", ["To Mp4", "To MP4", "to mp4", "TO MP4", "tO mP4"])
def test_capitalisation_does_not_have_to_be_guessed(presets, typed):
    assert find_preset(presets, typed).name == "To Mp4"


def test_a_name_that_is_not_there_is_still_not_there(presets):
    assert find_preset(presets, "To Mp99") is None


def test_a_foldered_preset_is_found_the_same_way(presets):
    assert find_preset(presets, "compress/light").name == "Compress/Light"


def test_an_exact_match_wins_over_a_loose_one():
    """A user who has deliberately made both spellings gets the one they
    typed, not whichever the list happened to hold first."""
    presets = [_p("MY PRESET", "mp3"), _p("My Preset")]
    assert find_preset(presets, "My Preset").output_type == "mp4"
    assert find_preset(presets, "MY PRESET").output_type == "mp3"


def test_two_loose_matches_are_a_question_not_a_guess():
    """Converting with the wrong preset is worse than not converting."""
    presets = [_p("My Preset"), _p("MY PRESET")]
    with pytest.raises(AmbiguousPreset) as e:
        find_preset(presets, "my preset")
    assert sorted(e.value.candidates) == ["MY PRESET", "My Preset"]


def test_accents_and_case_fold_together():
    presets = [_p("Größe")]
    assert find_preset(presets, "GRÖSSE").name == "Größe"


def test_the_shipped_presets_have_no_case_collisions():
    """The loose match is only unambiguous while this holds."""
    from collections import Counter

    from fileconverter.config import load_settings

    folded = Counter(p.name.casefold() for p in load_settings().presets)
    assert not [n for n, c in folded.items() if c > 1]


# --- The menus have to survive the same names --------------------------------

def test_two_presets_differing_only_in_case_both_reach_the_nemo_menu(
        tmp_path, monkeypatch):
    """The action filename is lowercased, so both wanted the same file: the
    second overwrote the first and one preset vanished from the menu while the
    reported count still claimed both."""
    from pathlib import Path

    from fileconverter import config
    from fileconverter.integration import install

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "_find_self", lambda: "/usr/bin/fileconverter")
    monkeypatch.setattr(install, "LOCAL_BIN", tmp_path / ".local/bin")
    monkeypatch.setattr(config, "load_settings", lambda: config.Settings(
        presets=[_p("My Preset"), _p("MY PRESET", "mp3")]))

    assert install._install_nemo_actions()

    written = list((tmp_path / ".local/share/nemo/actions").glob("*.nemo_action"))
    names = [line[5:] for f in written for line in f.read_text().splitlines()
             if line.startswith("Name=")]
    assert "File Converter: My Preset" in names
    assert "File Converter: MY PRESET" in names
