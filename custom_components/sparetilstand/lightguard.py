"""Bounded per-lamp recovery of a requested power-save preset.

Read HA's loaded scene definition, so scene-editor changes apply immediately.
Never replay a whole room: retry only lamps that missed the requested state.

0.1.0b18 (review of the first version):
  * a retry always carries the lamp's own brightness from the scene (0.1.0b21: with the "Fade ved tænding" fade); a lamp whose scene entry has no
    brightness is not retried, so a retry can never light it at full first and dim it after;
  * a lamp that matched once and then changed by itself (a person, a Hue dimmer or the app) is left alone;
  * a lamp that is unavailable is not retried; a lamp that failed three times rests for an hour (FAILED_REST_S),
    and the notification is one per room, only written again when the list of lamps changes, and removed again
    once the room follows its scene.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import Context, Event, callback


def light_data(attrs: Any) -> dict[str, Any]:
    out = {k: attrs[k] for k in ("brightness", "effect") if attrs.get(k) is not None}
    mode = attrs.get("color_mode")
    colour_keys = {"color_temp": "color_temp_kelvin", "xy": "xy_color", "hs": "hs_color",
                   "rgb": "rgb_color", "rgbw": "rgbw_color", "rgbww": "rgbww_color"}
    key = colour_keys.get(mode)
    if key and key in attrs:
        out[key] = attrs[key]
    else:
        for key in colour_keys.values():
            if attrs.get(key) is not None:
                out[key] = attrs[key]
                break
    return out


def matches(state: Any, desired: dict[str, Any]) -> bool:
    if state is None or state.state != "on":
        return False
    for key, want in desired.items():
        got = state.attributes.get(key)
        if key == "brightness":
            if not isinstance(got, (int, float)) or abs(got - want) > 3:
                return False
        elif key == "color_temp_kelvin":
            if not isinstance(got, (int, float)) or abs(got - want) > 100:
                return False
        elif key in ("xy_color", "hs_color", "rgb_color", "rgbw_color", "rgbww_color"):
            tolerance = 0.03 if key == "xy_color" else 3
            if not isinstance(got, (list, tuple)) or len(got) != len(want):
                return False
            if any(abs(a - b) > tolerance for a, b in zip(got, want, strict=True)):
                return False
        elif got != want:
            return False
    return True


FAILED_REST_S = 3600.0
BAD_STATES = ("unavailable", "unknown")


@dataclass
class Request:
    area: str
    scene: str | None
    desired: dict[str, dict[str, Any]]
    context: Context
    ok: set[str] = field(default_factory=set)  # lamps seen matching their scene
    left: set[str] = field(default_factory=set)  # lamps a person changed afterwards: not touched again


class LightGuard:
    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.hass = engine.hass
        self.requests: dict[str, Request] = {}
        self.wait = asyncio.sleep
        self.failed: dict[str, float] = {}  # lamp -> when it failed three times (rests for FAILED_REST_S)
        self.notified: dict[str, tuple[str, ...]] = {}  # area -> lamps in its notification
        self._dismissed: set[str] = set()  # areas already dismissed since startup/reload

    def cancel_all(self) -> None:
        self.requests.clear()
        for area in list(self.notified):
            self.engine.task(self._clear(area), "sparetilstand_clear_notify")

    async def _clear(self, area: str) -> None:
        """The room follows its scene: forget its notification (and its lamps' rest)."""
        was_notified = self.notified.pop(area, None) is not None
        if was_notified or area not in self._dismissed:
            self._dismissed.add(area)
            await self.engine.call("persistent_notification", "dismiss",
                                   {"notification_id": f"sparetilstand_lys_{area}"}, check=False)

    def scene_targets(self, scene: str) -> dict[str, dict[str, Any]] | None:
        # Same loaded scene platform used by HA's entities_in_scene helper.
        from homeassistant.components.homeassistant.scene import DATA_PLATFORM

        platform = self.hass.data.get(DATA_PLATFORM)
        entity = platform.entities.get(scene) if platform is not None else None
        config = getattr(entity, "scene_config", None)
        if config is None:
            return None  # provider scenes have no reliable per-lamp targets
        states = config.states
        targets: dict[str, dict[str, Any]] = {}
        # Group defaults first, then explicit per-lamp overrides (including off).
        for leaf_pass in (False, True):
            for eid, desired in states.items():
                if not eid.startswith("light."):
                    continue
                st = self.hass.states.get(eid)
                group = bool(st and st.attributes.get("entity_id"))
                if group == leaf_pass:
                    continue
                members = self.engine._expand([eid])
                for member in members:
                    current = self.hass.states.get(member)
                    if not member.startswith("light.") or (current and current.attributes.get("entity_id")):
                        continue
                    if desired.state == "on":
                        targets[member] = light_data(desired.attributes)
                    else:
                        targets.pop(member, None)
        return {e: v for e, v in targets.items() if e not in self.engine.never_touch()}

    def scene_wants_light(self, scene: str) -> bool:
        """0.1.0b21: does the scene switch any light on? (True when its config cannot be read.)"""
        from homeassistant.components.homeassistant.scene import DATA_PLATFORM

        platform = self.hass.data.get(DATA_PLATFORM)
        entity = platform.entities.get(scene) if platform is not None else None
        config = getattr(entity, "scene_config", None)
        if config is None:
            return True
        return any(e.startswith("light.") and getattr(st, "state", None) == "on" for e, st in config.states.items())

    def active(self, request: Request) -> bool:
        eng = self.engine
        if eng._stopping or eng.simulating or self.requests.get(request.area) is not request:
            return False
        if request.area not in eng.profile_rooms():
            return False
        if request.scene and self.scene_targets(request.scene) != request.desired:
            return False  # edited/reloaded during a retry
        return not any(e in eng.never_touch() for e in request.desired)

    def start(self, area: str, scene: str | None, desired: dict[str, dict[str, Any]], context: Context) -> None:
        if not desired or self.engine.simulating or area not in self.engine.profile_rooms():
            return
        request = Request(area, scene, desired, context)
        self.requests[area] = request
        self.engine.task(self.verify(request), "sparetilstand_light_guard")

    @callback
    def on_state(self, event: Event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if old is None or new is None:
            return
        if old.state == "on" and new.state == "off":
            # A physical/Hue-app off may have no HA service event. It also wins.
            for area, request in list(self.requests.items()):
                if new.entity_id in request.desired:
                    self.requests.pop(area, None)
            return
        for request in self.requests.values():
            e = new.entity_id
            if e not in request.desired:
                continue
            if matches(new, request.desired[e]):
                request.ok.add(e)
            elif e in request.ok:
                request.left.add(e)  # it matched, then changed by itself (dimmer, app): the person wins

    def _retryable(self, request: Request, eid: str, now: float) -> bool:
        st = self.hass.states.get(eid)
        if eid in request.left or st is None or st.state in BAD_STATES:
            return False
        if now - self.failed.get(eid, 0.0) < FAILED_REST_S:
            return False
        return "brightness" in request.desired[eid]  # never a turn_on without its own level

    @callback
    def on_service(self, event: Event) -> None:
        domain, service = event.data.get("domain"), event.data.get("service")
        if domain not in ("light", "scene", "homeassistant"):
            return
        if domain == "scene" and service not in ("turn_on", "apply", "reload"):
            return
        if domain != "scene" and service not in ("turn_on", "turn_off", "toggle"):
            return
        data = event.data.get("service_data") or {}
        ids = data.get("entity_id") or []
        ids = [e.strip() for e in ids.split(",")] if isinstance(ids, str) else list(ids)
        touched = self.engine._expand(ids)
        if domain == "scene":
            for scene in ids:
                st = self.hass.states.get(scene)
                touched |= self.engine._expand(list(st.attributes.get("entity_id") or [])) if st else set()
            touched |= self.engine._expand(list((data.get("entities") or {}).keys()))
        ctx = event.context
        own = ctx.id in self.engine._own_ctx or ctx.parent_id in self.engine._own_ctx
        for area, request in list(self.requests.items()):
            related = ctx.id == request.context.id or ctx.parent_id == request.context.id
            broad_target = "all" in ids or any(data.get(k) for k in ("area_id", "device_id", "label_id"))
            scene_reload = domain == "scene" and service == "reload"
            if scene_reload or (not own and not related and (broad_target or touched & set(request.desired))):
                self.requests.pop(area, None)
        if domain != "scene" or service != "turn_on":
            return
        for area, profile in self.engine.profiles().items():
            scene = self.engine._room_scene(area, profile)
            if scene and scene in ids:
                self.start(area, scene, self.scene_targets(scene), ctx)

    async def verify(self, request: Request) -> None:
        try:
            # First command gets time to reach the bridge, then three retries.
            for _attempt in range(3):
                await self.wait(3)
                if not self.active(request):
                    return
                now = time.time()
                missing = {e: v for e, v in request.desired.items()
                           if e not in request.left and not matches(self.hass.states.get(e), v)}
                request.ok |= set(request.desired) - set(missing) - request.left
                if not missing:
                    await self._clear(request.area)
                    return
                missing = {e: v for e, v in missing.items() if self._retryable(request, e, now)}
                for eid, attrs in missing.items():
                    if not self.active(request):
                        return
                    fade = self.engine.fade_for([eid]) if hasattr(self.engine, "fade_for") else 0
                    await self.engine.call("light", "turn_on", {"entity_id": eid, **attrs, "transition": fade}, check=False)
            await self.wait(3)
            if not self.active(request):
                return
            remaining = sorted(e for e, v in request.desired.items()
                               if e not in request.left and not matches(self.hass.states.get(e), v))
            if not remaining:
                await self._clear(request.area)
                return
            now = time.time()
            for e in remaining:
                if now - self.failed.get(e, 0.0) >= FAILED_REST_S:
                    self.failed[e] = now
            if tuple(remaining) != self.notified.get(request.area):
                self.notified[request.area] = tuple(remaining)
                self.engine.log(f"Spare-preset i {request.area}: mangler stadig {', '.join(remaining)} efter tre forsøg")
                await self.engine.call("persistent_notification", "create", {
                    "notification_id": f"sparetilstand_lys_{request.area}",
                    "title": "Sparetilstand: lys følger ikke scenen",
                    "message": f"{request.area}: Disse lamper fulgte ikke spare-scenen (prøvet tre gange; næste "
                               f"forsøg om en time, eller når de svarer igen): " + ", ".join(remaining),
                }, check=False)
        finally:
            if self.requests.get(request.area) is request:
                self.requests.pop(request.area, None)
