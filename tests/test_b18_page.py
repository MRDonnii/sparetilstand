"""0.1.0b18: the page's price chart takes the front page chart's settings (same look and functions)."""

from __future__ import annotations

from custom_components.sparetilstand import page as PG

FRONT = {"type": "custom:th-electricity-price-card", "switch_entity": "input_boolean.new_price_card", "fill_height": True,
         "charge": {"plan": "sensor.car_next_charge", "name": "Bilen"}, "days": False, "charge_panel": False,
         "levels": {"cheap": 1.0, "dear": 3.0, "very_dear": 4.0, "extreme": 5.0}, "planned": True, "next_cheap": True}


def test_find_front_price_prefers_the_one_with_the_car():
    cfgs = [{"views": [{"cards": [{"type": "custom:th-electricity-price-card"}]}]},
            {"views": [{"cards": [{"type": "vertical-stack", "cards": [FRONT]}]}]},
            {"views": [{"cards": [{"type": "custom:sparetilstand-card", "price_card": {
                "type": "custom:th-electricity-price-card", "x": 1, "y": 2, "z": 3}}]}]}]
    assert PG.find_front_price(cfgs) is FRONT
    assert PG.find_front_price([{"views": []}]) is None


def test_merge_keeps_user_keys_and_switches_to_planned_true():
    old = {"type": "custom:sparetilstand-card", "price_card": {"type": "custom:sparetilstand-price-card",
           "planned": [{"entity": "sensor.sparetilstand_plan"}], "own": 1, "levels": {"extreme": "number.limit"}}}
    gen = {"type": "custom:sparetilstand-card", "price_card": {"type": "custom:sparetilstand-price-card",
           "planned": True, "levels": dict(FRONT["levels"])}}
    new = PG.merge_card(old, gen)
    assert new["price_card"]["planned"] is True and new["price_card"]["own"] == 1
    assert new["price_card"]["levels"]["extreme"] == 5.0
