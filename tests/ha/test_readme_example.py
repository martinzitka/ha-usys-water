"""The notification example in both README files must work as written."""
import re
from pathlib import Path

import pytest
import yaml
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_mock_service

ENTITY = "binary_sensor.water_meter_suspected_leak"


@pytest.mark.parametrize("name", ["README.md", "README.cs.md"])
async def test_notification(hass, name):
    text = (Path(__file__).parents[2] / name).read_text(encoding="utf-8")
    example = yaml.safe_load(re.search(r"```yaml\n(.*?)```", text, re.DOTALL)[1])
    calls = async_mock_service(hass, "notify", "mobile_app_my_phone")
    hass.states.async_set(ENTITY, "unavailable")
    assert await async_setup_component(hass, "automation", {"automation": example})
    await hass.async_block_till_done()
    # After "unavailable" it is a restart, not news.
    for state, count in (("on", 0), ("off", 0), ("on", 1), ("unknown", 1), ("on", 2)):
        hass.states.async_set(ENTITY, state)
        await hass.async_block_till_done()
        assert len(calls) == count
    assert calls[0].data["title"] and calls[0].data["message"]
