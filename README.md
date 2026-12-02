<p align="center"><img src="https://raw.githubusercontent.com/MRDonnii/sparetilstand/main/custom_components/sparetilstand/brand/icon.png" alt="Sparetilstand" width="128"></p>

# Sparetilstand

**Dansk** · [English below](#english)

Sparetilstand sparer strøm på dyre dage: den slukker pynt, standby-stik og skærme, holder pause i en udsugning,
slukker varmepumper (så en anden varmekilde tager over), sænker ventilationen et trin i de dyre timer og holder
lyset fra at tænde fuldt af sig selv. Alt den ændrer, gemmes først og sættes **præcist tilbage** bagefter – også
efter en genstart. Den kan køre efter en fast plan ud fra elpriserne. Ingen AI styrer noget; reglen er fast.

> Version 0.1.0b1 (beta). Integrationen starter i **Prøvekørsel**: den regner planen ud og skriver i loggen, hvad
> den *ville* gøre, uden at røre noget. Slå `switch.sparetilstand_provekorsel` fra, når du er tryg ved den.

## Det rører den aldrig
Låse, alarmer, kameraer, sirener, ventiler, robotplæneklippere/-støvsugere og vandvarmere kan ikke vælges og
afvises også, hvis de alligevel dukker op. Vælg heller ikke køleskab, fryser, netværk eller servere som
standby-stik – integrationen ved ikke, hvad der sidder i et stik.

## Niveauer
| | Let | Mellem | Fuld |
|---|---|---|---|
| Pynt og udendørslys | slukkes | slukkes | slukkes |
| Skærm | tænder ikke selv | tænder ikke selv | tænder ikke selv |
| Standby-stik (kun når de ikke er i brug) | slukkes | slukkes | slukkes |
| Udsugning (sikkerhed går forud) | pause | pause | pause |
| Varmepumper | – | slukkes | slukkes |
| Ventilation (kun i dyre perioder) | – | et trin ned | et trin ned |
| Lys (standard) | Normalt | Svagt | Slukket |

Tabellen kan ændres pr. niveau i `text.sparetilstand_niveau_dele` (samme JSON som YAML-udgaven, fx
`{"Let":{"l":"Normalt","p":1,"s":1,"k":1,"u":1,"v":0,"e":0}}`). **Automatisk efter pris** vælger Let/Mellem/Fuld
ud fra prisen (Mellem fra 7,50 kr, Fuld fra 10 kr, kan ændres); et niveau holdes mindst *hold*-minutterne, men et
spring op til Fuld sker med det samme. Når man vælger et niveau, sættes **Lys** til niveauets standard – det kan
ændres bagefter.

## Plan efter pris
- **Over prisgrænsen**: perioder hvor prisen er over grænsen (huller på højst *læg huller sammen* minutter tælles
  med). Dagen kører, hvis tiden over grænsen er mindst *mindste tid*, eller prisen et sted når *kør altid ved*.
- **Kun de dyreste timer**: kun perioder over *kør altid ved*-prisen.
- **Hele dagen**: hele døgnet på dage, der kører efter reglen ovenfor.
- Planen følges kun, når **Følg planen** er slået til, eller dagen er sat til "Kør alligevel".
- Slår man sparetilstanden fra midt i en periode, holder planen pause resten af perioden. Slår man den selv til,
  slukker planen den ikke.

Priser læses fra attributterne på **Strømligning** (`prices`), **Energi Data Service** (`raw_today`/`raw_tomorrow`)
og **Nord Pool** (`raw_today`/`raw_tomorrow`) – kvarter- eller timepriser (timepriser = gennemsnit af kvartererne).

## Besked dagen før
Når morgendagens priser er kommet (tidligst kl. 13), sendes én besked med tider og niveau, med knapperne
**Ja, følg planen** / **Nej tak** (eller **OK** / **Nej, ikke i morgen**, eller **Kør alligevel** / **OK**). Beskeden har
ikon (`mdi:leaf`) og farve og åbner det link, du vælger. Svaret kan også gives med tjenesten `sparetilstand.answer`.

## Entiteter
| Entitet | Hvad |
|---|---|
| `switch.sparetilstand` | Sparetilstand til/fra (manuelt) |
| `switch.sparetilstand_auto` | Følg planen |
| `switch.sparetilstand_varsel` | Besked dagen før |
| `switch.sparetilstand_provekorsel` | Prøvekørsel (rører intet, skriver kun i loggen – attribut `log`) |
| `select.sparetilstand_niveau` / `_lys_valg` / `_hvornaar` | Niveau, Lys, Hvornår |
| `number.sparetilstand_*` | prisgrænse, mindste tid, kør altid ved, Mellem/Fuld fra, hold, huller, standby-watt, pynt-watt, svagt % |
| `text.sparetilstand_niveau_dele` | Dele pr. niveau (JSON) |
| `sensor.sparetilstand_plan` | Antal kørende perioder; attributter `perioder`, `dyre`, `blocks` (til elpriskort) |
| `sensor.sparetilstand_dele` | Dele og deres status (attributter `dele`, `niveau_dele`, `aktivt_niveau`, `pris_nu`) – læses af ha-power-save-card |
| `sensor.sparetilstand_status` / `_tekst` / `_aktivt_niveau` | Til/Fra, kort tekst, niveau lige nu |
| `sensor.sparetilstand_sparet_effekt` / `_sparet_i_dag` / `_sparet_i_alt` | Besparelse |
| `binary_sensor.sparetilstand_dyr_periode_nu` / `_plan_aktiv_nu` | Dyr periode nu / planen kører nu |
| `binary_sensor.sparetilstand_lys_blokeret` | Til, når lyset ikke må tænde selv (lys Slukket) |
| `binary_sensor.sparetilstand_skaerm_blokeret` | Til, når skærmen ikke må tænde selv |

Tjenester: `sparetilstand.start` (valgfrit niveau), `sparetilstand.stop`, `sparetilstand.recompute_plan`,
`sparetilstand.answer`, `sparetilstand.send_notification`.

### Lys "Slukket" og skærm
Integrationen slukker ikke dine lys-automationer (de skal stadig kunne slukke, når et rum bliver tomt). Læg i stedet
en betingelse i de automationer, der **tænder** lys ved tilstedeværelse:

```yaml
conditions:
  - condition: template
    value_template: >-
      {{ trigger.id not in ['presence_on'] or is_state('binary_sensor.sparetilstand_lys_blokeret', 'off') }}
```

Det samme med `binary_sensor.sparetilstand_skaerm_blokeret` i automationen, der tænder skærmen. Lys "Svagt" skruer
lys ned, som en automation/scene har tændt eller skruet op i de valgte rum (aldrig lys, en person har betjent).

## Lysprofiler pr. rum (fra 0.1.0b3, slået fra som standard)
Pr. rum vælger du, hvilke lamper der må tænde i sparetilstand, hvor kraftigt (%), om kun når det er mørkt (solen
under horisonten eller en lysføler under en grænse), og på hvilke niveauer. Rum som bad/toilet kan få **"tænder altid
svagt"** – de tænder svagt selv på Fuld. Mellem: kun de valgte lamper, svagt. Fuld: kun "altid svagt"-rum. Let: normalt.
Profilerne gemmes i integrationen (ikke i en input_text) og rettes under Indstillinger → Lysprofiler eller i kortet.
Slå dem til med `switch.sparetilstand_lysprofiler`.

Rummets egen automation skal kalde `sparetilstand.taend_rum` i stedet for sin normale tænding, når rummet står i
`binary_sensor.sparetilstand_lysprofil`'s attribut `rum` (tom i prøvekørsel, så alt kører som normalt):

```yaml
actions:
  - if:
      - condition: template
        value_template: >-
          {{ trigger.id in ['presence_on'] and 'stue' in (state_attr('binary_sensor.sparetilstand_lysprofil', 'rum') or []) }}
    then:
      - action: sparetilstand.taend_rum
        data: {area_id: stue}
      - stop: Sparetilstand – lysprofil
```

Lamperne sættes på "manuel" i Adaptive Lighting, mens profilen bruges, og gives tilbage bagefter. `taend_rum` med
`test: true` fortæller kun, hvad der ville ske.

## Ventilation: ét trin ned eller laveste trin
Vælg "Ét trin ned" eller "Laveste trin" (fx trin 1). Normal-, maks- og (om nødvendigt) minimumstrin sættes i en sikker
rækkefølge og sættes præcis tilbage. Den går selv op igen (ét trin under det normale), mens CO2 eller fugt i de valgte
følere er over grænsen – med 100 ppm/5 % luft og 10 minutters ventetid, så den ikke hopper – og kører helt normalt,
mens anlæggets egen boost/køl kører. Den slukker aldrig.

## Besparelse – sådan regnes den (fra 0.1.0b3)
For hver del findes en måler på enheden (energi i kWh først, ellers effekt i W; kan vælges under Indstillinger →
Besparelse pr. del). Ud fra HA's timestatistik regnes, hvad delen **plejer** at bruge i de samme timer – midterværdien
af de sidste 14 dage, så en enkelt skæv dag ikke tæller, og uden de timer hvor Sparetilstand selv havde slukket.
- **Forventet:** det sædvanlige forbrug i den planlagte periode × prisen i hvert kvarter/hver time. Vises i planen og i
  beskeden dagen før ("forventet besparelse ca. X kr").
- **Sparet:** det sædvanlige forbrug i den tid, delen faktisk var slukket, minus det måleren faktisk målte (aldrig under
  0), × den rigtige pris pr. kvarter/time. Lægges sammen pr. dag og i alt pr. del og gemmes.
- Varmepumper: prisen for den varme, den anden kilde nu leverer, trækkes fra (`kWh × (elpris − COP × varmepris)`).
- Lys: ud fra en måler for alt lys (fx "Lys Total") – et skøn.
- `sensor.sparetilstand_sparet_i_dag`/`_i_alt` er nu summen af delene (før: effekt × pris). Pr. del findes
  `sensor.sparetilstand_sparet_<del>_kr`/`_kwh` til HA's statistik-grafer.

## Ekstra (alle slået fra som standard, undtagen dagsrapporten)
- **Dagsrapport:** når dagens sidste spare-periode slutter: "Sparetilstand sparede ca. 23 kr i dag – mest på
  varmepumperne (11 kr)".
- **Fuld når alle er væk:** `zone.home` = 0 (eller en valgt "alle er væk"-sensor) → Fuld i spare-perioder.
- **Starttids-forslag:** for opvasker/vaskemaskine/tørretumbler findes en typisk kørsel i historikken og den billigste
  starttid – kun et forslag i kortet og beskeden, ingen styring.
- **Forvarmning:** de valgte termostater hæves 0,5–2 °C i timerne før en spare-periode (aldrig over komfortgrænsen) og
  sættes tilbage, når perioden starter.

## Eksempel 1: Strømligning
1. Installer via HACS (brugerdefineret repo `MRDonnii/sparetilstand`, type Integration) og genstart.
2. Tilføj integrationen: Elpris `sensor.stromligning_current_price_vat`, morgendagens priser
   `binary_sensor.stromligning_tomorrow_available_vat`, opløsning Kvarter.
3. Konfigurer: Pynt (`input_boolean.julelys_automatik`, `light.julelys`), Standby-stik (mærket
   `sparetilstand_sluk`), Varmepumper (`climate.varmepumpe_stue` + `switch.varmepumpe_stue_strom`), Ventilation,
   Besked (`notify.mobile_app_min_telefon`, link `/energi/sparetilstand`).
4. Se loggen på `switch.sparetilstand_provekorsel`, og slå prøvekørsel fra.

## Eksempel 2: offentlige priser (Energi Data Service / Nord Pool)
Elpris `sensor.energi_data_service` (eller `sensor.nordpool_kwh_dk1_dkk_3_10_025`) – morgendagen læses fra
`raw_tomorrow` på samme sensor, så feltet "morgendagens priser" kan stå tomt. Opløsning: Time, hvis sensoren kun
har timepriser. Brug gerne en lavere prisgrænse, hvis sensoren er uden afgifter.

---

## English

Sparetilstand ("power save mode") saves electricity on expensive days. It switches off decoration and standby
plugs, pauses an exhaust fan (safety first), switches off heat pumps (another heat source takes over), lowers the
ventilation one step in expensive hours and keeps lights from switching on fully by themselves. Everything it changes
is saved first and **restored exactly** afterwards, also across restarts. It can follow a plan from the electricity
prices (Strømligning, Energi Data Service, Nord Pool; quarter or hour prices). It starts in **dry run**: it only logs
what it would do until you switch `switch.sparetilstand_provekorsel` off.

It can never touch locks, alarm panels, cameras, sirens, valves, mowers, vacuums or water heaters. Do not add
fridges, freezers, network gear or servers as standby plugs.

Levels Let/Mellem/Fuld (light/medium/full) and "Automatisk efter pris" (by price) work as in the Danish table above.
The plan rule, the notification the day before (with actionable buttons, icon and colour), all entities and services
are listed above; entity ids are the same in both languages. For lights "Slukket" add the condition
`binary_sensor.sparetilstand_lys_blokeret` is `off` to the automations that switch lights on by presence.

Savings are an estimate from measured power before switching off × the current price, minus the cost of the heat
the other source now delivers for heat pumps that were heating.

License: MIT.
