# Norsk Mealie-konverter

*Rydd, oversett og konverter oppskrifter til Mealie.*

> **English summary:** A small, dependency-free Python tool that cleans
> up messy recipe text (typically copied from social media or English
> recipe sites), translates common terms to Norwegian with a simple
> deterministic word list (not AI), converts cups/oz/°F to dl/grams/°C,
> flags anything uncertain instead of guessing, and imports the result
> into [Mealie](https://mealie.io). Runs as a CLI or a local web page.
> No login — LAN/Tailscale only, never expose it directly to the
> internet. Licensed under AGPL-3.0-or-later.

**Viktig, rett ut:**

- Oversettelsen bruker kun en enkel, deterministisk ordliste — **ikke
  AI**. Ukjente ord beholdes, og usikre ting flagges i stedet for å
  gjettes. Les alltid gjennom flaggene.
- Verktøyet har **ingen innebygd innlogging** og er bare ment for
  LAN/Tailscale. Ikke eksponer det rett mot internett.
- Testet mot Mealie versjon `v3.33.0`.
- Koden er i hovedsak skrevet med AI etter mine spesifikasjoner og
  testet mot en ekte Mealie-instans; selve oppskriftsoversettelsen
  bruker ikke AI. Hobbyprosjekt som lappes etter behov.

Lite lokalt verktøy som rydder rotete oppskriftstekst. **Hovedbruken er å
komme over en video på sosiale medier eller en engelsk oppskrift og
konvertere den til norsk:** lim inn videobeskrivelsen/undertekstene eller den
engelske teksten, og få norske enheter, norsk temperatur/tid og vanlige
ingrediensord oversatt. Norske oppskrifter normaliseres også. Verktøyet
flagger ukjente/mistenkelige enheter i stedet for å gjette, og gir
strukturert resultat, schema.org/Recipe JSON-LD med validering, ryddig
forhåndsvisning og Mealie-payload (dry-run).

Kun Python 3 stdlib — ingen pip-avhengigheter, ingen nettverkskall i normal bruk.
Nettsidevarianten ligger i `web/` (se `web/README.md`) og gjenbruker
konverteringen og Mealie-kallene herfra, så CLI og nettside ikke glir
fra hverandre.

## Bruk

```bash

# Engelsk videobeskrivelse -> norsk oppskrift (hovedbruken)
python3 oppskrift.py eksempel-engelsk.txt

# Ryddig tekst med flagg og JSON-LD-validering (norsk eksempel)
python3 oppskrift.py eksempel-rotete.txt

# Språk: auto (standard, gjettes fra teksten), no eller en.
# Engelsk ordliste kjøres bare på engelsk tekst, så norsk «bake» og
# «and» (fuglen) ikke oversettes.
python3 oppskrift.py rotete.txt --lang en
python3 oppskrift.py rotete.txt --lang no

# Bare JSON-LD
python3 oppskrift.py eksempel-rotete.txt --format jsonld

# Strukturert JSON (mengde/enhet/navn per ingrediens, flagg, validering)
python3 oppskrift.py eksempel-rotete.txt --format json

# Fra stdin
cat rotete.txt | python3 oppskrift.py -

# Enkel webside for rask lokal test (hovedsiden er web/, se Docker)
python3 oppskrift.py --serve 8765   # åpne http://localhost:8765
```

Inndata kan ha overskrifter (`Ingredienser:`, `Fremgangsmåte:`, eller engelsk
`INGREDIENTS:`, `You will need`, `Instructions`, `Directions`, `Method`),
metadata (`4 personer`, `Tid: ca 1 time 20 minutter`, `Serves: 4`,
`Prep time: 15 minutes`, `Cook time: 25 minutes`) eller være helt
ustrukturert — første korte linje blir tittel, linjer som starter med en
mengde blir ingredienser, og nummererte linjer (`1. Preheat …`) blir steg,
aldri ingredienser. En linje `Oppskrift:` alene er bare en overskrift og
sender ikke ingrediensene til fremgangsmåten. Metadata (`Steketid:` osv.)
leses bare utenfor fremgangsmåten, så et steg som starter med `Steketid:`
blir stående som steg. `Yield: 2 dozen cookies` / `Yield: 2 loaves`
beholdes som «2 dusin kjeks» / «2 brød» og flagges — det tolkes ikke som
porsjoner. Intervaller beholdes også: `Serves: 4-6` blir «4–6 porsjoner»
og `Makes: 10-12 muffins` blir «10–12 muffins», ingenting kuttes til
første tall.

Rot fra videobeskrivelser tåles: emojis, hashtags og lenker fjernes,
åpenbare promo-linjer («Follow me …», «Link in bio», «Subscribe …»,
`@brukernavn`) fjernes, og alt som fjernes flagges i rapporten i stedet for
å forsvinne stille. Et ekte steg med promo-avslutning («Bake for 10
minutes. Thanks for watching!») beholdes, bare promo-delen strippes.
`bake @180°C` treffes ikke av @-mønsteret. Prat før/etter oppskriften
beholdes som beskrivelse og flagges, så du kan slette den selv.
Nummererte steg og ALL CAPS-overskrifter håndteres.

## Engelsk → norsk: konverteringstabell

| Engelsk | Norsk | Avrunding |
|---|---|---|
| 1 cup | 2,37 dl (f.eks. 2 cups → 4,75 dl, 1/4 cup → 0,6 dl) | nærmeste 0,05 dl under 2 dl, ellers 0,25 dl |
| 1 tbsp / tablespoon | 1 ss | 1:1 |
| 1 tsp / teaspoon | 1 ts | 1:1 |
| 1 oz / ounce | 28,35 g (f.eks. 8 oz → 225 g) | nærmeste 5 g |
| 1 lb / pound | 454 g (kg fra 1 000 g) | nærmeste 5 g |
| 1 fl oz / fluid oz | 29,57 ml (ml under 100 ml, dl fra 100 ml; 2 fl oz → 60 ml, 4 fl oz → 1,2 dl) | nærmeste 5 ml / 0,05–0,25 dl |
| 1 pint | 4,73 dl | nærmeste 0,25 dl |
| 1 quart | 9,46 dl | nærmeste 0,25 dl |
| 1 stick (smør) | 113 g | nærmeste 5 g |
| 1 slice / 2 slices | 1 skive / 2 skiver | — |
| 1 pinch / 2 pinches | 1 klype / 2 klyper | flagges som upresis |
| 1 can / 2 cans | 1 boks / 2 bokser | flagges som upresis |
| 350 °F / degrees F / Fahrenheit | 175 °C (425 °F → 220 °C, −10 °F → −25 °C) | nærmeste 5 °C |
| minutes/mins, hours/hrs, seconds/secs | min, t, sek (også «bake for 25 minutes» → «stek i 25 min») | — |
| inches / `9"` / `9 in.` / `9-inch` (formstørrelse) | cm (9x13-inch → 23 x 33 cm, 9" pan → 23 cm, 9–10 inches → 23–25,5 cm) | nærmeste 0,5 cm |
| a pinch of | en klype | flagges som upresis |
| to taste | etter smak | flagges som upresis |
| flaky sea salt | flaksalt | — |
| large egg / small egg | stort egg / lite egg | størrelsen beholdes og flagges |

Avrundingen er monoton: mer inn gir aldri mindre ut (2 fl oz blir ikke
mindre enn 1,9 fl oz). Avviker cup-avrundingen over 10 % fra nøyaktig
verdi, flagges det. Krysser et mengdeintervall en enhetsterskel, skrives
begge enhetene ut (`2–4 fl oz` → `60 ml–1,2 dl`, `1–50 oz` →
`30 g–1,42 kg`) i stedet for å blande tall og benevning fra ulike enheter.

**Mengdeformat (én regel):** volum/vekt (dl, l, ml, cl, g, kg) skrives med
norsk desimalkomma — `1,5 dl` forblir `1,5 dl`, og `2 cups` blir `4,75 dl`.
Skjeer og antall (ss, ts, stk, fedd, skive …) skrives som enkle brøker —
`1/2 ts`, `1 1/2 ss`.

Vanlige ingrediensord og fraser oversettes med en enkel ordliste i koden
(`flour`→`hvetemel`, `baking soda`→`natron`, `preheat the oven to`→`forvarm
ovnen til`, `line a baking sheet with parchment paper`→`kle en stekeplate
med bakepapir` …). Det er **ikke** full oversettelse: ukjente engelske ord
beholdes, og engelske oppskrifter flagges med beskjed om å kontrollere
fremgangsmåten. Ordlista kjøres bare på engelsk tekst (se `--lang` over),
ingrediensnavn får aldri steg-fraser, og ingenting oversettes dobbelt.

**Forbehold om cup:** cup er et volum, så tørrvarer i cups blir dl, ikke
gram — tettheten varierer med ingrediens og pakking. Verktøyet flagger
mel, sukker, sjokoladebiter, havregryn, kakao og lignende i cups, så du
kan veie selv hvis du vil ha gram.

## Hva som normaliseres og flagges

- Enheter: `gram`→`g`, `kilo`→`kg`, `liter`→`l`, `desiliter`→`dl`,
  `spiseskje`/`msk`→`ss`, `teskje`→`ts`, `stk`, `fedd`, `ml`, `cl`.
  Intervaller med desimal beholdes: `1–1,5 liter`→`1–1,5 l`.
- Tid: `minutter`/`minutt`→`min`, `timer`/`time`→`t`, `halv time`→`30 min`.
  Total tid regnes fra forberedelse + steketid når den mangler, og
  formateres pent (`1 t 30 min`) i tekst, JSON-LD og Mealie-payload.
- Temperatur: `225 grader` / `225°C` / `225 C` → `225 °C`. Negative
  frysetemperaturer (`-18 °C`) er normale og flagges ikke.
- Brøker: `½`→`1/2`, `1½`→`1 1/2`, `1.5`→`1,5`. `1/0` krasjer ikke —
  linjen flagges som ugyldig mengde.
- Flagges (beholdes, gjettes ikke): upresise enheter (`pakke`, `neve`,
  `kopper`, `klype`, `boks` …), tvetydig `t`, ingrediens uten mengde,
  mengde 0, mistenkelig store mengder, mye salt (men ikke `saltet smør`),
  temperatur over 300 °C, manglende tittel/porsjoner, yield-enhet som
  ikke er porsjoner, eggstørrelse.

## JSON-LD

Genereres fra strukturen (`name`, `recipeYield`, `totalTime`/`prepTime`/
`cookTime` som ISO 8601, `recipeIngredient`, `recipeInstructions` som
`HowToStep`). Valideringen rapporterer feil i påkrevde felt (`name`,
`recipeIngredient`, `recipeInstructions`, `@context`, `@type`), ugyldige
varigheter i alle tre tidsfelt (tom `PT` er ugyldig — minst én av H/M
kreves) og manglende anbefalte felt (`description`, `image`, `author` …).
Temperatur har ikke et standardfelt i schema.org/Recipe og står derfor i
fremgangsmåten og i den ryddige visningen, ikke som eget JSON-LD-felt.

## Mealie

Mealie-adressen settes med `MEALIE_BASE_URL` (standard
`http://localhost:9925`), API under `/api`.
CLI og nettside bruker samme funksjon (`mealie_send_recipe` i
`oppskrift.py`): steg 1 `POST /api/recipes` med `{"name": …}` gir en slug
(både ren streng og objekt håndteres), steg 2 `PUT` (eller `PATCH`, se
under) `/api/recipes/{slug}` med hele oppskriften. Feiler steg 2, forsøkes
best-effort rollback med `DELETE /api/recipes/{slug}` så det ikke blir
liggende en tom oppskrift. Feil (HTTP-feil, ingen kontakt, ugyldig JSON
fra Mealie/proxy) gir lesbar melding uten traceback, og API-nøkkelen
forekommer aldri i meldinger eller logger.

**Dry-run (standard, sender ingenting):**

```bash
python3 oppskrift.py eksempel-rotete.txt --mealie-dry-run
```

Viser nøyaktig payload og visnings-URL (`/g/{gruppe}/r/<slug>`), med
headeren `Authorization: Bearer <MEALIE_API_KEY>` (nøkkelen vises aldri).

**Ekte opplasting** krever nøkkel og uttrykkelig bekreftelse:

```bash
export MEALIE_API_KEY=<ditt-token>
# valgfritt:
# export MEALIE_BASE_URL='http://localhost:9925'
# export MEALIE_GROUP='home'
# export MEALIE_PUBLIC_URL='http://100.64.0.1:9925'  # f.eks. Tailscale
# export MEALIE_UPDATE_METHOD='PUT'   # eller PATCH
python3 oppskrift.py rotete.txt --mealie-upload --yes
```

Alternativt: kopier `mealie_config.example.json` til `config.json`, fyll
inn `api_key` selv (og ev. `base_url`, `group`, `public_url`,
`update_method`), og la filen ligge lokalt (den er i `.gitignore` — del
den aldri). **Miljøvariabler overstyrer alltid `config.json`**, konsekvent
for alle felt. Eneste unntak for tom verdi: `MEALIE_PUBLIC_URL=""`
(eksplisitt tom) tømmer `public_url` selv om `config.json` har en verdi;
for de øvrige feltene faller en tom miljøvariabel tilbake til
`config.json`/standard, så en påkrevd verdi aldri slettes stille.

| Miljøvariabel | config.json | Standard | Betydning |
|---|---|---|---|
| `MEALIE_BASE_URL` | `base_url` | `http://localhost:9925` | Mealie-adresse API-et kalles på |
| `MEALIE_API_KEY` | `api_key` | — | API-nøkkel/token |
| `MEALIE_GROUP` | `group` | `home` | Gruppe i visningslenken `/g/{gruppe}/r/{slug}` |
| `MEALIE_PUBLIC_URL` | `public_url` | — | Visnings-URL hvis base-URL-en ikke nås der du klikker (f.eks. Tailscale) |
| `MEALIE_UPDATE_METHOD` | `update_method` | `PUT` | `PUT` eller `PATCH` i steg 2 |

## Kjøring med Docker (nettsiden)

Fra repo-rota:

```bash
docker compose up -d
```

Siden svarer på `http://127.0.0.1:8090`. Sett `MEALIE_BASE_URL` i
`compose.yaml` til adressen til din Mealie (i container peker
`localhost` på containeren selv), og se kommentarene der for binding
til LAN-/Tailscale-adresse. Bruker du internt container-navn i samme
Docker-nettverk (f.eks. på Unraid), sett også `MEALIE_PUBLIC_URL` til
en adresse nettleseren din når, ellers virker ikke lenken til
oppskriften etter import. Et ferdigbygd image publiseres til GitHub
Container Registry ved push til `main` og ved versjonstagger
(`ghcr.io/freddievegas/norsk-mealie-konverter:latest`); lås gjerne
til en fast versjon, f.eks. `:0.1.0`, i stedet for bevegelig
`:latest`.

## Tester

```bash
python3 -m unittest discover -s tests -v
```

Kun stdlib `unittest`. Mealie testes mot en lokal mock-server på
127.0.0.1 (slug som streng/objekt, rollback ved feilet oppdatering,
HTTP 200 med ugyldig JSON, token-lekkasje), og `web/app.py` sine
POST-valideringer testes lokalt. Ingen ekte Mealie-server røres.

## Forbehold

- Parseren er heuristisk (regex), ikke en språkmodell. Den flagger det den er
  usikker på, men les alltid gjennom flaggene før du stoler på resultatet.
  Ordlista er begrenset: ukjente engelske ord beholdes uoversatt.
- Mealie-integrasjonen er testet mot lokal mock **og verifisert med en
  skarp opplasting mot en ekte Mealie** (versjon:
  `v3.33.0`): `PUT` i steg 2, slug i POST-svaret,
  gruppe-stien `/g/{gruppe}/r/{slug}` og ingredienser som
  `{"note": …}` virker. Merk at ingrediensene da havner som ren
  tekst i Mealie («Som skrevet»), så porsjonsskalering og
  sammenslåing i handlelista ikke skjer automatisk. Strukturerte
  ingredienser (ev. parset via
  `/api/parser/ingredients`) er fortsatt ikke prøvd, og `PATCH` er kun
  mock-testet.
- Den innebygde `--serve`-websiden binder kun til `127.0.0.1` og har ingen
  innlogging; ikke eksponer den mot nettet. Den fulle nettsiden i `web/`
  er den som kjører på LAN/Tailscale.

## Filer

- `oppskrift.py` — hele verktøyet (CLI + innebygd webside + felles Mealie-logikk).
- `web/app.py` — nettsiden (hovedsiden, den Docker kjører).
- `web/README.md` — oppsett og drift av nettsiden.
- `.github/workflows/` — tester og Docker-bygg til GHCR.
- `Dockerfile` og `compose.yaml` — containerkjøring fra repo-rota.
- `LICENSE` — AGPL-3.0-or-later.
- `tests/test_oppskrift.py` — tester (stdlib unittest, lokal mock-Mealie).
- `eksempel-rotete.txt` — rotete norsk eksempelinndata (pizza).
- `eksempel-ryddig.txt` — ryddig output, generert ved å kjøre verktøyet.
- `eksempel.jsonld` — generert JSON-LD for det norske eksempelet.
- `eksempel-engelsk.txt` — rotete engelsk videobeskrivelse (cookies, med
  emojis/hashtags/lenke/promo-prat).
- `eksempel-engelsk-ryddig.txt` — norsk output, generert ved å kjøre verktøyet.
- `eksempel-engelsk.jsonld` — generert JSON-LD for det engelske eksempelet.
- `eksempel-mealie-dry-run.json` — Mealie-payload for eksempelet (dry-run).
- `mealie_config.example.json` — config-mal uten ekte nøkkel.

## Bidra

Feil og forslag er velkomne som issues på GitHub. Ordlisteforbedringer
er spesielt nyttige: meld gjerne inn engelsk ord/frase, foreslått norsk
oversettelse og et eksempel på setningen den sto i. Legg ved
skjermbilder bare hvis de er beskåret uten brukernavn, avatar og lokal
IP — og aldri med API-token synlig.

## Lisens

**AGPL-3.0-or-later** — se `LICENSE`. I korte trekk: programmet er
åpen kildekode og gratis for alle. Du kan bruke det, endre det og dele
det videre, men forbedringer og videreutviklinger må deles tilbake
under samme lisens — også hvis du kjører en endret versjon som en
nettverkstjeneste for andre. Det er ikke et forbud mot kommersiell
bruk; det er et krav om at koden forblir åpen.
