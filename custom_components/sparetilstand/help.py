"""0.1.0b15: plain-Danish explanations for the card – what each choice does for this kind of device, and the common
rules ("Sådan virker det"). Written from the real settings (limits, meters), so the text matches what happens."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .const import (
    ACT_BLOCK,
    ACT_CONFIRM,
    ACT_DIM,
    ACT_LEAVE,
    ACT_LOWEST,
    ACT_MOTION,
    ACT_NORMAL,
    ACT_OFF,
    ACT_ON,
    ACT_PRESET,
    ACT_STEP,
    ACT_VALUE,
    CONF_PRINTER_PLUGS,
)

if TYPE_CHECKING:
    from .engine import Engine


def _w(v: float | None) -> str:
    if v is None:
        return "?"
    return f"{v:g}".replace(".", ",")


def _min(s: float) -> str:
    m = round(s / 60)
    return "1 minut" if m == 1 else f"{m} minutter"


CONFIRM = ("Er den i gang, spørger telefonen (og kortet) først: «Sluk nu», «30 min mere» eller «Lad den køre». "
           "«Sluk nu» slukker med det samme, også selv om den er i gang. «30 min mere» spørger igen om en halv time. "
           "«Lad den køre» spørger ikke igen, før den har været slukket og tændt. Står den bare tændt, slukkes den med det samme.")
LEAVE = "Sparetilstand gør ingenting ved den på dette niveau."
BACK = "Den tændes igen, når perioden slutter."


def row_help(engine: Engine, row: dict[str, Any]) -> dict[str, Any]:
    """{"handlinger": {action: text}, "info": text about the device (meter, limits) or ""}."""
    g = row.get("gruppe")
    rid = str(row.get("id"))
    acts: dict[str, str] = {ACT_LEAVE: LEAVE}
    info = ""
    if g == "rum":
        pct = engine.number("svagt_procent")
        acts.update({
            ACT_NORMAL: "Lyset i rummet tænder og slukker, som det plejer.",
            ACT_DIM: f"Lys, der tænder af sig selv, tænder svagt (højst {_w(pct)} %).",
            ACT_PRESET: "Lys, der tænder af sig selv, tænder med rummets gemte spare-lys.",
            ACT_BLOCK: "Lyset tænder ikke af sig selv. Du kan stadig tænde det selv på kontakten eller i appen.",
        })
    elif g == "udelys":
        acts.update({
            ACT_NORMAL: "Udelyset kører, som det plejer.",
            ACT_MOTION: "Intet grundlys. Lyset tænder kun, når nogen kommer, og det er mørkt.",
            ACT_BLOCK: "Udelyset tænder ikke af sig selv.",
        })
    elif g == "ventilation":
        acts.update({
            ACT_STEP: "Ventilationen kører ét trin lavere. Er luften dårlig (meget CO2 eller fugt), går den selv op igen.",
            ACT_LOWEST: "Ventilationen kører på laveste trin. Er luften dårlig, går den selv op igen.",
        })
    elif g == "varme":
        off = "Varmepumpen slukkes og tændes igen bagefter, ét trin ad gangen, så den starter roligt."
        acts.update({ACT_OFF: off, ACT_CONFIRM: f"{off} {CONFIRM}"})
    elif g == "skaerm":
        off = "Skærmen slukkes, mens der spares. Rører man den, tænder den og slukker igen lidt efter."
        acts.update({ACT_OFF: off, ACT_CONFIRM: f"{off} {CONFIRM}"})
    elif g == "udsugning":
        off = ("Udsugningen holdes slukket. Den kører alligevel, når luften kræver det (CO2), eller når printeren "
               "printer.")
        acts.update({ACT_OFF: off, ACT_CONFIRM: f"{off} {CONFIRM}"})
    elif g == "pynt":
        acts.update({ACT_OFF: f"Slukkes, mens der spares. {BACK}", ACT_CONFIRM: f"Slukkes, mens der spares. {CONFIRM}"})
    elif g == "stik":
        e = rid.split(":", 1)[1] if ":" in rid else ""
        standby = engine.number("standby_watt")
        if e in (engine.options.get(CONF_PRINTER_PLUGS) or []):
            off = f"Slukkes kun, når printeren ikke printer. En printer, der printer, slukkes aldrig. {BACK}"
            info = "3D-printer: følger printerens status."
        else:
            meter = engine.power_entity(e)
            if meter:
                off = (f"Slukkes kun, når den ikke bruges (under {_w(standby)} W ved to målinger mindst et minut fra "
                       f"hinanden). Er den i gang, venter den og slukker, når den er færdig. {BACK}")
                info = f"Måler: {meter}. Grænse: {_w(standby)} W (Indstillinger → Stik slukkes under)."
            else:
                off = ("Stikket har ingen måler, så det kan ikke se, om noget er i gang. Det bliver stående, indtil "
                       "en måling viser hvile – brug «Sluk med bekræft», hvis det skal spørge.")
                info = "Ingen måler fundet på stikket."
        acts.update({ACT_OFF: off, ACT_CONFIRM: f"Som «Sluk», men {CONFIRM[0].lower()}{CONFIRM[1:]}"})
    elif rid.startswith("custom_"):
        cp = next((p for p in engine.custom_parts() if p.key == rid), None)
        val = row.get("vaerdi")
        shown = {"off": "slukket", "on": "tændt"}.get(str(val), f"«{val}»")
        if cp is not None and cp.cfg.get("busy_entity"):
            b = cp.cfg["busy_entity"]
            rule = (f"under {_w(cp.cfg.get('busy_above'))} W" if cp.cfg.get("busy_above") is not None
                    else "ikke i gang")
            off = (f"Slukkes kun, når den ikke bruges ({rule} i {_min(cp.rest_s())}). Er den i gang (fx midt i et "
                   f"program), venter den og slukker, når den er færdig. {BACK}")
            info = f"Måler: {b}, {rule}, stille i {_min(cp.rest_s())}."
        else:
            off = f"Slukkes, når perioden starter. {BACK}"
            info = "Ingen måler – den kan ikke se, om den er i gang."
        if cp is not None and cp.cfg.get("temp_entity") and cp.temp_guarded():
            lim = _w(cp.temp_limit())
            extra = (f" Bliver den varmere end {lim} °C (eller kan måleren ikke læses), tændes den med det samme og "
                     f"holdes tændt, til den er {_w(2.0)} grader koldere igen.")
            off += extra
            info += f" Temperatur: {cp.cfg['temp_entity']}, grænse {lim} °C."
        if cp is not None and cp.max_off_s():
            extra = (f" Den er højst slukket {_min(cp.max_off_s())} ad gangen; så tændes den i {_min(cp.on_s())} "
                     "og slukkes igen.")
            off += extra
            info += f" Højst slukket {_min(cp.max_off_s())}, tændt {_min(cp.on_s())} imellem."
        acts.update({
            ACT_OFF: off,
            ACT_CONFIRM: f"{off} {CONFIRM}",
            ACT_ON: "Tændes, mens der spares, og sættes tilbage, som den var, bagefter.",
            ACT_VALUE: (f"Sættes til {shown}, mens der spares, og tilbage til det, den var, bagefter." if val not in
                        (None, "") else "Sættes til sin spare-værdi, mens der spares, og tilbage bagefter."),
        })
    allowed = {a["id"] if isinstance(a, dict) else a for a in row.get("handlinger") or []}
    return {"handlinger": {k: v for k, v in acts.items() if k in allowed}, "info": info.strip()}


def general_help(engine: Engine) -> list[dict[str, str]]:
    standby = _w(engine.number("standby_watt"))
    return [
        {"titel": "Hvornår der spares",
         "tekst": "Sparetilstand slår til i de dyre perioder i planen (eller når du selv slår den til). Hvert niveau "
                  "har sine valg i tabellen; jo dyrere strøm, jo højere niveau, når det står på Automatisk."},
        {"titel": "Alt sættes tilbage",
         "tekst": "Når perioden slutter, sættes alt tilbage, som det var. Det, der allerede var slukket, da perioden "
                  "startede, bliver ikke tændt."},
        {"titel": "Tænder du selv noget, får det lov at køre",
         "tekst": "Tænder en person (eller noget andet end Sparetilstand) en enhed i perioden, slukkes den ikke igen, "
                  "før perioden er slut – heller ikke hvis niveauet skifter."},
        {"titel": "Noget, der er i gang, slukkes ikke midt i det",
         "tekst": f"Stik og enheder med måler slukkes først, når de hviler (under {standby} W). Vaskemaskiner, "
                  "opvaskemaskiner og tørretumblere skal være stille i et kvarter, fordi de holder pauser i programmet. En printer, "
                  "der printer, slukkes aldrig. Kan en måler ikke læses, regnes enheden som i gang."},
        {"titel": "Sluk med bekræft", "tekst": CONFIRM},
        {"titel": "Højst slukket",
         "tekst": "Et køleskab eller en fryser kan få en grænse for, hvor længe den må være slukket ad gangen. Så "
                  "tændes den et stykke tid og slukkes igen."},
        {"titel": "Genstart midt i en periode",
         "tekst": "Sparetilstand husker, hvad den har slukket, og fortsætter efter en genstart. Enheder med måler "
                  "venter lidt efter genstarten, før de regnes som færdige. Den skriver ned, hvordan alt var, før den "
                  "slukker noget, så intet bliver glemt ved et strømsvigt."},
        {"titel": "Efter et strømsvigt",
         "tekst": f"Var Home Assistant slukket i mere end {_w(engine.number('nedetid_timer'))} timer, eller sluttede "
                  "perioden imens, sættes alt tilbage med det samme, når den starter igen. Resten af perioden "
                  "springes over. Køleskabe med «Højst slukket» tændes straks, hvis de har været slukket for længe "
                  "(også tiden, hvor Home Assistant var slukket, tæller med). Grænsen står under Indstillinger."},
        {"titel": "Tjek efter hver handling",
         "tekst": "Når Sparetilstand slukker, tænder eller indstiller noget, ser den efter et par sekunder, om det "
                  "skete. Er det ikke sket, prøver den igen op til tre gange med længere pause hver gang. Virker det "
                  "stadig ikke, får I én samlet besked. Ændrer en person selv enheden imens, prøver den ikke igen."},
        {"titel": "Besked når perioden slutter",
         "tekst": "Når alt er sat tilbage efter en periode, tjekkes hver enhed. Er alt i orden, kommer der ingen "
                  "besked (det står i kortet). Er noget ikke kommet tilbage, kommer der en besked med listen og en "
                  "knap «Prøv igen». Slukker en automation noget igen lige efter, prøver Sparetilstand én gang "
                  "mere efter knap et minut; står det stadig forkert, er det en advarsel i beskeden."},
        {"titel": "Køleskab og fryser efter temperatur",
         "tekst": "Et køleskab eller en fryser kan få en temperaturmåler (tryk på (i) ud for den). Bliver den for "
                  "varm (standard 8 °C for køleskab og -15 °C for fryser), tændes den med det samme og holdes tændt, "
                  "til den er kølet ned igen. Kan måleren ikke læses, tændes den også."},
        {"titel": "Rør aldrig disse",
         "tekst": "Enheder under «Rør aldrig disse» (fx computere og servere) bliver aldrig slukket, uanset tabellen."},
        {"titel": "Kategorier",
         "tekst": "Kategorierne og rækkefølgen i tabellen er kun for overblikkets skyld. Valgene står på hver enhed."},
    ]
