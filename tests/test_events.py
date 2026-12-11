"""The ``plenitude_new_data`` event: newer data announced once, not the first import, not again after a restart."""

from __future__ import annotations

from datetime import date, datetime
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.plenitude.api import ROME
from custom_components.plenitude.bands import PRICE_MODE
from custom_components.plenitude.const import (
    COMMODITY_GAS,
    COMMODITY_POWER,
    EVENT_NEW_DATA,
    GAS_PCS,
    GAS_UNIT,
    GAS_UNIT_KWH,
)

from .conftest import KWH_PER_HOUR, FakePortal
from .test_gas import GasPortal, gas_portal, setup_gas  # noqa: F401 (fixture)
from .test_sync import ProvisionalDays, days, setup


async def test_electricity_new_day(recorder_mock, hass: HomeAssistant, freezer, fake_client: FakePortal) -> None:
    events = async_capture_events(hass, EVENT_NEW_DATA)
    freezer.move_to(datetime(2026, 11, 22, 12, tzinfo=ROME))
    fake_client.days = days(date(2026, 11, 1), date(2026, 11, 20))
    entry = await setup(hass, {PRICE_MODE: "single", "price": 0.2})
    assert events == []  # the first import is not news

    fake_client.days.add(date(2026, 11, 21))
    freezer.move_to(datetime(2026, 11, 23, 12, tzinfo=ROME))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    data = events[0].data
    assert data["entry_id"] == entry.entry_id and data["commodity"] == COMMODITY_POWER
    assert data["last_day"] == "2026-11-21" and data["unit"] == "kWh"
    assert data["consumption"] == pytest.approx(24 * KWH_PER_HOUR)
    assert data["cost"] == pytest.approx(24 * KWH_PER_HOUR * 0.2, abs=0.01)

    # Nothing new, and a restart: no event again.
    await entry.runtime_data.async_refresh()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(events) == 1


async def test_gas_new_month(
    recorder_mock,
    hass: HomeAssistant,
    freezer,
    gas_portal: GasPortal,  # noqa: F811 (the fixture of test_gas)
) -> None:
    events = async_capture_events(hass, EVENT_NEW_DATA)
    freezer.move_to(datetime(2026, 11, 26, 12, tzinfo=ROME))
    gas_portal.months = {(2026, 10): 31.0}
    entry = await setup_gas(hass, {PRICE_MODE: "single", "price": 1.2})
    assert events == []

    gas_portal.months[(2026, 11)] = 30.0
    freezer.move_to(datetime(2026, 12, 3, 12, tzinfo=ROME))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    data = events[0].data
    assert data["commodity"] == COMMODITY_GAS and data["last_month"] == "2026-11"
    assert data["consumption"] == pytest.approx(30.0) and data["unit"] == "m³"
    assert data["cost"] == pytest.approx(36.0)


async def test_gas_in_kwh(
    recorder_mock,
    hass: HomeAssistant,
    freezer,
    gas_portal: GasPortal,  # noqa: F811 (the fixture of test_gas)
) -> None:
    """With the gas in kWh the consumption is in kWh, and the unit says so."""
    events = async_capture_events(hass, EVENT_NEW_DATA)
    freezer.move_to(datetime(2026, 11, 26, 12, tzinfo=ROME))
    gas_portal.months = {(2026, 10): 31.0}
    entry = await setup_gas(hass, {PRICE_MODE: "single", "price": 1.2, GAS_UNIT: GAS_UNIT_KWH, GAS_PCS: 10.0})
    assert events == []

    gas_portal.months[(2026, 11)] = 30.0
    freezer.move_to(datetime(2026, 12, 3, 12, tzinfo=ROME))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    data = events[0].data
    assert data["last_month"] == "2026-11" and data["unit"] == "kWh"
    assert data["consumption"] == pytest.approx(300.0)
    assert data["cost"] == pytest.approx(36.0)  # the price stays per Smc


async def test_gas_current_month_is_not_news(
    recorder_mock,
    hass: HomeAssistant,
    freezer,
    gas_portal: GasPortal,  # noqa: F811 (the fixture of test_gas)
) -> None:
    """Real days of December before November is read: no event, and November is announced once it is read."""
    events = async_capture_events(hass, EVENT_NEW_DATA)
    freezer.move_to(datetime(2026, 11, 26, 12, tzinfo=ROME))
    gas_portal.months = {(2026, 10): 31.0}
    entry = await setup_gas(hass, {PRICE_MODE: "single", "price": 1.2, GAS_UNIT: GAS_UNIT_KWH, GAS_PCS: 10.0})
    assert events == []

    # 2 December: the meter sent the 1st, November is not read yet.
    gas_portal.gas_days = {date(2026, 12, 1): 2.0}
    gas_portal.months[(2026, 12)] = 2.0
    freezer.move_to(datetime(2026, 12, 2, 12, tzinfo=ROME))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert events == []

    # 5 December: November is read.
    gas_portal.months[(2026, 11)] = 30.0
    freezer.move_to(datetime(2026, 12, 5, 12, tzinfo=ROME))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(events) == 1
    data = events[0].data
    assert data["last_month"] == "2026-11" and data["unit"] == "kWh"
    assert data["consumption"] == pytest.approx(300.0)


async def test_electricity_day_given_in_part(recorder_mock, hass: HomeAssistant, freezer) -> None:
    """A day given in part is announced once complete, with its whole consumption, and only once."""
    portal = FakePortal(days=days(date(2026, 11, 1), date(2026, 11, 20)))
    partial: dict[date, int] = {}
    events = async_capture_events(hass, EVENT_NEW_DATA)
    with (
        patch("custom_components.plenitude.coordinator.PlenitudeClient", lambda s: ProvisionalDays(portal, partial)),
        patch("custom_components.plenitude.coordinator.REQUEST_PAUSE", 0),
    ):
        freezer.move_to(datetime(2026, 11, 22, 12, tzinfo=ROME))
        entry = await setup(hass, {PRICE_MODE: "single", "price": 0.2})

        # 23 November: the 21st arrives with 18 hours of 24, not announced yet.
        portal.days.add(date(2026, 11, 21))
        partial[date(2026, 11, 21)] = 18
        freezer.move_to(datetime(2026, 11, 23, 12, tzinfo=ROME))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert entry.runtime_data.data.last_day == date(2026, 11, 21)  # the sensors show it as it is
        assert events == []

        # 24 November: the 21st is complete.
        partial.clear()
        freezer.move_to(datetime(2026, 11, 24, 12, tzinfo=ROME))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert [event.data["last_day"] for event in events] == ["2026-11-21"]
        assert events[0].data["consumption"] == pytest.approx(24 * KWH_PER_HOUR)

        # 25 November: nothing new, then a restart: no event again.
        freezer.move_to(datetime(2026, 11, 25, 12, tzinfo=ROME))
        await entry.runtime_data.async_refresh()
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(events) == 1
