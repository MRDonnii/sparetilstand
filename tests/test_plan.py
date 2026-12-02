"""The plan rule (same as the YAML version)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.sparetilstand import plan as P

TZ = ZoneInfo("Europe/Copenhagen")
DAY = datetime(2026, 12, 3, tzinfo=TZ)


def quarters(prices_by_hour: dict[float, float], base=DAY, default=2.0, hours=24):
    """Quarter slots; prices_by_hour maps an hour (float, e.g. 7.25) to a price for that quarter onwards
    until the next key."""
    out = []
    keys = sorted(prices_by_hour)
    for q in range(hours * 4):
        h = q / 4
        p = default
        for k in keys:
            if h >= k:
                p = prices_by_hour[k]
        s = base + timedelta(minutes=15 * q)
        out.append({"start": s, "end": s + timedelta(minutes=15), "price": p})
    return out


def test_parse_stromligning_eds_nordpool():
    s = P.parse_price_list([{"start": DAY, "end": DAY + timedelta(minutes=15), "price": 1.5}])
    assert s[0].e - s[0].s == 900 and s[0].p == 1.5
    eds = P.parse_price_list([{"hour": DAY.isoformat(), "price": 1.0}, {"hour": (DAY + timedelta(hours=1)).isoformat(), "price": 2.0}])
    assert [x.e - x.s for x in eds] == [3600, 3600]
    np = P.parse_price_list([{"start": DAY.isoformat(), "end": (DAY + timedelta(minutes=15)).isoformat(), "value": 3.0}])
    assert np[0].p == 3.0
    assert P.parse_price_list("bad") == []
    assert P.parse_price_list([{"start": None, "price": 1}, {"start": DAY, "price": "x"}]) == []


def test_merge_first_wins_and_sorted():
    a = P.parse_price_list([{"start": DAY, "end": DAY + timedelta(hours=1), "price": 1}])
    b = P.parse_price_list([{"start": DAY, "end": DAY + timedelta(hours=1), "price": 9},
                            {"start": DAY - timedelta(hours=1), "end": DAY, "price": 2}])
    m = P.merge_slots(a, b)
    assert [x.p for x in m] == [2, 1]


def test_hour_resolution_averages_quarters():
    slots = P.parse_price_list(quarters({0: 1.0, 0.5: 3.0}, hours=1))
    h = P.to_hours(slots)
    assert len(h) == 1 and h[0].p == 2.0 and h[0].e - h[0].s == 3600


def test_period_07_15_to_21_15_with_gap_merged():
    # Over 5 kr from 07.15 to 21.15 with a 45 min dip at 12.00 (merged, gap <= 60 min).
    slots = P.parse_price_list(quarters({7.25: 6.0, 12: 4.0, 12.75: 10.26, 13: 7.0, 21.25: 2.0}))
    cfg = P.PlanSettings(limit=5, min_hours=4, always=8, gap_min=60, level="Mellem")
    plan = P.build_plan(slots, cfg, TZ)
    assert len(plan["perioder"]) == 1
    p = plan["perioder"][0]
    assert p["start"] == "2026-12-03T07:15:00+01:00" and p["slut"] == "2026-12-03T21:15:00+01:00"
    assert p["kor"] is True and p["maks"] == 10.26 and p["over_min"] == 14 * 60 - 45
    assert p["niveauer"] == [{"start": p["start"], "slut": p["slut"], "niveau": "Mellem"}]
    # Without merging the dip splits the period.
    cfg.gap_min = 0
    assert len(P.build_plan(slots, cfg, TZ)["perioder"]) == 2


def test_min_duration_and_always_price():
    slots = P.parse_price_list(quarters({17: 6.0, 18: 2.0}))  # one hour over 5 kr
    cfg = P.PlanSettings(limit=5, min_hours=4, always=8)
    assert P.build_plan(slots, cfg, TZ)["perioder"][0]["kor"] is False
    slots = P.parse_price_list(quarters({17: 9.0, 18: 2.0}))  # short but over "always"
    assert P.build_plan(slots, cfg, TZ)["perioder"][0]["kor"] is True


def test_when_top_and_whole_day():
    slots = P.parse_price_list(quarters({7: 6.0, 17: 9.0, 19: 6.0, 21: 2.0}))
    cfg = P.PlanSettings(limit=5, min_hours=4, always=8, when=P.WHEN_TOP)
    pp = P.build_plan(slots, cfg, TZ)["perioder"]
    assert [(P.hhmm(p["start"]), P.hhmm(p["slut"]), p["kor"]) for p in pp] == [("17.00", "19.00", True)]
    cfg.when = P.WHEN_DAY
    pp = P.build_plan(slots, cfg, TZ)["perioder"]
    assert pp[0]["start"] == "2026-12-03T00:00:00+01:00" and pp[0]["slut"] == "2026-12-04T00:00:00+01:00"
    assert P.time_span(pp[0]["start"], pp[0]["slut"]) == "hele dagen"


def test_when_top_keeps_other_days_for_the_message():
    slots = P.parse_price_list(quarters({7: 6.0, 13: 2.0}))  # over 5 for 6 h but never over 8
    cfg = P.PlanSettings(limit=5, min_hours=4, always=8, when=P.WHEN_TOP)
    pp = P.build_plan(slots, cfg, TZ)["perioder"]
    assert len(pp) == 1 and pp[0]["kor"] is False


def test_level_by_price_with_hold_and_jump_to_fuld():
    # 07-08 6 kr (Let), 08-08.15 8 kr (Mellem), 08.15-09 6 kr, 09-10 11 kr (Fuld), 10-12 6 kr
    slots = P.parse_price_list(quarters({7: 6.0, 8: 8.0, 8.25: 6.0, 9: 11.0, 10: 6.0, 12: 2.0}))
    cfg = P.PlanSettings(limit=5, min_hours=1, always=20, level=P.LEVEL_AUTO, auto_mellem=7.5, auto_fuld=10, hold_min=30)
    lv = P.build_plan(slots, cfg, TZ)["perioder"][0]["niveauer"]
    got = [(P.hhmm(x["start"]), P.hhmm(x["slut"]), x["niveau"]) for x in lv]
    # Mellem at 08.00 is held 30 min (to 08.30), Fuld at 09.00 at once, Let back at 10.30 after the hold.
    assert got == [("07.00", "08.00", "Let"), ("08.00", "08.30", "Mellem"), ("08.30", "09.00", "Let"),
                   ("09.00", "10.00", "Fuld"), ("10.00", "12.00", "Let")]
    # A fixed level is one part for the whole period.
    cfg.level = "Let"
    assert [x["niveau"] for x in P.build_plan(slots, cfg, TZ)["perioder"][0]["niveauer"]] == ["Let"]


def test_level_for_price():
    assert P.level_for_price(5.1, 7.5, 10) == "Let"
    assert P.level_for_price(7.5, 7.5, 10) == "Mellem"
    assert P.level_for_price(10.0, 7.5, 10) == "Fuld"


def test_runs_skip_force():
    p = {"dag": "2026-12-03", "kor": True}
    assert P.runs(p, True, None, None)
    assert not P.runs(p, False, None, None)
    assert not P.runs(p, True, "2026-12-03", None)
    assert P.runs(dict(p, kor=False), False, None, "2026-12-03")
