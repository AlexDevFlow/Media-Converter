"""Exporting and importing presets — the "send me your settings" feature.

An imported file is someone else's, which means it is untrusted input: the
tests below care as much about a truncated or hand-mangled file leaving the
user's settings intact as they do about the happy path.
"""

from __future__ import annotations

import pytest
import yaml

from fileconverter import config
from fileconverter.cli import _summarise_names
from fileconverter.config import (
    PRESET_FILE_KEY,
    export_presets,
    import_presets,
    read_preset_file,
)
from fileconverter.presets import ConversionPreset


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Point the config at a throwaway dir — these tests write settings."""
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr(config, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", cfg_dir / "settings.yaml")
    return cfg_dir


def _p(name, **settings):
    return ConversionPreset(name=name, output_type="mp4", input_types=["mkv"],
                            settings=settings or {"video_quality": 30})


# --- Export ----------------------------------------------------------------

def test_export_writes_every_preset(tmp_path):
    out = tmp_path / "share.yaml"
    assert export_presets(out, [_p("A"), _p("B")]) == 2
    data = yaml.safe_load(out.read_text())
    assert data[PRESET_FILE_KEY] == 1
    assert [p["name"] for p in data["presets"]] == ["A", "B"]


def test_export_creates_missing_directories(tmp_path):
    out = tmp_path / "deep" / "deeper" / "share.yaml"
    export_presets(out, [_p("A")])
    assert out.exists()


def test_export_refuses_an_empty_set(tmp_path):
    with pytest.raises(ValueError):
        export_presets(tmp_path / "empty.yaml", [])


def test_export_carries_nothing_personal(tmp_path):
    """The file is meant to be shared: it must not smuggle out the language,
    the worker count, or anything else machine-specific."""
    out = tmp_path / "share.yaml"
    export_presets(out, [_p("A")])
    data = yaml.safe_load(out.read_text())
    assert set(data) == {PRESET_FILE_KEY, "presets"}


def test_exported_settings_survive_the_round_trip(tmp_path):
    out = tmp_path / "share.yaml"
    export_presets(out, [_p("A", video_quality=17, video_scale=0.25)])
    back = read_preset_file(out)[0]
    assert back.get_setting_int("video_quality") == 17
    assert back.get_setting_float("video_scale") == 0.25


def test_unicode_names_survive(tmp_path):
    out = tmp_path / "share.yaml"
    export_presets(out, [_p("Per il caffè ☕ 日本語")])
    assert read_preset_file(out)[0].name == "Per il caffè ☕ 日本語"


# --- Reading someone else's file --------------------------------------------

def test_a_plain_settings_file_is_accepted(tmp_path):
    """People will share their settings.yaml rather than run --export-presets."""
    f = tmp_path / "settings.yaml"
    f.write_text(yaml.dump({
        "version": 2, "language": "it_IT",
        "presets": [{"name": "Mine", "output_type": "mp4", "input_types": ["mkv"]}],
    }))
    assert [p.name for p in read_preset_file(f)] == ["Mine"]


def test_malformed_entries_are_skipped_not_fatal(tmp_path):
    """One bad preset in a shared file must not cost the user the good ones."""
    f = tmp_path / "mixed.yaml"
    f.write_text(yaml.dump({"presets": [
        {"name": "Good", "output_type": "mp4"},
        {"name": "NoOutputType"},
        {"output_type": "mp4"},
        "not even a mapping",
        None,
        {"name": "AlsoGood", "output_type": "png"},
    ]}))
    assert [p.name for p in read_preset_file(f)] == ["Good", "AlsoGood"]


@pytest.mark.parametrize("content,reason", [
    ("", "empty file"),
    ("just a string", "not a mapping"),
    ("- a\n- b\n", "a list"),
    ("presets: null\n", "no presets"),
    ("presets: []\n", "empty presets"),
    ("presets:\n  - name: X\n", "no usable presets"),
    ("presets: [{, bad yaml\n", "broken yaml"),
])
def test_unusable_files_raise_a_readable_error(tmp_path, content, reason):
    f = tmp_path / "bad.yaml"
    f.write_text(content)
    with pytest.raises(ValueError) as e:
        read_preset_file(f)
    assert str(e.value), f"no message for {reason}"


def test_missing_file_raises_rather_than_tracebacks(tmp_path):
    with pytest.raises(ValueError):
        read_preset_file(tmp_path / "nope.yaml")


# --- Import ----------------------------------------------------------------

def test_import_adds_new_presets(tmp_path):
    f = tmp_path / "in.yaml"
    export_presets(f, [_p("Brand New")])
    added, updated, unchanged = import_presets(f)
    assert "Brand New" in added
    assert updated == []
    assert unchanged == []
    assert "Brand New" in {p.name for p in config.load_settings().presets}


def test_import_replaces_a_preset_of_the_same_name(tmp_path):
    """The reason to import someone's "To Mp4" is to get *their* "To Mp4"."""
    f = tmp_path / "in.yaml"
    export_presets(f, [_p("To Mp4", video_quality=99)])
    added, updated, unchanged = import_presets(f)
    assert added == []
    assert "To Mp4" in updated
    got = next(p for p in config.load_settings().presets if p.name == "To Mp4")
    assert got.get_setting_int("video_quality") == 99


def test_import_does_not_duplicate_on_a_second_run(tmp_path):
    f = tmp_path / "in.yaml"
    export_presets(f, [_p("Twice")])
    import_presets(f)
    import_presets(f)
    names = [p.name for p in config.load_settings().presets]
    assert names.count("Twice") == 1


def test_import_leaves_untouched_presets_alone(tmp_path):
    before = {p.name for p in config.load_settings().presets}
    f = tmp_path / "in.yaml"
    export_presets(f, [_p("Extra")])
    import_presets(f)
    after = {p.name for p in config.load_settings().presets}
    assert before - after == set(), "importing removed presets it never mentioned"


def test_a_bad_file_leaves_the_settings_untouched(tmp_path):
    before = [p.name for p in config.load_settings().presets]
    f = tmp_path / "junk.yaml"
    f.write_text("total nonsense, not a mapping")
    with pytest.raises(ValueError):
        import_presets(f)
    assert [p.name for p in config.load_settings().presets] == before


def test_importing_brings_back_a_deleted_bundled_preset(tmp_path):
    """Deleting a bundled preset records it so the additive merge won't
    resurrect it. Importing it by name is an explicit ask and must win."""
    settings = config.load_settings()
    settings.presets = [p for p in settings.presets if p.name != "To Mp4"]
    config.save_settings(settings)
    assert "To Mp4" in config.load_settings().removed_presets

    f = tmp_path / "in.yaml"
    export_presets(f, [_p("To Mp4", video_quality=42)])
    import_presets(f)

    reloaded = config.load_settings()
    assert "To Mp4" in {p.name for p in reloaded.presets}
    assert "To Mp4" not in reloaded.removed_presets


def test_export_then_import_is_a_no_op(tmp_path):
    """The full round trip on real settings must change nothing but say so."""
    settings = config.load_settings()
    f = tmp_path / "all.yaml"
    export_presets(f, settings.presets)
    added, updated, unchanged = import_presets(f)
    assert added == []
    assert updated == [], "identical presets must not be reported as replaced"
    assert len(unchanged) == len(settings.presets)
    assert [p.name for p in config.load_settings().presets] == \
           [p.name for p in settings.presets]


def test_a_shared_file_reports_only_what_actually_differs(tmp_path):
    """The realistic case: someone sends their whole exported set, of which two
    presets differ from yours. Those two are the whole point of the message."""
    settings = config.load_settings()
    theirs = list(settings.presets)
    i = next(n for n, p in enumerate(theirs) if p.name == "To Mp4")
    theirs[i] = _p("To Mp4", video_quality=99)
    theirs.append(_p("Their Own Thing"))

    f = tmp_path / "theirs.yaml"
    export_presets(f, theirs)
    added, updated, unchanged = import_presets(f)

    assert added == ["Their Own Thing"]
    assert updated == ["To Mp4"]
    assert len(unchanged) == len(settings.presets) - 1


def test_round_trip_preserves_the_shipped_families(tmp_path):
    """The foldered presets are the ones a serialisation slip would mangle."""
    settings = config.load_settings()
    f = tmp_path / "all.yaml"
    export_presets(f, settings.presets)
    names = {p.name for p in read_preset_file(f)}
    for n in ("Rotate left/To Png", "Scale 720p/To Mp4",
              "Tempo - Pitch/To Mp3 (pitched +1st)"):
        assert n in names


# --- Settings keys the editor doesn't know about ----------------------------

def test_saving_settings_keeps_keys_the_editor_has_no_widget_for():
    """The settings window offers a fixed list of knobs, but writes into the
    preset's existing dict. If it ever rebuilt that dict from its own list
    instead, opening the window once would silently strip audio_tempo,
    audio_pitch_semitones and video_scale_to_height from the shipped presets —
    which would show up as presets that quietly stopped doing anything."""
    settings = config.load_settings()
    config.save_settings(settings)
    reloaded = {p.name: p for p in config.load_settings().presets}

    checks = [
        ("Tempo - Pitch/To Mp3 (25% slower)", "audio_tempo", 0.75),
        ("Tempo - Pitch/To Mp3 (pitched +1st)", "audio_pitch_semitones", 1),
        ("Scale 720p/To Mp4", "video_scale_to_height", 720),
        ("Rotate left/To Png", "image_rotation", 270),
    ]
    for name, key, expected in checks:
        assert name in reloaded, f"{name} lost on save/load"
        assert reloaded[name].get_setting(key) == expected, \
            f"{name} lost its {key} on save/load"


def test_an_edited_preset_keeps_its_other_settings():
    """Mimics what the editor does — one key changed in place."""
    settings = config.load_settings()
    target = next(p for p in settings.presets
                  if p.name == "Tempo - Pitch/To Mp3 (25% faster)")
    target.settings["audio_bitrate"] = 256
    config.save_settings(settings)

    back = next(p for p in config.load_settings().presets
                if p.name == "Tempo - Pitch/To Mp3 (25% faster)")
    assert back.get_setting_int("audio_bitrate") == 256
    assert back.get_setting_float("audio_tempo") == 1.25


# --- CLI output ------------------------------------------------------------

def test_short_name_lists_are_printed_in_full():
    assert _summarise_names(["a", "b"]) == "a, b"


def test_long_name_lists_are_summarised():
    out = _summarise_names([str(i) for i in range(30)])
    assert "and 22 more" in out
    assert len(out) < 120
