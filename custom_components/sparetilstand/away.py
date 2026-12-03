"""0.1.0b22 (forslag 9): "Når ingen er hjemme" – an extra choice per row of the level table.

When nobody has been home for a while (the house's away entity, else zone.home = 0) and Sparetilstand is running,
a row with its own "Når ingen er hjemme" choice uses that instead of the level's choice (for example the screen off
or the ventilation at its lowest, which the level would leave alone). A short trip does not count: the house must
have been empty for `away_delay_min` minutes (default 30). When someone comes home, the rows go back to the level's
choice at the next run (within a minute).

Storage: data["away_cells"] = {row id: action}, data["away_delay_min"], data["away_since"] (when the house became
empty – kept so a restart does not start the waiting over). The level table itself (data["cells"]) is not touched.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    ACT_DEFAULT,
    ACT_LEAVE,
    ACT_LOWEST,
    CONF_AWAY_ENTITY,
    OFF_ACTS,
    PART_DECOR,
    PART_EXHAUST,
    PART_SCREEN,
    PART_VENT,
)

_LOGGER = logging.getLogger(__name__)

AWAY_DELAY_DEFAULT = 30
AWAY_DELAY_MAX = 24 * 60
SINGLE_ROWS = {"skaerm": PART_SCREEN, "udsugning": PART_EXHAUST, "pynt": PART_DECOR}  # on/off from the grouped table


class AwayMixin:
    """Mixed into Engine (uses data, options, hass, cell_rows(), is_away(), parts, save(), request_run())."""

    def away_cells(self) -> dict[str, str]:
        c = self.data.get("away_cells")
        return {k: v for k, v in c.items() if isinstance(v, str)} if isinstance(c, dict) else {}

    def away_delay_min(self) -> float:
        try:
            return float(self.data.get("away_delay_min", AWAY_DELAY_DEFAULT))
        except (TypeError, ValueError):
            return float(AWAY_DELAY_DEFAULT)

    def away_entity(self) -> str:
        return self.options.get(CONF_AWAY_ENTITY) or "zone.home"

    def away_tick(self) -> None:
        """Called at the start of every run: when did the house become empty (None while someone is home)."""
        d = self.data
        if self.is_away():
            if not d.get("away_since"):
                st = self.hass.states.get(self.away_entity())
                t = st.last_changed.timestamp() if st is not None else time.time()
                d["away_since"] = min(time.time(), t)
                self.save()
        elif d.get("away_since"):
            d["away_since"] = None
            self.save()

    def away_now(self) -> bool:
        """Nobody home for at least the delay."""
        since = self.data.get("away_since")
        if not since or not self.is_away():
            return False
        return time.time() - float(since) >= self.away_delay_min() * 60

    def away_rules_now(self) -> bool:
        """The "Når ingen er hjemme" choices are used now (running, house empty long enough, at least one choice)."""
        if getattr(self, "_assume_home", False):
            return False  # 0.1.0b26: "Prøv i morgen" works out a normal day (somebody at home)
        return bool(self.data.get("on")) and bool(self.away_cells()) and self.away_now()

    def away_cell(self, row_id: str, level: str | None) -> str | None:
        """The away choice of a row, when it is in force for `level` (the active level) now; else None."""
        if level != self.data.get("active_level") or not self.away_rules_now():
            return None
        return self.away_cells().get(row_id)

    def away_has(self, prefix: str) -> bool:
        return self.away_rules_now() and any(k.startswith(prefix) for k in self.away_cells())

    def away_rooms(self) -> dict[str, str]:
        """Rooms with an away choice, while it is in force: area -> action."""
        if not self.away_rules_now():
            return {}
        return {k[4:]: v for k, v in self.away_cells().items() if k.startswith("rum:")}

    def away_apply(self, level: str | None, on: bool, wanted: dict[str, bool]) -> None:
        """Rows kept in the grouped table (one screen, the exhaust, decoration helpers) and the ventilation mode –
        the rest follows from cell(), which already gives the away choice for the active level."""
        if not self.away_rules_now() or level != self.data.get("active_level"):
            return
        cells = self.away_cells()
        for row, part in SINGLE_ROWS.items():
            act = cells.get(row)
            if act is not None and part in wanted:
                wanted[part] = on and act in OFF_ACTS
        act = cells.get("ventilation")
        if act is not None and self.parts.get(PART_VENT) is not None:
            self.parts[PART_VENT].mode_override = act == ACT_LOWEST
            wanted[PART_VENT] = on and act != ACT_LEAVE and self.expensive_now()

    # ------------------------------------------------------------------ changing it (services, card)
    async def set_away_cell(self, row_id: str, action: str) -> None:
        rows = {r["id"]: r for r in self.cell_rows(hidden=True)}
        r = rows.get(row_id)
        if r is None:
            raise ValueError(f"Ukendt del: {row_id}")
        cells = dict(self.away_cells())
        if action in (ACT_DEFAULT, "", None):
            cells.pop(row_id, None)
            txt = "som niveauet"
        else:
            if action not in r["handlinger"]:
                raise ValueError(f"Det valg kan ikke bruges på {r['navn']}")
            cells[row_id] = action
            txt = action
        self.data["away_cells"] = cells
        self.log(f"Når ingen er hjemme: {r['navn']} → {txt}")
        self._level_now = True
        self.save()
        self.request_run("vaek")

    async def set_away_delay(self, minutes: float) -> None:
        m = float(minutes)
        if not 0 <= m <= AWAY_DELAY_MAX:
            raise ValueError("Ventetiden skal være mellem 0 og 1440 minutter")
        self.data["away_delay_min"] = m
        self.save()
        self.request_run("vaek")

    def b22_matrix(self, rows: list[dict[str, Any]]) -> None:
        """Per row of the card's table: its "Når ingen er hjemme" choice (None = som niveauet) and, for machines,
        the "Start når det er billigst" settings and the planned start."""
        cells = self.away_cells()
        try:
            mach = self.machines_card()
        except Exception:
            _LOGGER.debug("Sparetilstand: machine rows failed", exc_info=True)
            mach = {}
        for row in rows:
            row["vaek"] = cells.get(row["id"])
            if row["id"] in mach:
                row["billigst"] = mach[row["id"]]

    def b22_help(self) -> list[dict[str, str]]:
        """"Sådan virker det" for the two b22 functions (shown with the other help in the card)."""
        return [
            {"titel": "Når ingen er hjemme",
             "tekst": "Kolonnen «Væk» bruges i stedet for niveauets valg, når ingen har været hjemme et stykke tid "
                      f"(nu {round(self.away_delay_min())} min), og sparetilstand kører. Så kan fx skærmen slukkes eller "
                      "ventilationen skrues helt ned, kun mens huset er tomt. Kommer nogen hjem, gælder niveauet igen "
                      "inden for et minut. «Som niveauet» betyder, at rækken gør det samme som ellers."},
            {"titel": "Start når det er billigst",
             "tekst": "Gør opvaskemaskinen, vaskemaskinen eller tørretumbleren klar, og tryk start på den. Tryk så på "
                      "uret ved maskinen i tabellen. Stikket slukkes, og det tændes igen, når strømmen er billigst, så "
                      "maskinen er færdig før det tidspunkt, du vælger. Maskinen skal kunne gå i gang af sig selv, når "
                      "strømmen kommer. «Annullér» lader stikket være slukket, «Start nu» tænder det med det samme. "
                      "Tænder du selv stikket, droppes planen."},
        ]

    def away_view(self) -> dict[str, Any]:
        since = self.data.get("away_since")
        delay = self.away_delay_min()
        active = self.away_rules_now()
        empty = self.is_away()
        if active:
            text = "Ingen er hjemme – valgene for \"Når ingen er hjemme\" bruges nu"
        elif empty and since:
            left = max(0, round(delay - (time.time() - float(since)) / 60))
            text = f"Huset er tomt – valgene bruges om ca. {left} min, hvis ingen kommer hjem" if self.data.get("on") and left \
                else "Huset er tomt – valgene bruges, når Sparetilstand kører"
        else:
            text = "Nogen er hjemme"
        return {"aktiv": active, "tomt": empty, "siden": dt_util.as_local(dt_util.utc_from_timestamp(float(since))).isoformat()
                if since else None, "forsinkelse_min": delay, "entity_id": self.away_entity(), "valg": self.away_cells(),
                "tekst": text}
