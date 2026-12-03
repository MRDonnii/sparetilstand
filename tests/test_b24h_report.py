"""0.1.0b24: month report catch-up."""
from .test_b23 import _local, _month_eng, _acc, calls, set_world, setup  # noqa: F401


async def test_report_never_sent_when_ha_was_down_on_the_first(hass, calls, monkeypatch):  # noqa: F811
    eng, rows = await _month_eng(hass, monkeypatch, calls)
    acc = eng.est()["acc"]
    acc[rows[0]] = _acc(0.0, 0.0)
    eng.month.tick(_local(2026, 12, 3))
    acc[rows[0]] = _acc(3.0, 7.25)
    # HA was down 31 Dec 23:00 -> 2 Jan 08:00: first tick is on the 2nd
    eng.month.tick(_local(2027, 1, 2, 8, 0))
    eng.month.tick(_local(2027, 1, 2, 9, 30))
    await hass.async_block_till_done()
    assert eng.data["maaned"]["hist"], "month closed"
    sent = [c for c in calls["notify.mobile_app_example"] if str(c.data.get("title", "")).startswith("Sparetilstand i ")]
    assert len(sent) == 1, "month report lost (only sent when now.day == 1)"
