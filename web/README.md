# Norsk Mealie-konverter (nettside)

*Rydd, oversett og konverter oppskrifter til Mealie.*

Lokal nettside: lim inn rotete oppskriftstekst (engelsk/norsk, fra
sosiale medier), få ryddet norsk versjon med norske enheter, rediger,
og kopier Mealie-JSON, JSON-LD eller ryddig tekst — eller send direkte
til Mealie med API-token.

- Kun LAN/Tailscale, ikke eksponert mot internett. Siden har ingen
  innlogging.
- Token lagres aldri på serveren; det sendes per forespørsel og kan
  huskes i nettleseren på enheten. Tar du bort avhukingen på «Husk
  tokenet», slettes det fra nettleseren med én gang. Tokenet
  forekommer aldri i feilmeldinger eller logger.
- Konverteringslogikken og Mealie-kallene gjenbrukes fra
  `../oppskrift.py` (i Docker-imaget kopieres begge inn i `/app`, se
  `Dockerfile` i repo-rota), så CLI og nettside ikke glir fra
  hverandre.
- Språk kan velges (automatisk/norsk/engelsk); engelsk ordliste
  kjøres bare på engelsk tekst. Oversettelsen er en enkel,
  deterministisk ordliste, ikke KI — usikre ting flagges i stedet for
  å gjettes.
- Alle felter er redigerbare før import, inkludert forberedelse og
  steke-/koketid. «Kopier JSON-LD» bygges fra de redigerte feltene.
  Kopiering har fallback for ren HTTP på LAN (der
  `navigator.clipboard` ofte feiler).
- Bilde av retten: lim inn bilde-URL (Mealie henter den selv) eller
  velg en bildefil fra enheten (maks 8 MB, fil vinner over URL), med
  forhåndsvisning. Bildet sendes etter oppskriften; feiler det,
  beholdes oppskriften og siden sier det.
- «Legg inn ny oppskrift» øverst og nederst tømmer alt (unntatt
  husket token) så neste oppskrift starter på scratch.
- Servertekst vises alltid som tekst, aldri som HTML (ingen XSS fra
  feilmeldinger eller URL-er fra Mealie/proxy).

## Kjøring

Fra repo-rota med Docker:

```sh
docker compose up -d
```

Siden svarer da på `http://127.0.0.1:8090`. Se kommentarene i
`compose.yaml` i repo-rota for binding til LAN-/Tailscale-adresse og
miljøvariabler. Uten Docker:

```sh
python3 web/app.py
```

## Miljøvariabler

| Variabel | Standard | Betydning |
|---|---|---|
| `PORT` | `8090` | Port siden lytter på |
| `MEALIE_BASE_URL` | `http://localhost:9925` | Mealie-adresse API-et kalles på (sett den til din Mealie; i container peker localhost på containeren selv) |
| `MEALIE_PUBLIC_URL` | — | Visnings-URL i lenken etter import, hvis base-URL-en ikke nås der du klikker (f.eks. over Tailscale) |
| `MEALIE_GROUP` | `home` | Gruppe i visningslenken `/g/{gruppe}/r/{slug}` |
| `MEALIE_UPDATE_METHOD` | `PUT` | `PUT` eller `PATCH` ved oppdatering av oppskriften |

Eksempler står kommentert i `compose.yaml` i repo-rota.

## Mealie-token og import

Mealie → profilen din → API Tokens → lag token. Lim inn på siden.
Uten token: bruk «Kopier Mealie-JSON» og importer manuelt.

Import er to steg (samme felles funksjon som CLI-en): `POST
/api/recipes` med navn gir en slug, deretter `PUT`/`PATCH
/api/recipes/{slug}` med hele oppskriften. Feiler steg 2, forsøkes
rollback med `DELETE` så det ikke blir liggende en tom oppskrift.
Bilde settes etterpå via `POST` (URL) eller `PUT` (fil) til
`/api/recipes/{slug}/image`.

**Status:** integrasjonen er mock-testet og verifisert med en skarp
import mot en ekte Mealie (versjon: `v3.33.0`):
`PUT`, slug-format, gruppe-sti og `{"note": …}`-ingredienser virker.
`PATCH` og strukturerte ingredienser (ev. via
`/api/parser/ingredients`) er ikke prøvd mot ekte Mealie.

## Lisens

AGPL-3.0-or-later, se `LICENSE` i repo-rota og lisensseksjonen i
hoved-`README.md`.
