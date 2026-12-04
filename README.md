<p align="center"><img src="https://raw.githubusercontent.com/MRDonnii/sparetilstand/main/custom_components/sparetilstand/brand/icon.png" alt="Sparetilstand" width="128"></p>

# Sparetilstand

**Dansk** · [English below](#english)

Sparetilstand sparer strøm, når strømmen er dyr. Den slukker pynt, standby-stik og skærme, holder pause i en
udsugning, slukker varmepumper (så en anden varmekilde, fx fjernvarme, varmer i stedet), sænker ventilationen i de
dyreste timer, holder lyset nede og kan sætte **enhver** kontakt, lampe, blæser, valgliste, talværdi eller termostat
til en spareværdi. Alt, den ændrer, gemmes først og sættes **præcis tilbage** bagefter – også efter en genstart.
Den kan køre helt af sig selv efter elpriserne. Ingen AI styrer noget; reglerne er faste og står nedenfor.

> Beta. Integrationen starter i **prøvekørsel**: den regner planen ud og skriver ned, hvad den *ville* gøre, uden at
> røre noget. Slå `switch.sparetilstand_provekorsel` fra, når du er tryg ved den.

## Det lover den (sikkerhed)
- **Alt sættes tilbage, som det var før perioden – præcis.** Første gang Sparetilstand skal røre en enhed i en
  periode, gemmes alt, hvad den skal tilbage til. Det gemte bliver ikke overskrevet, før perioden er slut – heller ikke
  når niveauet skifter, når en enhed slippes og tages igen, eller ved en genstart. Det, der var slukket før, er slukket
  bagefter. Se «Tilbage som før» nedenfor.
- **Varmepumper** tændes først på strømmen igen (kun hvis strømmen var tændt før); tilstand, temperatur, blæser,
  lameller, forvalg og flag sættes tilbage, når enheden svarer (og har haft 20 sekunder til at starte) – højst 10
  minutter efter.
- **Uden elpriser starter den ikke.** Forsvinder prissensoren midt i en periode, kører perioden færdig efter de
  priser, den allerede kendte (dagspriser ændrer sig ikke), og slutter til tiden. Efter 30 minutter uden priser
  kommer en besked under Indstillinger → Reparationer.
- **Sikkerhed går forud for besparelse:** udsugningen kører igen med det samme ved høj CO2, eller når 3D-printeren
  printer; ventilationen går op igen ved høj CO2/fugt og kører normalt, mens anlæggets egen boost/køl kører; et stik
  slukkes kun, når det, der sidder i det, ikke er i brug.
- **Det rører den aldrig:** låse, alarmer, kameraer, sirener, ventiler, robotplæneklippere/-støvsugere og vandvarmere
  kan ikke vælges og afvises, hvis de alligevel dukker op. Vælg heller ikke køleskab, fryser, netværk eller servere
  som standby-stik – integrationen ved ikke, hvad der sidder i et stik.
- **Personer bestemmer.** Lys, som en person tænder (kontakt, app), bliver aldrig dæmpet eller slukket.
- **Omdøber du en enhed** i HA, følger Sparetilstand selv med. **Slettes** en enhed, kommer en reparation, der kan
  fjerne den fra opsætningen med ét klik.
- **Fjerner du integrationen,** sætter den alt tilbage først.
- Én undtagelse: en skærm med en tilstedeværelses-sensor tændes ikke igen, hvis ingen er der, når perioden slutter –
  dens egen automation tænder den, når nogen kommer.

## Installation
1. HACS → ⋮ → **Brugerdefinerede repositories** → `https://github.com/MRDonnii/sparetilstand`, type **Integration**.
2. Find **Sparetilstand** i HACS, download den, og genstart Home Assistant.
3. Indstillinger → Enheder og tjenester → **Tilføj integration** → Sparetilstand.

## Opsætning trin for trin
1. **Elpris:** vælg prissensoren (Strømligning, Energi Data Service, Nord Pool eller en anden med en prisliste).
   Ligger morgendagens priser på en anden sensor, vælges den også. *Kvarter* følger prisen præcist, *time* er roligere.
2. **Konfigurer** integrationen. Menuen er delt op:
   - **Lys** – rum hvor automatisk lys dæmpes, og lys pr. rum (lysprofiler).
   - **Pynt, skærm, stik og udsugning** – det, der slukkes eller holder pause.
   - **Varmepumper og ventilation.**
   - **Egne dele** – alt andet (se nedenfor).
   - **Besked** – hvem der får beskeden dagen før.
   - **Besparelse og målere**, **Ekstra**.
   - **Se hvad hvert niveau gør** – en oversigt over, hvad Let, Mellem og Fuld gør med din opsætning.
   - **Gem og luk** gemmer det hele.
3. Tilføj betingelserne til dine lys- og skærm-automationer (se [Lys og skærm](#lys-og-skærm)).
4. Kig i loggen (attributten `log` på `switch.sparetilstand_provekorsel`) et par dage, og slå så prøvekørsel fra.
5. Slå **Følg planen** (`switch.sparetilstand_auto`) til – eller sig ja i beskeden dagen før.

## Niveauer
| | Let | Mellem | Fuld |
|---|---|---|---|
| Pynt og udendørslys | slukkes | slukkes | slukkes |
| Skærm | tænder ikke selv | tænder ikke selv | tænder ikke selv |
| Standby-stik (kun når de ikke er i brug) | slukkes | slukkes | slukkes |
| Udsugning (sikkerhed går forud) | pause | pause | pause |
| Varmepumper | – | slukkes | slukkes |
| Ventilation (kun i de dyreste timer) | – | ned | ned |
| Lys (standard) | Normalt | Svagt | Slukket |

Tabellen kan ændres pr. niveau i `text.sparetilstand_niveau_dele` (samme JSON som YAML-udgaven, fx
`{"Let":{"l":"Normalt","p":1,"s":1,"k":1,"u":1,"v":0,"e":0}}`). **Automatisk efter pris** vælger Let/Mellem/Fuld
ud fra prisen (Let fra prisgrænsen 5,00 kr, Mellem fra 6,50 kr, Høj fra 8,00 kr – standard for nye installationer, kan ændres); kun et skift **ned** venter
*hold*-minutterne; et skift op, nye grænser og valget af Automatisk virker med det samme (ens grænser: det højeste
niveau vinder; grænserne skal stige, ellers står der en advarsel på kortet). Når man selv vælger et niveau, sættes
**Lys** til niveauets standard – det kan ændres bagefter. I **Automatisk** er lyset det samme på alle tre niveauer
(Mellem-rækkens valg, normalt *Svagt* = spare-presets), så lyset ikke skifter, når prisen flytter niveauet; kun de
andre dele følger niveauet. Egne dele kan sættes til "på alle niveauer i Automatisk" (fx Adaptive Lighting).

Niveauerne vises som **Let / Mellem / Høj** (og "Automatisk let/mellem/høj"). Internt og i entiteternes tilstande
hedder Høj stadig `Fuld`, så automationer og kort virker uændret.

### 1 til 5 niveauer (0.1.0b10)
Under **Konfigurer → Niveauer** vælges **antal niveauer** (1–5, standard 3 = Let/Mellem/Høj som før), hvert niveaus
**navn** og den pris, det bruges **fra**. Det gælder med det samme (som lysprofilerne – ikke først ved "Gem").

- Et niveau bruges, når prisen er mindst dets grænse. Grænserne skal stige (ens grænser: det højeste niveau vinder).
  Siden giver en fejl, hvis de falder; sættes de skævt på talværdierne, står der en advarsel på kortet.
- Niveau 1's grænse er planens prisgrænse (`number.sparetilstand_pris_graense`): her starter en spareperiode, og
  inde i en periode er niveau 1 bunden. Niveau 2–5: `number.sparetilstand_auto_mellem`, `_auto_fuld`,
  `_auto_niveau4` (standard 10 kr), `_auto_niveau5` (standard 12 kr). Talværdierne for niveau 4/5 findes altid,
  men bruges kun, når der er så mange niveauer.
- Standardnavne: Let, Mellem, Høj, Meget høj, Maks. De interne id'er ændrer sig aldrig: **`Let`, `Mellem`, `Fuld`,
  `Niveau4`, `Niveau5`** – det er dem, der står i tilstande, gemte data, egne dele og lysprofiler. Navnene vises kun.
- Hvert niveau har sin egen række i niveautabellen (hvad der slukkes, og lysvalget). Niveau 4/5 starter som Høj.
- **Lys i Automatisk:** lysvalget og lysprofilernes rum er de samme på alle automatiske niveauer. Valget tages fra
  niveau 2's række (som før: Mellem), eller fra niveau 1's, hvis der kun er ét niveau.
- **Hold-tiden** forsinker kun et skift ned; et skift op (også flere trin), nye grænser og valget af Automatisk
  virker med det samme.
- Færre niveauer sletter intet. Er der valgt et niveau i hånden, som ikke længere findes, bruges det højeste
  niveau (med dets lysvalg). "Tomt hus = fuld sparing" bruger det højeste niveau.
- **Egne dele og lysprofiler** vælger mellem de niveauer, der er i brug. Dele/profiler gemt før 0.1.0b10 (med 3
  niveauer), som sparer på Høj, sparer også på niveau 4 og 5, indtil man vælger andet (generelt: niveauer over
  dem, der kunne vælges, følger det højeste, der kunne vælges).
- `text.sparetilstand_niveau_dele` viser og tager som før kun rækkerne `Let`/`Mellem`/`Fuld` (en tilstand må højst
  være 255 tegn); rækker der mangler for niveau 4/5 bevares. Niveau 4/5 sættes med tjenesten nedenfor.

Tjenesten **`sparetilstand.set_niveauer`** (alle felter valgfrie; afvises, hvis grænserne falder):

```yaml
service: sparetilstand.set_niveauer
data:
  antal: 5
  navne: ["Let", "Mellem", "Høj", "Spids", "Maks"]   # eller {"Niveau4": "Spids"}
  fra_kr: [5, 6.5, 8, 10, 12]                         # niveau 1 = planens prisgrænse; eller {"Niveau5": 12}
  dele: {"Niveau5": {"l": "Slukket", "k": 0}}          # flettes ind i rækken
```

#### Attributter til kortet
`sensor.sparetilstand_dele`:

| Attribut | Indhold |
|---|---|
| `niveau_antal` | N (1–5) |
| `niveauer` | id'er for de N niveauer i brug, laveste først, fx `["Let","Mellem","Fuld"]` |
| `niveau_liste` | én pr. niveau i brug: `{"id": "Let", "nummer": 1, "navn": "Let", "fra_kr": 5.0, "graense_entity": "number.sparetilstand_pris_graense", "dele": {"l": "Normalt", "p": 1, "s": 1, "k": 1, "u": 1, "v": 0, "e": 0}}` |
| `niveau_navne` | `{id: navn}` for niveauerne i brug + `"Automatisk efter pris": "Automatisk"` |
| `niveau_dele` | `{id: række}` for niveauerne i brug |
| `niveau_indhold` | `{id: [linjer]}` hvad hvert niveau gør |
| `niveau_valg` | valgene i `select.sparetilstand_niveau` (niveauerne i brug + "Automatisk efter pris") |
| `auto_lys_niveau` | id for den række, Automatisk tager lysvalget fra |
| `aktivt_niveau` / `valgt_niveau` / `niveau_visning` | som før (visning bruger navnene, fx "Automatisk maks") |

Egne dele i `dele` (`"del": "c"`) har `"med": {id: true/false}` for niveauerne i brug.
`niveau_liste`-punkterne har også `"nr"` (= `nummer`) og `"farve"`; `niveau_farver` er `{id: farve}`. Farverne
afhænger af antallet: 1 rød; 2 gul, rød; 3 grøn, gul, rød; 4 grøn, gul, orange, rød; 5 grøn, gul, orange, rød, lilla
(`#16a34a`, `#eab308`, `#f97316`, `#dc2626`, `#9333ea`). Beskeden dagen før får farven fra det højeste planlagte
niveau (det valgte niveau, når det er valgt i hånden).

### Niveautabel pr. del (0.1.0b10)
Tabellen er pr. **enhed** (ingen grupper): hver enkelt enhed har sit eget valg pr. niveau, og man kan selv tilføje
og fjerne enheder. **Rækker** (faste id'er):

| Række-id | Del | Handlinger |
|---|---|---|
| `lys` | lysvalget for niveauet (= nøglen `l`); vises ikke i `del_matrix`, er standarden bag rum-rækkerne | `normalt`, `svagt`, `slukket` |
| `rum:<område-id>` | lyset i ét rum (dæmpede rum + rum med lysprofil) | `normalt`, `svagt`, `preset` (kun med lysprofil), `slukket` |
| `pynt:<entity_id>` | én pynt/udendørslampe (`pynt`, hvis der kun er hjælpere) | `ror_ikke`, `sluk` |
| `skaerm`, `udsugning` | skærm (når der er én skærm-entitet), udsugning (= nøglerne `s`/`u`) | `ror_ikke`, `sluk` |
| `skaerm:<entity_id>` | én skærm, når der er flere | `ror_ikke`, `sluk` |
| `varme:<climate-id>` | én varmepumpe | `ror_ikke`, `sluk` |
| `ventilation` | ventilation | `ror_ikke`, `trin_ned`, `laveste` |
| `stik:<entity_id>` | ét standby-stik (listen, printeren og mærket) | `ror_ikke`, `sluk` |
| `custom_<id>` | én egen del | `ror_ikke`, `sluk`/`taend` (hvor enheden har det), `vaerdi` (delens egen værdi) |
| `udelys:indkorsel`, `udelys:terrasse` | udelys (kun når valgt under *Lys → Udelys-områder*) | `normalt`, `bevaegelse` (standard), `slukket` |

**Gemt:** kun de celler man selv sætter, i `cells` = `{række-id: {niveau-id: handling}}`. **Forrang:** en egen celle
vinder; ellers regnes cellen ud som før 0.1.0b10 – fra den samlede tabel, egne deles niveauer og "alle niveauer i
Automatisk", lysvalget og lysprofilerne. Uden egne celler opfører alt sig derfor præcis som før (ingen migrering af
gemte data). `lys`, `skaerm`, `udsugning` og ventilationens til/fra skrives direkte i den samlede tabel (så
`text.sparetilstand_niveau_dele` passer); ventilationens trin og alle andre rækker gemmes som celler. Nye stik/dele/rum
får automatisk den udregnede standard; celler for dele, stik, rum eller niveauer der er væk, gemmes og bruges igen,
hvis de kommer tilbage.

Det gælder stadig: der ventes, mens noget er i brug (printer, watt, "i brug"-entitet), alt sættes præcist tilbage
ved skift af niveau og til sidst (også "billigste time" og "kun hvis uændret"), og i **Automatisk** bruger
rum-rækkerne én kolonne (niveau 2's, `auto_lys_niveau`) på alle niveauer, så lyset ikke skifter med prisen. En del
sat til `taend` tændes på det niveau og sættes tilbage bagefter. `preset` kræver, at lysprofiler er slået til. Rum
med `slukket` står i `lys_blokeret_rum` (rummets egen automation bør tjekke den; `binary_sensor.sparetilstand_lys_blokeret`
følger som før lysvalget). Pynt: hjælperne (pyntens automatik) holder pause, når mindst én pyntlampe slukkes.

**Udelys** (`udelys:indkorsel`/`udelys:terrasse`, gruppe `udelys`): Sparetilstand tænder og slukker ikke udelyset
selv – det gør dine egne automationer ud fra attributten `udelys_tilstand` = `{"indkorsel": tilstand, "terrasse":
tilstand}` (kun de valgte områder) på `sensor.sparetilstand_dele`. `normalt` = som hver dag (svagt grundlys om
aftenen + fuldt ved person), `bevaegelse` = intet grundlys, kun fuldt ved person når det er mørkt (standard på alle
niveauer = som før), `slukket` = slukket, tænder ikke ved person. Tilstanden er cellen for det aktive niveau, mens
sparetilstanden er til (ikke i prøvekørsel); ellers `normalt`. I Automatisk følger udelyset det aktive niveau
(modsat lyset i rummene, som er ens på alle automatiske niveauer).
Varmepumpernes ekstra hjælpere slukkes, når mindst én varmepumpe slukkes.

Attribut `del_matrix` på `sensor.sparetilstand_dele`:

```json
{"niveauer": [{"id": "Let", "navn": "Let", "farve": "#16a34a"}],
 "raekker": [{"id": "stik:switch.tv", "navn": "TV", "ikon": "mdi:power-plug-outline", "gruppe": "stik",
              "dele_id": "switch.tv", "handlinger": [{"id": "ror_ikke", "navn": "Rør ikke"}, {"id": "sluk", "navn": "Sluk"}],
              "celler": {"Let": "sluk"}, "egne": []}],
 "handling_navne": {"ror_ikke": "Rør ikke"}, "auto_lys_niveau": "Mellem"}
```

`gruppe` er `rum`, `udelys`, `pynt`, `skaerm`, `varme`, `ventilation`, `stik`, `udsugning` eller `egne`; `dele_id` er
rækkens id i `dele`; `egne` er de niveauer, hvor cellen er sat i hånden; `kan_fjernes` siger, om enheden kan fjernes
fra listen; egne dele har også `vaerdi` og `entity_id`. Øverst: `kan_tilfoejes` = `{"domains": [...], "forbudte":
[...]}` til kortets enhedsvælger. Lys pr. lampe inde i et rum findes ikke (rummet er den mindste enhed). Tjenesten
**`sparetilstand.set_del_niveau`** sætter én celle: `del` (række-id), `niveau` (niveau-id), `handling` (handlings-id,
eller `standard` for at fjerne cellens eget valg). Ukendt del/niveau/handling afvises.

**Tilføj/fjern enheder:** `sparetilstand.tilfoej_enhed` (`entity_id`, valgfrit `navn`, `vaerdi` og `handlinger`
`{niveau-id: handling}`) tilføjer entiteten som egen del og svarer med `{"del": "custom_<id>"}`. Standarder efter
typen: kontakt/lampe/blæser med en effektmåler venter, mens den er i brug (mindst *Stik slukkes under* watt);
hjælpere, automationer og Adaptive Lighting-kontakter bruger ingen strøm selv; uden `vaerdi` slukkes den (valglister
og talværdier skal have en værdi); den spares på alle niveauer, undtagen hvor `handlinger` siger andet. Låse, alarmer,
kameraer, sirener, ventiler m.m. afvises, ligesom enheder der allerede er med. `sparetilstand.fjern_enhed` (`del`)
fjerner en egen del, eller tager en pyntlampe/et stik/en skærm/en varmepumpe ud af sin liste – sparer den lige nu,
sættes den tilbage først. Begge gemmer først og genindlæser så integrationen; det gemte (hvad der skal sættes
tilbage) bevares over genindlæsningen.
`sensor.sparetilstand_status` har også `niveau_antal` og `niveau_navn`; `sensor.sparetilstand_aktivt_niveau` har
`visning` og `navn`.

### Sikkerhed (0.1.0b12)
- **3D-printer:** slukkes kun, når alle statusfølere står i hvile, effekten har været under grænsen i 5 minutter i træk,
  og der er gået 10 minutter efter "finish"/"failed" (dysen køler af). Mens printerstikket er tændt, tæller
  `unknown`/`unavailable`/`offline` som i gang; kan effekten ikke læses, regnes printeren for at være i gang.
  Gælder også udsugningens printer-vagt.
- **Varmepumper:** strømmen afbrydes først, når anlægget står på off og bruger lidt strøm (højst 2 minutters venten).
  Tilbage: indstillingerne huskes, til de faktisk er sat (kaldet lykkedes); der ventes op til 6 timer på et anlæg,
  der ikke svarer.
- **Ventilation:** de gemte værdier huskes, til styringen svarer og værdierne er sat (forsøg hvert minut, op til 6 timer).
- **Følere der ikke kan læses** tæller som den sikre side: "i brug"-følere = i brug, manglende CO2-/fugtføler =
  kun ét trin ned, manglende CO2 i garagen = udsugningen kører.
- **Rør aldrig disse** (*Konfigurer → Rør aldrig disse*, option `never_touch`): entiteter, som Sparetilstand aldrig
  slukker eller ændrer (computere, servere, netværk, køleskabe, udelys-relæer). De kan stadig tændes igen, så noget
  der allerede var slukket, kommer tilbage. De kan ikke tilføjes som enheder og tælles ikke med som stik.
- Tjenestekald til enheder afbrydes efter 30 sekunder (tæller som fejlet).

### Sikkerhed 2 (0.1.0b20)
- **Tjek efter hver handling** (`switch.sparetilstand_tjek`, til): når Sparetilstand slukker, tænder eller sætter en
  værdi (stik, egne enheder, varmepumper, ventilation, skærm, udsugning, pynt), læses enheden tilbage efter 5
  sekunder. Afviger den, sendes samme kald igen op til 3 gange (pause 10, 30 og 60 sekunder), derefter én samlet
  besked (telefon + en note i HA). Ændrer en person (eller en automation) enheden imens, stopper forsøgene. En enhed,
  der ikke svarer, prøves ikke igen; et "sluk" på en enhed, der bliver utilgængelig (fx en varmepumpe uden strøm),
  tæller som gjort. En enhed, der fejlede, hviler en time (ingen nye forsøg eller beskeder). Lys har deres egen vagt
  (`lightguard.py`).
- **Rapport ved periodens slut** (`switch.sparetilstand_slutrapport`, til): når alt er sat tilbage (højst 30 minutter
  efter), tjekkes hver enhed mod det, den skulle være. Alt i orden: kun log og kort. Fejl: én besked med listen og
  knappen «Prøv igen» (tjenesten `sparetilstand.proev_igen` gør det samme). Kortet viser det under attributten `tjek`
  på `sensor.sparetilstand_dele`.
- **Nødbremse efter nedetid** (`number.sparetilstand_nedetid_timer`, 2 t, 0 = kun ved periodens slut): ved start
  efter genstart/nedbrud sættes alt tilbage med det samme (uden at vente på billigste time), hvis perioden sluttede
  imens, eller HA var nede længere end grænsen; resten af en kørende periode springes så over. Ellers tændes egne
  enheder med «Højst slukket» straks, hvis de har været slukket for længe (nedetiden tæller med). Alle dele gemmer
  det, der skal sættes tilbage, på disken, før de ændrer noget.
- **Køleskab/fryser efter temperatur** (egne enheder; kortets (i) eller `sparetilstand.ret_enhed` med `temp_maaler`
  og `temp_graense`): over grænsen (standard 8 °C, fryser -15 °C ud fra navnet) tændes den straks og holdes tændt,
  til den er 2 grader under grænsen. Kan måleren ikke læses, tændes den. Er den for varm ved periodens start,
  slukkes den ikke.

### Printer med slukket stik (0.1.0b14)
- Er printerstikket slukket (fx af Sparetilstand selv), regnes printeren ikke som i gang, selv om dens integration
  er utilgængelig – kun en effektmåling over grænsen siger andet. Så holder udsugningen sig ikke kørende hele perioden.

### Rettelser fra kodegennemgangen (0.1.0b13)
- **Prisudfald midt i en periode:** priserne huskes fra midnat i går, og en periode, planen kører, beholder sin start
  og slut, mens prissensoren er væk. Den slukkes altså ikke og tændes igen. Gætte-priser (`forecast`) bruges kun
  efter de rigtige priser, tæller ikke som "priser for i morgen" og starter aldrig en periode.
- **Varmepumpe tændt i hånden** under en periode: den får lov at køre resten af perioden (strømmen afbrydes ikke igen,
  og den "sættes ikke tilbage" bagefter).
- **Egen del skifter enhed** midt i en periode: den gamle enhed sættes tilbage, den nye behandles som ny.
- **Fjern enhed, der ikke svarer:** det gemte huskes, og enheden sættes tilbage (tændes igen), når den svarer.
- **Nye niveauer 4/5** starter som en kopi af niveauet under (ikke "sluk alt"); lyset bliver aldrig "Slukket" ved
  kopien (Svagt/rummets preset). Ved nye installationer er lyset på niveau 4/5 Svagt. Niveauer, du har sat op før,
  kopieres ikke igen.
- **Rediger egen del** efter færre niveauer: ingen niveauer er valgt på forhånd, og der vises en advarsel.
- **Beskeder** (dagen før og dagsrapporten) tæller kun som sendt, når de faktisk blev sendt – ikke i prøvekørsel og
  ikke ved fejl (så prøves igen).
- **Svar fra telefonen** tjekkes (kun egne knapper med rigtig dato/række). "Sluk nu"/"Sluk når den er færdig" gælder
  kun den periode, beskeden kom i.
- **Hele dagen** fortsætter efter midnat, hvis en dyr periode den dag gør.
- **Forvarmning** sættes tilbage, når termostaten svarer igen (op til 6 timer).
- **Adaptive Lighting-dele** sættes som standard kun tilbage, hvis ingen har ændret dem imens.
- **Pynt/udelys** tændes ikke igen ved periodens slut i dagslys (deres automation-hjælpere kommer tilbage).
- **Stemningslys (ambient) pr. rum:** option *Rum hvor stemningslys-hjælpere må slukkes* (`light_ambient_rooms`).
  Tom = rummene der dæmpes + rum med lysprofil (fællesrummene); hjælpere i soveværelse/børneværelser bliver tændt.
  Hjælpere uden rum (en global kontakt) slukkes som før.
- Sparet i alt-sensorerne bruger `state_class: total` (et fald læses ikke som en nulstilling). Ingen rum blokeres i
  prøvekørsel. Ved genindlæsning stoppes alt arbejde, og der skrives ikke gamle data bagefter.

### Sluk med bekræft (0.1.0b11)
Rækker med én enhed (stik, pynt, skærm, varmepumpe, udsugning og egne kontakter/lamper/blæsere/klimaanlæg) har ud over
**Sluk** handlingen **Sluk med bekræft** (`sluk_bekraeft`). Ting der er i gang, slukkes så aldrig af sig selv:

- Slukket i forvejen → intet. Tændt men i hvile (under *Stik slukkes under* watt; en printer: printeren er fri) →
  slukkes som ved Sluk.
- I brug → én besked på telefonen: "… er i gang. Skal den slukkes?" med **Sluk nu** / **30 min mere** /
  **Lad den køre** (0.1.0b21; samme knapper i kortet, så en kiosk/vægskærm kan svare), og – uden for stille tid
  (21–7) – en venlig besked i rækkens højttaler. Den får lov at køre og slukkes, når den går i hvile, med det samme ved
  "Sluk nu". "30 min mere" spørger igen efter 30 minutter. "Lad den køre" spørger ikke igen, før den har været slukket
  og tændt (højst til næste morgen). Et svar fjerner spørgsmålet fra alle telefoner. Tjenesten
  `sparetilstand.svar_spoergsmaal` (`del`, `svar`: SLUKNU/UDSAET/LADKOER) svarer på samme måde.
- Tændt i hånden, efter at vi slukkede den → slukkes ikke igen i hvile; bruges den igen, spørges der igen.
- En 3D-printer slukkes aldrig, mens den printer – heller ikke ved "Sluk"/"Sluk nu". Kan printerens effekt ikke læses,
  regnes den for at være i gang.
- Uden effektmåler regnes en tændt enhed for at være i brug. Tilstanden gemmes og overlever en genstart.

Tale: teksten laves én gang til en lydfil (Home Assistant Cloud-TTS, ellers den første TTS-entitet) i
`/config/www/tale/sparetilstand_*.mp3`, så højttaleren virker uden internet. Music Assistant-afspillere får
`music_assistant.play_announcement` (musikken fortsætter bagefter), andre `media_player.play_media` som meddelelse;
uden fil `tts.speak`; svarer højttaleren ikke, bruges reservehøjttaleren.

Tjenester: **`sparetilstand.set_advarsel`** (`del`, `hoejttaler`, `reserve`, `tekst`, `lydstyrke`, `notify`;
`stille_fra`/`stille_til` for alle; tom værdi fjerner) og **`sparetilstand.proev_advarsel`** (`del`, `kun_vis`) –
sender beskeden som prøve (telefon uden svarknapper + højttaler), eller svarer kun med det, der ville blive sendt.
I `del_matrix` har rækker med Sluk med bekræft `advarsel` = `{hoejttaler, reserve, tekst, lydstyrke, notify, status}`
(status: `spurgt`, `slukket`, `slukkes_nu`, `koerer_i_dag`, `taendt_i_haanden` eller `null`), og øverst
`advarsel_stille` = `{fra, til}`. Svarknapperne sender `SPAREADV_<SLUKNU|FAERDIG|IKKEIDAG>:<række-id>`.

### Siden og kortene følger med (0.1.0b15)
Kortene følger med integrationen (`custom:sparetilstand-card` og prisgrafen `custom:sparetilstand-price-card`) og
indlæses af sig selv – der skal ikke installeres en kortpakke. De har deres egne navne, så de aldrig støder sammen med
de samme kort fra Smart Home Cards.

Integrationen laver selv sin side og holder den opdateret ved hver start. Under *Konfigurer → Side (placering)* (og når
integrationen sættes op) vælges, hvor den skal ligge:
- **Egen side i sidemenuen** (standard): dashboardet `/sparetilstand`.
- **Som fane på en eksisterende side**: en fane med stien `sparetilstand` på det dashboard, du vælger.
- **Opret ikke side**.

Integrationen ændrer kun sit eget kort i sin egen fane; dine andre faner og andre kort i fanen røres aldrig, og nøgler
du selv har sat på kortet (fx `view_layout`) bliver. Ligger der allerede en fane eller et dashboard, som integrationen
ikke har lavet, laves intet – sæt flueben ved **Overtag**, så skiftes kun sparekortet i den ud (navigation og andre kort
bliver), og den gamle opsætning gemmes. Flyttes siden, fjernes det, integrationen selv har lavet det gamle sted (aldrig
en overtaget fane). Tjenesten `sparetilstand.opret_side` (`genskab: true` = overtag) gør det samme med det samme.
En opgradering, hvor kortet allerede står på en side, laver ingen ny side.

### Kategorier i enhedstabellen (0.1.0b15)
Enhedstabellen vises under kategorier (Lys, Udelys og pynt, Varme og klima, Ventilation, Hvidevarer, Underholdning,
PC og IT, Garage og værksted, Andet). Hver enhed får et forslag ud fra sin slags, navn, id og område (en opvaskemaskine
under Hvidevarer, en PlayStation under Underholdning …). Under **Ordne og kategorier** på kortet kan enheder flyttes op
og ned og lægges i en anden kategori, og kategorier kan oprettes, omdøbes, flyttes og slettes. En kategori kan foldes
sammen. Det er kun visning – valgene på niveauerne står stadig på hver enhed. Tjenester: `opret_kategori`,
`omdoeb_kategori`, `slet_kategori`, `flyt_kategori`, `set_kategori`, `flyt_enhed`; det hele står i
`sensor.sparetilstand_dele` (attribut `del_matrix`: `kategorier` og `kategori` pr. række).

### Genstart midt i en periode (0.1.0b16)
- En egen enhed med måler, som Sparetilstand har slukket, tændes kun igen ("brugt mens der spares"), når måleren
  rigtigt viser forbrug over grænsen – ikke i stille-tiden lige efter en genstart, og ikke når måleren ikke kan læses.

### Tænder du selv, får den lov at køre (0.1.0b15)
- Tænder en person (eller noget andet end Sparetilstand) et stik eller en egen enhed i en periode, slukkes den ikke
  igen, før perioden er slut – heller ikke når niveauet skifter, og der spørges ikke. Sparetilstands egne kald har
  deres egen context, så de tæller aldrig som "i hånden". Listen står i Store (`overstyret`) og tømmes ved periodens
  slut. "Sluk nu" på et spørgsmål slukker stadig.
- Egne enheder med måler skal være stille (under grænsen) i 1 minut, før de regnes som færdige – vaskemaskiner,
  opvaskemaskiner og tørretumblere i 15 minutter (pauser i programmet). Efter en genstart regnes tiden fra starten.
- **Højst slukket** (`max_off_min`, `on_min`): fx køleskab/fryser – tændes igen efter så mange minutter, kører
  `on_min` (standard 30) og slukkes igen, når den ikke bruges.
- Måler, grænse, stille-tid og højst slukket kan sættes på kortet (ⓘ ved rækken) og når en enhed tilføjes
  (tjenesterne `ret_enhed` og `tilfoej_enhed`: `maaler`, `under_watt`, `hvile_min`, `max_slukket_min`, `taendt_min`).
- ⓘ ved hver række forklarer, hvad hvert valg gør for netop den enhed (attributten `forklaring`/`info` i
  `del_matrix`), og "Sådan virker det" (`hjaelp`) samler de fælles regler.

### Tilbage som før (0.1.0b21)
- **Hvad der gemmes** (første gang en enhed røres i perioden):
  - varmepumper og termostater: tilstand (varme/køl/slukket …), temperatur (eller laveste/højeste), blæser, lameller
    (op/ned og til siden), forvalg, strømmen (stikket) og flagene;
  - ventilation: trinene (normal/maks/min eller det faste trin);
  - egne enheder: tænd/sluk (kontakter, hjælpere, automationer), valgt mulighed (select), tal (number), blæsere
    (tændt, hastighed eller forvalg, svingning, retning), lys (tændt, lysstyrke, farvetemperatur/farve) og termostater
    som ovenfor;
  - stik, skærme, pynt, udsugning og lysets hjælpere/automationer: tændt eller slukket.
- **Gemmes kun én gang pr. periode.** Skifter niveauet (Let → Høj → Mellem), slippes en enhed og tages igen, kommer en
  ny enhed med på et højere niveau, eller genstarter HA, bruges stadig det, der blev gemt før Sparetilstand rørte
  enheden. En enhed, der først kommer med midt i perioden, gemmes, som den er der – den er jo ikke rørt endnu.
- **Slukket før = slukket bagefter.** En varmepumpe, hvis strøm var slukket før perioden, får ikke strøm bagefter.
- **Rækkefølge for varmepumper:** strømmen først, så ventes der på, at enheden svarer (højst 10 minutter), så
  tilstanden, så forvalg, blæser og lameller, og temperaturen til sidst. Hvert kald tjekkes bagefter (se «Tjek efter
  hver handling»).
- **En person bestemmer.** Ændrer en person en enhed i perioden (tænder den i hånden, eller ændrer den, efter den er sat
  tilbage), bliver den, som personen satte den – den sættes ikke "tilbage" bagefter, og det tæller ikke som en fejl.
- **Slutrapporten** sammenligner hver enhed felt for felt med tilstanden fra før (tilstand, temperatur, blæser,
  lameller, forvalg, strøm, valg, tal, lysstyrke …) og skriver på almindeligt dansk, hvad der ikke passer, fx
  «Stue varmepumpe: blæser skulle være «auto», men er «low»». «Prøv igen» sender alle felterne igen. Rapporten kommer
  også, når sparetilstand slås fra i hånden.
- Undtagelser (som før, og ikke fejl i rapporten): pynt-lys tændes ikke i dagslys (deres hjælpere gør det ved
  mørkets frembrud), en skærm tændes ikke, hvis ingen er der, og en udsugning, der kører af sikkerhedsgrunde, lades
  køre, når dens egen automation tager over.

### Hærdning (0.1.0b24)
Gennemgang med fokus på, at alt kommer tilbage hver gang og uden frem og tilbage:
- **Køleskab/fryser der venter på billigste time** sættes tilbage med det samme, hvis "Højst slukket" er nået, eller hvis den er for varm (eller måleren ikke kan læses).
- **"Før"-tilstanden** tages kun igen, hvis en *person* har ændret enheden (app, kontakt-automation markeret som manuel). En automation, der ændrer den bagefter, bliver aldrig den nye "før".
- **Et gammelt tjek** (læs-tilbage efter sluk) stopper, når delen er sat tilbage. **"Prøv igen"** fra en gammel besked tænder aldrig noget midt i en ny periode.
- **Adaptive Lighting**: kontakter findes via integrationen (også omdøbte), vagten efter perioden lader det være, som andre har tændt, og Sparetilstands egne YAML-automationer (`automation.sparetilstand_*`) regnes som "os selv". Lamper, der allerede var under manuel styring før perioden, forbliver det bagefter. AL-konfigurationer med lysgrupper genkendes. Mens rummets lysprofil bruges, holdes AL-kontakten slukket (højst ét forsøg hvert 5. min., hvis noget andet tænder den).
- **Egne dele med "alle auto-niveauer"** følger samme kolonne som rummene i Automatisk.
- **Nedtoning** bruger scenens egen lysstyrke pr. lampe, og lamper som en ambient-automation (id med "ambient") har tændt, slukkes ikke.
- **Fade ved tænding** gælder kun Hue-lamper; andre pærer (fx Matter/Zigbee) får ingen fade som standard, fordi nogle starter i sidste lysstyrke under en fade. En lysprofil kan have sin egen `fade`.
- **Robusthed**: en fejl i prognose/plan/niveau stopper aldrig tilbagesætningen; pause sætter altid tilbage med det samme; priser for i morgen, der falder ud et øjeblik, klipper ikke en kørende periode ved midnat; tryk igen på "Start når det er billigst", mens programmet kører, gør intet; månedsrapporten sendes, når HA kommer op igen, hvis den var nede den 1.; uden historik slettes forslagslisten ikke.

### Spare-presets som scener (0.1.0b9)
En lysprofil kan pege på en almindelig Home Assistant-**scene** (fx "Sparetilstand – Stue"), som rettes i HA's
scene-editor. `sparetilstand.taend_rum` tænder scenen i ét kald uden overgang (kun hvis en af dens lamper er slukket),
og `sparetilstand.gem_rum_preset` ("Gem det lys der er tændt nu") skriver de tændte lamper ind i scenen i
`scenes.yaml` (opretter "Sparetilstand – <rum>", hvis den mangler). Uden scene bruges `scene.sparetilstand_<område>`,
hvis den findes, ellers lamperne og procenten i profilen.

**Kontakter i HA:** automationer under *Lys → Automationer der er en persons kontakt* regnes som manuel betjening:
det, de tænder, bliver aldrig dæmpet eller kappet.

## Plan efter pris
- **Over prisgrænsen**: perioder hvor prisen er over grænsen (huller på højst *læg huller sammen* minutter tælles
  med). Dagen kører, hvis tiden over grænsen er mindst *mindste tid*, eller prisen et sted når *kør altid ved*.
- **Kun de dyreste timer**: kun perioder over *kør altid ved*-prisen.
- **Hele dagen**: hele døgnet på dage, der kører efter reglen ovenfor.
- Planen følges kun, når **Følg planen** er slået til, eller dagen er sat til "Kør alligevel".
- Slår man sparetilstanden fra midt i en periode, holder planen pause resten af perioden. Slår man den til igen i
  samme periode, følger den planen igen og slutter selv, når perioden slutter. Slår man den til uden for en periode,
  kører den, til man selv slukker.

Priser læses fra attributterne på **Strømligning** (`prices`), **Energi Data Service** (`raw_today`/`raw_tomorrow`)
og **Nord Pool** (`raw_today`/`raw_tomorrow`) – kvarter- eller timepriser (timepriser = gennemsnit af kvartererne).

## Besked dagen før
Når morgendagens priser er kommet (tidligst kl. 13), sendes én besked med tider og niveau, med knapperne
**Ja, følg planen** / **Nej tak** (eller **OK** / **Nej, ikke i morgen**, eller **Kør alligevel** / **OK**). Beskeden har
ikon (`mdi:leaf`) og farve og åbner det link, du vælger. Svaret kan også gives med tjenesten `sparetilstand.answer`.


## Egne dele (alle slags enheder)
Under **Konfigurer → Egne dele** kan du gøre enhver af disse til en del: kontakt, hjælper (til/fra), automation,
lampe, blæser, valgliste, talværdi eller termostat. Du vælger:
- **Hvad den skal være, mens der spares:** slukket/tændt; en lampe dæmpet til en procent; en blæser på en procent; en
  mulighed fra valglisten; et tal; en termostat slukket eller sat til en temperatur.
- **På hvilke niveauer** (Let, Mellem, Fuld).
- **Valgfrit: "vent mens den er i brug"** – en entitet og de tilstande (fx `printing`, `playing`) eller den grænse
  (fx 20 W), der betyder "i brug". Delen venter, til den ikke er i brug, og bliver den brugt, mens der spares, sættes
  den tilbage, til den har været fri i 5 minutter.

Bagefter sættes den præcis tilbage (tilstand, lysstyrke, procent, valg, tal, temperatur og tilstand). Svarer enheden
ikke, når perioden slutter, sættes den tilbage, så snart den svarer igen. Sletter du en del, mens den sparer, sættes
den tilbage først.

**Valgfrit (0.1.0b9):**
- **"Sæt tilbage i den billigste time bagefter"** – i stedet for med det samme sættes delen tilbage i starten af den
  billigste hele time efter perioden, dog højst **"Vent højst"** timer efter (standard 6) og valgfrit **"Senest kl."**
  (fx 02:00). En tidligere time vælges, hvis den højst er **"Tag en tidligere time …"** dyrere (fx 0,10 kr). Uden
  priser sættes den tilbage med det samme. Tidspunktet huskes over en genstart, kortet viser "Sættes tilbage kl. …",
  og starter sparetilstanden igen imens, fortsætter den bare med at spare. Var den allerede tændt igen (i hånden),
  ventes der ikke. Eksempel: et køleskab i garagen, der skal køle op igen, når strømmen er billig.
- **"Sæt kun tilbage, hvis ingen har ændret den imens"** – til dele, der kun skal slukkes én gang ved start (fx en
  kompressor): tændes den igen i hånden, får den lov at være bagefter.

**Eksempel – en PC's strømprofil:** enhed `select.min_pc_power_profile`, mens der spares `Strømbesparelse`, alle
niveauer. Har du i dag en automation, der skifter profilen, når `switch.sparetilstand` tænder og slukker, kan den
slås fra, når den egne del er sat op og afprøvet i prøvekørsel – så sørger integrationen for at gemme den gamle profil
og sætte den tilbage.

## Lys og skærm
Integrationen slukker ikke dine lys-automationer (de skal stadig kunne slukke, når et rum bliver tomt). I stedet
fortæller `binary_sensor.sparetilstand_lys_blokeret` (tændt på niveauet *Fuld*, hvor lyset ikke tænder af sig selv),
om lyset må tænde. Læg betingelsen på den del af automationen, der **tænder**:

```yaml
# Automation med en trigger for "nogen kom" (id: presence_on) og én for "rummet er tomt" (id: presence_off)
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: presence_on
          - condition: state
            entity_id: binary_sensor.sparetilstand_lys_blokeret
            state: "off"
        sequence:
          - action: light.turn_on
            target: {area_id: kokken}
      - conditions:
          - condition: trigger
            id: presence_off
        sequence:
          - action: light.turn_off
            target: {area_id: kokken}
```

Har automationen kun én betingelses-blok, kan den skrives som én skabelon:

```yaml
conditions:
  - condition: template
    value_template: >-
      {{ trigger.id != 'presence_on' or is_state('binary_sensor.sparetilstand_lys_blokeret', 'off') }}
```

**Skærmen:** læg denne betingelse i den automation, der tænder skærmen:

```yaml
conditions:
  - condition: state
    entity_id: binary_sensor.sparetilstand_skaerm_blokeret
    state: "off"
```

På *Svagt* (Mellem) dæmpes lys, som en automation eller scene har tændt i de valgte rum, til svag-procenten – aldrig
lys, en person har tændt. Begge sensorer er slukket i prøvekørsel, så alt kører som normalt.

## Lysprofiler pr. rum (fra 0.1.0b3, slået fra som standard)
Pr. rum vælger du, hvilke lamper der må tænde i sparetilstand, hvor kraftigt (%), om kun når det er mørkt (solen
under horisonten eller en lysføler under en grænse), og på hvilke niveauer. Rum som bad/toilet kan få **"tænder altid
svagt"** – de tænder svagt selv på Fuld. Mellem: kun de valgte lamper, svagt. Fuld: kun "altid svagt"-rum. Let: normalt.
Profilerne gemmes i integrationen (ikke i en input_text) og rettes under Konfigurer → Lys → Lys pr. rum eller i kortet.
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
- **Fra udgivelse 0.1.0b26 – kun det, der reelt spares ved at slukke:**
  - Watt, kroner, kWh og listen pr. del regnes af **samme liste af rækker** (alle dele i indstillingerne + alt, der
    stadig har noget talt i dag). `sparet_effekt` er nu summen pr. række af "plejer nu − målt nu" (sidste time af den
    samme optælling som kronerne) og har rækkerne i attributten `raekker`.
  - En del, der **var slukket i forvejen** (fx en varmepumpe på "off"), tæller kun sit standby-forbrug.
  - **Maskiner, der bare venter** (opvask, vask, tørretumbler) bruges ikke i de dyre timer alligevel: deres standby i de
    timer tæller som sparet. Prisforskellen hører til "Start når billigst".
  - Ting, der kører af sig selv (køleskab, ventilation), bruger gennemsnittet af timen (midterværdien er næsten 0).
  - En ny måler bruger den historik, den har (én dag er nok). En egen del uden måler kan få et **watt-tal**; ellers står
    den som **"Mangler måler"**.
  - En del, der fjernes, mens den sparer, får sin besparelse talt med én gang og tælles ikke igen næste dag.
- **0.1.0b33:** Når perioden slutter, vises «fra» først (kontakt, lysprofil, lys blokeret), og så sættes delene tilbage – Adaptive Lighting til sidst. Rummenes egne automationer ser derfor ikke længere perioden som i gang og slukker ikke Adaptive Lighting igen. Slukker en automation alligevel noget lige efter, prøves det én gang mere efter 45 s; står det stadig forkert, er det en advarsel i slut-tjekket (ikke «alt er sat tilbage»). Vagten for Adaptive Lighting tæller de 6 timer fra periodens slut.
- **0.1.0b32:** Varmepumpens forbrug slukket er gennemsnittet (energien) af timer på off med strøm på og under 100 W
  (timer i drift tæller ikke). Lige efter en genstart viser "sparet nu" den sidste værdi ("beregner"), ikke 0. "Nu" for
  en samlet energimåler (fx lys i alt) læses fra dens effektmåler.
- **0.1.0b30–b31:** Genberegningen dækker også maskiner der venter. En varmepumpe, der stod på "off" med strøm på, og som
  Sparetilstand slukker strømmen til, sparer det den selv plejer at bruge slukket ved samme udetemperatur (kompressorens
  oliebundvarmer: ca. 40 W ved frost, få W over 6 °C) – målt i timer, hvor den stod på off. Udetemperaturen kan vælges
  under Besparelse, ellers findes den af sig selv. Var stikket slukket i forvejen, tæller intet.
- **0.1.0b29:** "Genberegn besparelse" (og automatisk én gang ved opstart, når dagen er talt med ældre regler) regner
  dagens besparelse om for de rækker, der kun sparer standby, ud fra 5-minutters-statistikken – dagens tal erstattes,
  og "i alt" flyttes kun med forskellen. En kontakt eller lampe, der ikke svarer, tælles aldrig som slukket. Prislisten
  tjekkes ét sted (sorteret, ingen dubletter eller overlap, timepris vægtet efter tid). Når en periode slutter, tændes
  dele og stik et par sekunder fra hinanden.
- **0.1.0b27–b28:** "plejer" i watt er altid det, reglerne siger lige nu (standby for maskiner der venter og dele der var
  slukket i forvejen) – også lige efter en genstart; "nu" er effektmåleren lige nu. Målere, der mangler mens Home Assistant starter, slås op igen efter
  30 sekunder, så de ikke står som "mangler måler". En ny måler uden historik bruger det, enheden trak lige før den blev
  slukket.
For hver del findes en måler på enheden (energi i kWh først, ellers effekt i W; kan vælges under Konfigurer →
Besparelse og målere → Målere pr. del). Ud fra HA's timestatistik regnes, hvad delen **plejer** at bruge i de samme timer – midterværdien
af de sidste 14 dage, så en enkelt skæv dag ikke tæller, og uden de timer hvor Sparetilstand selv havde slukket.
- **Forventet:** det sædvanlige forbrug i den planlagte periode × prisen i hvert kvarter/hver time. Vises i planen og i
  beskeden dagen før ("forventet besparelse ca. X kr").
- **Sparet:** det sædvanlige forbrug i den tid, delen faktisk var slukket, minus det måleren faktisk målte (aldrig under
  0), × den rigtige pris pr. kvarter/time. Lægges sammen pr. dag og i alt pr. del og gemmes.
- **Fra 0.1.0b18 – det reelt sparede i forhold til hverdagen, ingen gæt:**
  - **Varmepumper** tæller fuldt (det sparede strøm × prisen) – varmen er komfort, der ikke erstattes. Skal en anden
    varmekilde trækkes fra, slås "Varmen fra varmepumperne erstattes af en anden varmekilde" til under Besparelse.
  - **Maskiner, der bare venter** (opvask, vask, tørretumbler – fundet på navnet): kun prisforskellen tæller. Når
    maskinen har kørt senere (målt over det sædvanlige, inden for 14 timer), regnes de flyttede kWh × (prisen i perioden
    − prisen da den kørte). Kører den ikke, tælles intet. Deres sædvanlige forbrug er et trimmet gennemsnit (de kører
    ikke hver dag, så midterværdien ville være 0).
  - **Ting der indhenter bagefter** (køleskab, fryser, dele med "højst slukket", ventilationen): det de bruger ekstra
    efter perioden (indtil de er tilbage ved det sædvanlige, højst 8 timer) × prisen da, trækkes fra.
  - **Dage hvor huset var tomt** (den valgte "alle er væk"-sensor) tæller ikke med i det sædvanlige forbrug.
  - **Enheder uden måler** gættes ikke med; de står som "Ikke talt med (ingen måler)".
  - **Hovedmåler som kontrol:** hele husets forbrug (valgt måler, ellers elmåleren fra Energi-oversigten), mens der
    spares, mod det sædvanlige i de samme timer – vises ved siden af summen af delene, erstatter den ikke.
  - Arten kan rettes pr. række med `data["spartype"]`/option `savings_kinds` (`spar`, `indhent`, `udskudt`).
- Lys: ud fra en måler for alt lys (fx "Lys Total"); er det Powercalc, står der, at det er regnet ud fra lampernes styrke.
- **Nye Powercalc-målere (0.1.0b21):** en Powercalc-måler, der lige er lavet, har ingen historik, så der var intet
  sædvanligt forbrug og ingen besparelse. Nu regnes det baglæns ud fra lampernes/skærmens egen historik (tændt/slukket
  og lysstyrke) med samme regel som Powercalc-måleren (tilstandene *fixed* og *linear*, med standby, kalibrering og
  gange-faktor): det sædvanlige forbrug for de timer, måleren ikke har statistik for endnu, og den del af dagens
  spare-periode, der gik, før besparelsen kunne tælles (før målerens første aflæsning regnes ud fra historikken,
  derefter bruges måleren). I en Powercalc-gruppe behandles hver lampe for sig: en gammel lampe med egen statistik
  beholder den, kun de nye regnes ud. Målerens egen statistik bruges, så snart den findes, og efter 14 dage regnes
  intet længere baglæns. Andre Powercalc-tilstande (bibliotekets profiler/LUT, skabeloner, playbooks) regnes ikke ud –
  den række venter på sin egen historik som før. Rækken viser fx "beregnet ud fra lampernes historik" (attributterne
  `beregnet` og `beregnet_ud_fra` pr. række). Det sker af sig selv ved start og hver time;
  `sparetilstand.genberegn_besparelse` regner det hele igen (uden at tælle noget to gange).
- `sensor.sparetilstand_sparet_i_dag`/`_i_alt` er summen af delene. Attributten `besparelse` på `sensor.sparetilstand_dele`
  har `linjer` (korte tekster til kortet), `forklaring`, `ikke_maalt`, `trukket_fra_kr`, `flyttet_kr`, `hovedmaaler`.
  Pr. del findes `sensor.sparetilstand_sparet_<del>_kr`/`_kwh` til HA's statistik-grafer.

## Pause, plan for i morgen (0.1.0b21)

- **Pause**: "Pause i 1/2/3/4 timer / resten af dagen" i kortet, med tjenesten `sparetilstand.pause` (`timer` eller
  `resten_af_dagen`) eller knapperne i beskeden "Sparetilstand er i gang", der kommer, når planen starter (kan slås fra:
  *Besked når planen starter*; kommer ikke i stille tid, men når den er slut). Alt sættes tilbage med det samme, planen
  starter ikke under pausen og fortsætter af sig selv bagefter. Pausen gemmes og gælder også efter en genstart.
  `sparetilstand.genoptag` (eller "Fortsæt nu") stopper pausen. Slået til i hånden før pausen → slås til igen bagefter.
  Pausen står i `sensor.sparetilstand_tekst`, i `pause_til` på hovedkontakten/status og i `pause` på dele-sensoren.
- **Plan for i morgen**: `sensor.sparetilstand_plan` har `i_morgen` (perioder, niveauer med farve, hvad hvert niveau
  slukker, forventet besparelse pr. periode og i alt efter den målte metode) og kortet viser den som en tidslinje.
  Dagen-før-beskeden nævner, hvad hvert niveau slukker.
- **Spring en periode over**: `sparetilstand.spring_periode` (`start` = periodens id, `spring: false` fortryder).
- **Lås niveau for en dag**: `sparetilstand.laas_niveau` (`dato`, standard i morgen; `niveau`, tomt = fjern låsen).
- Knapper i beskederne håndteres ét sted: også den gamle iOS-hændelse, og et tryk der kommer to gange, tæller én gang.

## Ekstra (alle slået fra som standard, undtagen dagsrapporten)
- **Dagsrapport:** når dagens sidste spare-periode slutter: "Sparetilstand sparede ca. 23 kr i dag – mest på
  varmepumperne (11 kr)".
- **Fuld når alle er væk:** `zone.home` = 0 (eller en valgt "alle er væk"-sensor) → Fuld i spare-perioder.
- **Starttids-forslag:** for opvasker/vaskemaskine/tørretumbler findes en typisk kørsel i historikken og den billigste
  starttid – kun et forslag i kortet og beskeden, ingen styring.
- **Forvarmning:** de valgte termostater hæves 0,5–2 °C i timerne før en spare-periode (aldrig over komfortgrænsen) og
  sættes tilbage, når perioden starter.
- **Forslag (0.1.0b24):** én gang om ugen ser integrationen på alle strøm- og energimålere (rigtige og Powercalc) de
  sidste 3 uger og holder dem op mod prisen time for time. Den foreslår kun enheder, der kan tændes og slukkes, som ikke
  allerede er med, og som ikke står under "Rør aldrig disse". Hvert forslag viser, hvad I cirka sparer om året, den
  anbefalede handling og en kategori, med knapperne **Tilføj** og **Afvis**. Køleskab/fryser, netværk, alarm og PC/konsol
  får aldrig bare "Sluk", kun "Sluk med bekræft" (et køleskab højst 1 time ad gangen); vaskemaskine, opvasker og
  tørretumbler kommer under starttids-forslag. Billadere, varme, ventilation, pumper og lamper i rummene foreslås ikke.
  Det der bruger strøm hele tiden (10 W eller mere), står i sit eget afsnit. Samme sted foreslås prisgrænser til
  niveauerne ud fra de sidste 90 dages priser (fx de 10/5/2 % dyreste timer), med knappen **Brug forslaget**.
  Tjenester: `sparetilstand.analyser_forslag`, `tilfoej_forslag`, `afvis_forslag`, `brug_graenseforslag`.

## Sundhedstjek, Prøv i morgen, Kopiér opsætning (0.1.0b26)
- **Sundhedstjek** (`sensor.sparetilstand_sundhed`, tjenesten `sparetilstand.sundhedstjek`): tjekker hver dag kl. 14 og en time før hver periode, at alle enheder, målere, prisen og telefonerne svarer. Én besked om dagen, hvis noget skal ses efter.
- **Prøv i morgen** (`sparetilstand.proev_i_morgen`): regner morgendagens plan igennem med præcis de samme regler som den rigtige kørsel – niveauer, hvad der slukkes og tændes hvornår – uden at røre noget.
- **Kopiér opsætning** (`sparetilstand.eksporter_opsaetning` / `importer_opsaetning`): alle valg som én tekst (også som backup). Enheder, der ikke findes i det andet Home Assistant, skal vælges eller springes over først.

## Forbered før perioden (0.1.0b27, slået fra som standard)
En række kan få et forspring i de billige minutter lige før en planlagt periode: et køleskab/en fryser med indstillelig temperatur køles lidt ekstra (eller et stik holdes tændt), en varmepumpe varmer lidt mere (eller køler, når den køler), ventilationen kører et trin højere. Vælges på rækkens (i) i kortet eller med `sparetilstand.set_forbered` (`del`, `minutter` – 0 = fra, `maal` koldere/varmere/taendt/trin, `vaerdi`).
- Kun når prisen lige nu er under startgrænsen og ikke i en dyr strækning, perioden faktisk kører, og tabellen faktisk slukker rækken i perioden («Sluk med bekræft»-rækker og hvidevarer, der venter på billig start, røres ikke).
- Aldrig noget under «Rør aldrig disse» (fx køkkenets køleskab og fryser). Én gang pr. periode.
- Når perioden starter, tager delen over, og «sådan var den før» er værdien fra FØR forberedelsen – så slutningen sætter alt tilbage præcis som før. Tager ingen del den (perioden springes over, enheden er i brug), sættes den tilbage senest 5 minutter efter starten. Ændrer en person den imens, får den lov at blive.
- Prøvekørsel skriver kun i loggen. «Prøv i morgen» viser forberedelsen i tidslinjen.

## Entiteter
| Entitet | Hvad |
|---|---|
| `switch.sparetilstand` | Sparetilstand til/fra (manuelt) |
| `switch.sparetilstand_auto` | Følg planen |
| `switch.sparetilstand_varsel` | Besked dagen før |
| `switch.sparetilstand_provekorsel` | Prøvekørsel (rører intet, skriver kun i loggen – attribut `log`) |
| `select.sparetilstand_niveau` / `_lys_valg` / `_hvornaar` | Niveau, Lys, Hvornår |
| `number.sparetilstand_*` | prisgrænse, mindste tid, kør altid ved, Mellem/Fuld/niveau 4/niveau 5 fra, hold, huller, standby-watt, pynt-watt, svagt % |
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
| `sensor.sparetilstand_sparet_<del>_kr` / `_kwh` | Sparet pr. del (lys, pynt, skaerm, varme, ventilation, stik, udsugning, egne) |

Tjenester: `sparetilstand.start` (valgfrit niveau), `sparetilstand.stop`, `sparetilstand.recompute_plan`,
`sparetilstand.answer`, `sparetilstand.send_notification`, `sparetilstand.taend_rum`, `sparetilstand.set_lysprofil`,
`sparetilstand.slet_lysprofil`, `sparetilstand.foreslaa_lysprofiler`, `sparetilstand.dagsrapport`,
`sparetilstand.set_niveauer`, `sparetilstand.set_del_niveau`.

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

## Spørgsmål og svar
**Hvad sker der, hvis Home Assistant genstarter midt i en periode?** Alt, der er ændret, står på disken. Efter
starten fortsætter perioden, og alt sættes tilbage til tiden – også hvis en varmepumpe var ved at blive tændt igen.

**Hvad hvis prissensoren forsvinder?** Se [sikkerhed](#det-lover-den-sikkerhed): den starter ikke uden priser, og en
periode, der kører, slutter til tiden ud fra de priser, den kendte.

**Kan jeg selv tænde lyset?** Ja, altid – med kontakt, app eller stemme. Kun lys, en automation tænder, holdes nede.

**Hvordan springer jeg resten af i dag over?** Sluk `switch.sparetilstand`: alt sættes tilbage, og planen holder pause
resten af perioden. Tænder du den igen, følger den planen igen. Hele dagen kan springes over fra beskeden dagen før.

**Jeg ændrede noget selv under perioden – hvad sker der bagefter?** Det, Sparetilstand ændrede, sættes tilbage til det,
det var *før* perioden. Stik, du selv har tændt, røres ikke.

**Hvorfor slukker et standby-stik ikke?** Det bruger mere end standby-grænsen (`number.sparetilstand_standby_watt`),
eller forbruget har ikke været lavt længe nok. Kortet viser "Venter – i brug".

**Hvordan ser jeg, hvad den gør?** I `switch.sparetilstand_provekorsel`'s attribut `log`, i
`sensor.sparetilstand_dele` (hver del med status) og under Konfigurer → *Se hvad hvert niveau gør*.

---

## English

Sparetilstand ("power save mode") saves electricity when power is expensive. It switches off decoration, standby
plugs and screens, pauses an exhaust fan, switches off heat pumps (another heat source, e.g. district heating, takes
over), lowers the ventilation in the most expensive hours, keeps automatic lights low and can set **any** switch,
light, fan, select, number or thermostat to a saving value. Everything it changes is saved first and **restored
exactly** afterwards, also across restarts. It can run by itself from the electricity prices. No AI decides
anything; the rules are fixed.

> Beta. It starts in **dry run**: it works out the plan and writes down what it *would* do without touching anything.
> Switch `switch.sparetilstand_provekorsel` off when you trust it.

### Guarantees
- **Everything is put back exactly as it was before the period** – the state before the change is saved to disk first,
  so a restart (or a power cut) in the middle of a period loses nothing. 0.1.0b21: it is saved once per period, the
  first time Sparetilstand is about to touch a device, and never overwritten while the period lasts (level changes,
  a device released and taken again, a device joining on a higher level, restarts). What was off before stays off
  (also a heat pump whose supply was off). Saved per type: thermostats/heat pumps – mode, set point (or low/high), fan,
  swing (vertical and horizontal), preset, supply and flags; ventilation – the steps; own devices – on/off, select
  option, number value, fan (on, speed or preset, oscillation, direction), light (on, brightness, colour temperature or
  colour); plugs, screens, decoration, exhaust and light helpers – on/off.
- **A person decides:** a device a person changes during the period (switched on by hand, or changed after it was put
  back) is left as the person set it – it is not put "back", and the end report does not count it as an error.
- **Heat pumps** get their power back first (only if it was on before); then Sparetilstand waits until the unit
  answers (and had 20 s to start, at most 10 minutes), sets the mode, then preset, fan and swing, and the set point
  last. Each call is read back and retried (the b20 check).
- **The end report** compares every device field by field with the state from before the period and lists what does
  not match in plain Danish; «Prøv igen» sends every field again. It also comes when the mode is switched off by hand.
- **No prices, no start.** If the price sensor disappears during a period, the period finishes on the prices already
  known (day-ahead prices do not change) and ends on time. After 30 minutes without prices a repair issue appears.
- **Safety before saving:** the exhaust runs again at once on high CO2 or while the 3D printer prints; ventilation
  goes up on high CO2/humidity and runs normally during the unit's own boost/cooling; a plug is only switched off
  when what is on it is idle.
- **Never touched:** locks, alarm panels, cameras, sirens, valves, mowers, vacuums and water heaters cannot be chosen.
  Do not add fridges, freezers, network gear or servers as standby plugs.
- **People decide:** a light a person switches on is never dimmed or switched off.
- **Renamed entities** are followed automatically; **deleted** ones raise a repair issue that removes them with one click.
- **Removing the integration** puts everything back first.
- **0.1.0b13:** a gap in the price sensor never switches a running period off and on again (prices kept from midnight
  yesterday, the running period keeps its start/end); forecast prices never override real ones; a heat pump switched
  on by hand is left alone for the rest of the period; new levels 4/5 copy the level below (light never "Off");
  ambient helpers are only switched off in the common rooms (option `light_ambient_rooms`).
- One exception: a screen with a presence sensor is not switched back on when nobody is there at the end – its own
  automation switches it on when someone arrives.

### Install
HACS → ⋮ → **Custom repositories** → `https://github.com/MRDonnii/sparetilstand`, type **Integration**. Download
**Sparetilstand**, restart Home Assistant, then Settings → Devices & services → **Add integration** → Sparetilstand.

### Set-up
1. **Electricity price:** pick the price sensor (Strømligning, Energi Data Service, Nord Pool or any sensor with a price
   list). *Quarter hours* follow the price exactly; *hours* are calmer.
2. **Configure:** the menu is grouped – Lights, Decoration/screen/plugs/exhaust, Heat pumps and ventilation, **Your own
   parts**, Notification, Savings and meters, Extras, and **See what each level does** (a preview). *Save and close*
   stores everything.
3. Add the light and screen conditions below to your own automations.
4. Watch the log (attribute `log` on `switch.sparetilstand_provekorsel`) for a few days, then switch dry run off.
5. Switch on **Follow the plan** (`switch.sparetilstand_auto`), or answer yes in the notification the day before.

### Levels
*Let* (light): decoration, screen, standby plugs, exhaust. *Mellem* (medium): also heat pumps, ventilation down in
the most expensive hours, lights dim. *Fuld* (full): as Mellem, and lights do not switch on by themselves.
*Automatisk efter pris* picks the level from the price (Let from the price limit 5.00, Mellem from 6.50, Høj from 8.00 kr/kWh by default for new installs), holds a
level at least 30 minutes, but jumps up to Fuld at once. Which part runs on which level can be changed in
`text.sparetilstand_niveau_dele`; your own parts have their levels in their own settings.

**1 to 5 levels (0.1.0b10).** Configure → **Levels** sets the number of levels (1–5, default 3), their names and the
price each level starts at (applies at once). A level is used when the price is at least its limit; limits must rise
(equal: the higher level wins; falling limits give a form error, or a warning when set on the number entities).
Level 1's limit is the plan's price limit (`number.sparetilstand_pris_graense`); levels 2–5 use
`number.sparetilstand_auto_mellem`, `_auto_fuld`, `_auto_niveau4` (default 10), `_auto_niveau5` (default 12).
Internal ids never change: `Let`, `Mellem`, `Fuld`, `Niveau4`, `Niveau5` (states, stored data, parts, profiles);
default names Let, Mellem, Høj, Meget høj, Maks are display only. Each level has its own row in the level table
(levels 4/5 start like Høj). In *Automatisk* the light choice and light-profile rooms are the same on every level,
taken from level 2's row (level 1's with one level). The hold time only delays a step down. With fewer levels, a
manually chosen level that no longer exists becomes the highest level. Own parts/profiles saved with 3 levels that
save on Høj also save on levels 4/5 until changed. The text entity still holds only the rows of levels 1–3 (255
character limit); use the service `sparetilstand.set_niveauer` (`antal`, `navne`, `fra_kr`, `dele`; list in level
order or mapping by id) for the rest. For the card, `sensor.sparetilstand_dele` has `niveau_antal`, `niveauer`,
`niveau_liste` (`[{"id", "nummer", "navn", "fra_kr", "graense_entity", "dele"}]` for the levels in use),
`niveau_navne`, `niveau_dele`, `niveau_indhold`, `niveau_valg`, `auto_lys_niveau`, `niveau_farver` (`{id: hex}`; the
scale depends on N: red; yellow/red; green/yellow/red; +orange; +purple) and `del_matrix` (see the Danish section).

**Per-part level table (0.1.0b10).** Every single part (each heat pump, plug, decoration light, own part, the
screen, exhaust, ventilation step, and light per room) can have its own action per level: `ror_ikke` (leave), `sluk`
(off), `taend` (on), `vaerdi` (the own part's value), `trin_ned`/`laveste` (ventilation), `normalt`/`svagt`/`preset`/
`slukket` (light). Only cells set by the user are stored (`cells`); a stored cell wins, every other cell is worked out
from the settings of before, so an install without own cells behaves exactly as before. Set one cell with
`sparetilstand.set_del_niveau` (`del`, `niveau`, `handling`; `standard` removes it). The table is per device (no
group rows; the level's light choice is only the default behind the room rows). Add a device with
`sparetilstand.tilfoej_enhed` (`entity_id`, `navn`, `vaerdi`, `handlinger`; power-metered switches wait while in use,
helpers/automations/Adaptive Lighting use no power, forbidden domains are refused) and remove one with
`sparetilstand.fjern_enhed` (`del`; put back first when saving). Both save, then reload the entry; the saved state is
kept. Safety rules (wait while in use,
exact restore, cheapest hour, only if unchanged, one light choice in Automatisk) still apply.

### Switch off with confirmation (0.1.0b11)
Rows with one device also offer `sluk_bekraeft`: a device in use is never switched off by itself. The phone asks
(Switch off now / when it is done / let it run today) and a speaker can say a friendly message (not in the quiet
hours, default 21–7); it is switched off when it goes to standby. A printing 3D printer is never switched off.
Services `sparetilstand.set_advarsel` and `sparetilstand.proev_advarsel`; see the Danish section.

### Page and cards (0.1.0b15)
The cards come with the integration (`custom:sparetilstand-card`, `custom:sparetilstand-price-card`); no card pack is
needed. The integration makes its page and keeps it up to date at every start: its own dashboard `/sparetilstand`
(default), a tab `sparetilstand` on a dashboard you choose, or no page (*Configure → Page*). Only its own card in its own
tab is ever changed; a page it did not make is only used when you tick *take over* (only the power save card in it is
swapped, the old config is kept). Devices in the table are shown under categories (suggested from kind, name and area;
move, rename, add and delete them under *Ordne og kategorier*, services `opret_kategori`, `omdoeb_kategori`,
`slet_kategori`, `flyt_kategori`, `set_kategori`, `flyt_enhed`) – only how the table is shown, never control.

### Your own parts
Configure → **Your own parts** turns any switch, helper, automation, light, fan, select, number or thermostat into a
part: choose the value while saving (off/on, a light dimmed to a percent, a fan percent, a select option, a number,
a thermostat off or set to a temperature), the levels, and optionally "wait while in use" (an entity plus states such
as `printing`, or a limit such as 20 W). Afterwards it is restored exactly; an entity that does not answer at the end
is restored as soon as it answers again. Optional (0.1.0b9): **put back in the cheapest hour afterwards** (at most N
hours later, default 6, optionally by a clock time; an earlier hour wins when at most a set amount dearer; without
prices at once; kept over a restart) – e.g. a garage fridge – and **only put back if nobody changed it meanwhile**
(a one-shot part such as a compressor). Example: a PC power profile `select.my_pc_power_profile` → `Power saving` on
all levels replaces a hand-made automation that followed `switch.sparetilstand`.

### Lights and screen
`binary_sensor.sparetilstand_lys_blokeret` is on when lights must not switch on by themselves (level Fuld). Add it as a
condition to the part of your automation that **turns lights on** (not to the part that turns them off):

```yaml
conditions:
  - condition: template
    value_template: >-
      {{ trigger.id != 'presence_on' or is_state('binary_sensor.sparetilstand_lys_blokeret', 'off') }}
```

Screen: add `binary_sensor.sparetilstand_skaerm_blokeret` is `off` to the automation that switches the screen on. On
*Dim*, lights an automation or scene switched on in the chosen areas are capped at the dim percentage. Light profiles
per room (Lights → Light per room) use the service `sparetilstand.taend_rum` – see the Danish example above. Both
sensors are off in dry run.

### Savings with new Powercalc meters (0.1.0b21)
A Powercalc sensor created today has no history, so its row had no usual use and no saving. The usual use (for the
hours before the meter's own statistics) and the part of today's period before the saving could be counted are now
worked out backwards from the source entity's recorder history (on/off and brightness) with the sensor's own rule
(modes *fixed* and *linear*, standby, calibrate, multiply factor). In a Powercalc group each member is handled on its
own; members with their own statistics keep them. Other modes (library/LUT, templates, playbooks) are left alone. The
row shows "beregnet ud fra lampernes historik" (`beregnet`, `beregnet_ud_fra`). It runs at start and every hour;
`sparetilstand.genberegn_besparelse` works it out again without counting anything twice.

### Suggestions (0.1.0b24)
Once a week (and with `sparetilstand.analyser_forslag`) every energy/power meter is read from the hourly statistics of
the last 21 days and held against the price of each hour. Only switchable entities (switch/light/fan on the meter's
device, the Powercalc source entity or the same name) that are not on the list and not under "never touch" are
suggested; car chargers, heating, ventilation, pumps, room lamps and meters for returned energy are never suggested.
Each suggestion (`sensor.sparetilstand_dele` attribute `forslag_nye`) has the saving per year, the action and a
category; fridges/freezers, network, alarm and PCs only ever get "Sluk med bekræft" (a fridge at most one hour off),
washing machines/dishwashers/dryers go to the start-time tips. Constant use of 10 W or more is listed apart. The level
limits are suggested from the last 90 days of prices (top 10/5/2 % with three levels) and set with
`sparetilstand.brug_graenseforslag`. Nothing is switched or changed until "Tilføj" or "Brug forslaget" is pressed.

### Overview (0.1.0b25)
- **Slukket lige nu** (`sensor.sparetilstand_slukket_nu`): every device Sparetilstand holds right now, with its status (switched off, waiting for the cheapest hour, waiting because it is in use, failed, switched on by a person). "Tænd igen" (service `sparetilstand.taend_igen`, field `del`) puts it back at once and leaves it alone for the rest of the period.
- **Besparelse over tid** (`sensor.sparetilstand_besparelse_historik`): the saving per day (kept for 400 days in its own store), the last 12 months and the devices that saved the most. Months before the daily history come from the month report.
- **Expected saving per hour**: the plan sensor's `forventet_pr_time` (per price slot). The price charts show it in the tooltip and as a total next to the plan line.

### Health check, Try tomorrow, Copy setup (0.1.0b26)
- `sensor.sparetilstand_sundhed` / `sparetilstand.sundhedstjek`: daily at 14 and an hour before every period; one message a day when something needs a look.
- `sparetilstand.proev_i_morgen`: tomorrow's plan worked out with the run's own rules, touching nothing.
- `sparetilstand.eksporter_opsaetning` / `importer_opsaetning`: every choice as one text (also a backup).

### Prepare before the period (0.1.0b27, off by default)
Per row (own parts with a temperature/number or on/off, heat pumps, ventilation): a head start in the cheap minutes right before a planned period – colder, warmer, kept on or a higher ventilation step (`sparetilstand.set_forbered`). Only when the price now is cheap, the period runs and the row is really switched in it; never "never touch" devices; once per period. The part that takes the row at the start uses the value from before the preparation as its "before", so everything ends exactly as before; untaken rows are put back at the latest 5 minutes after the start; a person's change wins.

### FAQ
- **HA restarts during a period?** Nothing is lost; the period continues and everything is restored on time.
- **Can I still switch lights on myself?** Always.
- **Skip the rest of today?** Switch `switch.sparetilstand` off: everything is restored and the plan pauses for the rest
  of the period. Switching it on again resumes the plan.
- **Why does a plug not switch off?** It uses more than `number.sparetilstand_standby_watt`, or not for long enough yet.

Entities, services, the plan rule, the notification and the savings calculation are described in the Danish part
above; entity ids are the same in every language, and entity names follow the language of your Home Assistant.

License: MIT.
