"""Settings the UI has no widget for must survive a save from the UI.

The macOS panel builds its payload from the widgets it has, so any field it
does not render is simply missing from what it sends back — and a plain
Settings.from_dict() then hands back that field's default. The symptom is a
setting the user put in the YAML by hand quietly reverting the next time they
open the settings window and press Save, which is about as hard to report as a
bug gets.
"""

from __future__ import annotations

import pytest

from fileconverter.config import Settings
from fileconverter.presets import ConversionPreset


def _panel_payload(settings: Settings) -> dict:
    """What the Swift panel actually sends: the widget-backed keys only."""
    return {
        "max_simultaneous_conversions": settings.max_simultaneous_conversions,
        "exit_when_done": settings.exit_when_done,
        "hardware_acceleration": settings.hardware_acceleration,
        "language": settings.language,
        "presets": [p.to_dict() for p in settings.presets],
    }


@pytest.fixture
def merge():
    from fileconverter.ui.native_ui import _merge_panel_settings
    return _merge_panel_settings


def test_a_hand_edited_niceness_survives_a_save(merge):
    current = Settings(conversion_niceness=7)
    assert merge(_panel_payload(current), current).conversion_niceness == 7


def test_every_field_the_panel_omits_is_carried_over(merge):
    """Guards the list itself: a new Settings field that the panel has no
    widget for has to be added to _PANEL_OMITS or it will reset on save."""
    from fileconverter.ui.native_ui import _PANEL_OMITS

    current = Settings(
        version=3, exit_delay_seconds=42, conversion_niceness=7,
        max_simultaneous_conversions=5, exit_when_done=False,
        hardware_acceleration="vaapi", language="it_IT",
        presets=[ConversionPreset(name="X", output_type="mp4")],
    )
    merged = merge(_panel_payload(current), current)
    for key in _PANEL_OMITS:
        assert getattr(merged, key) == getattr(current, key), key


def test_what_the_panel_does_send_still_wins(merge):
    """The carry-over must not override an actual edit."""
    current = Settings(max_simultaneous_conversions=2, conversion_niceness=7)
    data = _panel_payload(current)
    data["max_simultaneous_conversions"] = 9
    merged = merge(data, current)
    assert merged.max_simultaneous_conversions == 9
    assert merged.conversion_niceness == 7


def test_turning_the_checkbox_off_is_not_mistaken_for_an_omission(merge):
    """0 is a value the panel sends deliberately, not a missing key."""
    current = Settings(conversion_niceness=10)
    data = _panel_payload(current)
    data["conversion_niceness"] = 0
    assert merge(data, current).conversion_niceness == 0
