#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2027 FreddieVegas
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Norsk Mealie-konverter. Liten lokal nettside, kun Python stdlib.

Lim inn rotete oppskriftstekst (engelsk/norsk, fra sosiale medier),
få ryddet norsk versjon med norske enheter, rediger, og kopier
Mealie-JSON / JSON-LD / ryddig tekst eller send direkte til Mealie
med API-token.

Kjører kun på LAN/Tailscale. Token lagres aldri på serveren; det
sendes med per forespørsel og kan huskes i nettleseren på enheten.
Token forekommer aldri i feilmeldinger eller logger.

Konvertering og Mealie-kall gjenbrukes fra ../oppskrift.py (i Docker
kopieres oppskrift.py inn ved siden av app.py, se compose.yaml), så
CLI og nettside ikke glir fra hverandre.

Miljøvariabler:
  MEALIE_BASE_URL       Mealie-adresse (standard http://localhost:9925)
  MEALIE_PUBLIC_URL     valgfri visnings-URL i lenken etter import
                        (nyttig over Tailscale hvis LAN-IP-en ikke nås)
  MEALIE_GROUP          gruppe i visningslenken /g/{gruppe}/r/{slug}
                        (standard home)
  MEALIE_UPDATE_METHOD  PUT (standard) eller PATCH — sjekk Mealies /docs
  PORT                  port (standard 8090)
"""
import base64
import binascii
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Importvei: lokalt ligger oppskrift.py i mappa over web/; i Docker
# ligger den ved siden av app.py. Begge legges på sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from oppskrift import (  # noqa: E402
    BILDE_MAKS_BYTES, MealieError, mealie_send_recipe, mealie_set_image,
    parse_recipe,
)

MEALIE_BASE = os.environ.get(
    "MEALIE_BASE_URL", "http://localhost:9925").strip().rstrip("/")
MEALIE_PUBLIC_URL = os.environ.get("MEALIE_PUBLIC_URL", "").strip().rstrip("/")
MEALIE_GROUP = os.environ.get("MEALIE_GROUP", "home").strip() or "home"
MEALIE_UPDATE_METHOD = os.environ.get(
    "MEALIE_UPDATE_METHOD", "PUT").strip().upper() or "PUT"
PORT = int(os.environ.get("PORT", "8090"))
MAX_BODY = 200_000
# Send til Mealie kan inneholde et bilde som base64; resten er tekst.
MAX_BODY_BILDE = 12_000_000

PAGE = r"""<!DOCTYPE html>
<html lang="no">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Norsk Mealie-konverter</title>
<style>
:root{--bg:#1d1712;--panel:#2a211a;--panel2:#33281f;--text:#f0e6da;--muted:#c4b096;
--accent:#e0a458;--green:#9dbb6a;--red:#d97b6c;--border:#4a382a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.55}
main{max-width:52em;margin:0 auto;padding:1.2em 1em 3em}
h1,h2{font-family:"JetBrainsMono","JetBrains Mono",ui-monospace,monospace;color:var(--accent)}
h1{font-size:1.5em;margin:.2em 0}
h2{font-size:1.1em;margin:1.4em 0 .5em}
p.lead{color:var(--muted);margin-top:0}
section{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:1em;margin-top:1em}
label{display:block;font-weight:600;margin:.8em 0 .3em}
textarea,input[type=text],input[type=password],input[type=url],select{width:100%;background:var(--panel2);
color:var(--text);border:1px solid var(--border);border-radius:8px;padding:.7em;
font:inherit;font-size:1em}
textarea{min-height:9em;resize:vertical}
button{background:var(--accent);color:#241a10;border:0;border-radius:8px;
padding:.7em 1.2em;font:inherit;font-weight:700;cursor:pointer;margin:.6em .4em 0 0}
button.secondary{background:var(--panel2);color:var(--text);border:1px solid var(--border)}
button:disabled{opacity:.5;cursor:wait}
.row{display:flex;flex-wrap:wrap;gap:.5em}
.row>div{flex:1 1 10em}
.meta{color:var(--muted);font-size:.95em}
.flags{background:#3a2a1c;border:1px solid var(--accent);border-radius:8px;padding:.6em 1em}
.flags li{margin:.25em 0}
#status{margin-top:1em;padding:.8em 1em;border-radius:8px;display:none}
#status.ok{display:block;background:#2c3a22;border:1px solid var(--green)}
#status.feil{display:block;background:#40251f;border:1px solid var(--red)}
#status a{color:var(--accent)}
.hidden{display:none}
small{color:var(--muted)}
code{background:var(--panel2);padding:.1em .35em;border-radius:4px}
#bildeForhandsvis{max-width:100%;max-height:16em;border-radius:8px;
border:1px solid var(--border);margin-top:.6em}
input[type=file]{margin-top:.4em;color:var(--muted)}
</style>
</head>
<body>
<main>
<h1>Norsk Mealie-konverter</h1>
<p class="lead">Rydd, oversett og konverter oppskrifter til Mealie.</p>
<p class="lead">Lim inn en rotete oppskrift – engelsk eller norsk, gjerne rett fra
sosiale medier. Siden rydder, konverterer til norske enheter
(cups, oz og °F blir dl, gram og °C) og gjør den klar for Mealie.
Ingenting gjettes stille: usikre ting flagges.</p>
<button id="nyOppskriftTopp" class="secondary">Legg inn ny oppskrift</button>

<section>
<label for="tekst">Oppskriftstekst</label>
<textarea id="tekst" rows="14" placeholder="Lim inn oppskriften her …"></textarea>
<div class="row">
<div><label for="tittelOverstyr">Tittel (valgfri overstyring)</label>
<input type="text" id="tittelOverstyr" placeholder="La stå tom for å bruke tittelen i teksten"></div>
<div><label for="spraak">Språk i teksten</label>
<select id="spraak">
<option value="auto">Automatisk</option>
<option value="no">Norsk</option>
<option value="en">Engelsk</option>
</select></div>
</div>
<button id="konverter">Rydd og konverter</button>
<button id="eksempel" class="secondary">Last inn eksempel</button>
</section>

<section id="resultat" class="hidden">
<h2>Resultat – sjekk og rediger før import</h2>
<p class="meta" id="meta"></p>
<div id="flaggBoks"></div>
<label for="tittel">Tittel</label>
<input type="text" id="tittel">
<label for="beskrivelse">Beskrivelse</label>
<textarea id="beskrivelse" rows="2"></textarea>
<div class="row">
<div><label for="porsjoner">Porsjoner / gir</label><input type="text" id="porsjoner"></div>
<div><label for="tid">Total tid</label><input type="text" id="tid"></div>
<div><label for="temp">Temperatur</label><input type="text" id="temp"></div>
</div>
<div class="row">
<div><label for="forberedelse">Forberedelse</label><input type="text" id="forberedelse"></div>
<div><label for="steketid">Steke-/koketid</label><input type="text" id="steketid"></div>
</div>
<label for="ingredienser">Ingredienser (én per linje)</label>
<textarea id="ingredienser" rows="10"></textarea>
<label for="steg">Fremgangsmåte (ett steg per linje)</label>
<textarea id="steg" rows="8"></textarea>
<label for="bildeUrl">Bilde av retten (valgfritt)</label>
<input type="url" id="bildeUrl" placeholder="Lim inn bilde-URL, så henter Mealie bildet selv …">
<input type="file" id="bildeFil" accept="image/jpeg,image/png,image/webp,image/gif">
<p><small>… eller velg et bilde fra enheten (maks 8 MB). Velger du fil,
brukes den i stedet for URL-en. Bildet sendes til Mealie etter selve
oppskriften; feiler bildet, beholdes oppskriften og du får beskjed.</small></p>
<img id="bildeForhandsvis" class="hidden" alt="Forhåndsvisning av valgt bilde">
<div>
<button id="kopierJson" class="secondary">Kopier Mealie-JSON</button>
<button id="kopierJsonLd" class="secondary">Kopier JSON-LD</button>
<button id="kopierTekst" class="secondary">Kopier ryddig tekst</button>
<button id="lastNed" class="secondary">Last ned JSON</button>
</div>
</section>

<section id="mealieBoks" class="hidden">
<h2>Send til Mealie</h2>
<p><small>Direkte import krever et API-token fra Mealie:
åpne Mealie, gå til profilen din → <em>API Tokens</em> → lag et token og lim det inn her.
Tokenet lagres ikke på serveren. Velger du «husk», lagres det kun i nettleseren
på denne enheten. Uten token kan du kopiere JSON-en over og importere manuelt.</small></p>
<label for="token">Mealie API-token</label>
<input type="password" id="token" autocomplete="off" placeholder="Lim inn token (valgfritt)">
<label style="font-weight:400"><input type="checkbox" id="huskToken"> Husk tokenet i denne nettleseren</label>
<br>
<button id="sendMealie">Send til Mealie</button>
</section>

<div id="status" role="status"></div>
<button id="nyOppskriftBunn" class="secondary">Legg inn ny oppskrift</button>
</main>
<script>
const $=id=>document.getElementById(id);
const EKSEMPEL=`BEST CHOCOLATE CHIP COOKIES EVER!!
Follow me for more recipes
Serves: 24
Prep time: 15 minutes
Cook time: 10 minutes

INGREDIENTS:
2 cups all-purpose flour
1 tsp baking soda
8 oz butter, softened
3/4 cup packed brown sugar
1 large egg
1 1/2 cups chocolate chips

INSTRUCTIONS:
1. Preheat the oven to 350°F and line a baking sheet with parchment paper.
2. Beat the butter with the brown sugar until creamy, about 2 minutes.
3. Fold in the chocolate chips.
4. Bake for 10-12 minutes until golden.`;

// Status bygges med textContent (aldri rå HTML med servertekst), så
// HTML i en feilmelding fra Mealie/proxy ikke kan bli XSS. Lenker lages
// med createElement og bare for http/https-URL-er.
function status(msg,ok,url){
  const s=$("status");s.className=ok?"ok":"feil";s.textContent="";
  s.appendChild(document.createTextNode(msg));
  if(url&&/^https?:\/\//i.test(url)){
    s.appendChild(document.createTextNode(" "));
    const a=document.createElement("a");
    a.href=url;a.target="_blank";a.rel="noopener";a.textContent=url;
    s.appendChild(a);
  }
  s.scrollIntoView({behavior:"smooth",block:"nearest"});
}
function ryddStatus(){$("status").className="";$("status").textContent="";}

function visFlagg(flagg){
  const boks=$("flaggBoks");boks.textContent="";
  if(!flagg||!flagg.length)return;
  const div=document.createElement("div");div.className="flags";
  const strong=document.createElement("strong");
  strong.textContent="Sjekk disse (ingenting er gjettet stille):";
  div.appendChild(strong);
  const ul=document.createElement("ul");
  flagg.forEach(f=>{
    const li=document.createElement("li");li.textContent=f;ul.appendChild(li);
  });
  div.appendChild(ul);boks.appendChild(div);
}

$("eksempel").onclick=()=>{$("tekst").value=EKSEMPEL;ryddStatus();};

// Start på scratch: tøm alt unntatt token/husk-valget.
let bildeFilData=null;
function nyOppskrift(){
  ["tekst","tittelOverstyr","tittel","beskrivelse","porsjoner","tid",
   "forberedelse","steketid","temp","ingredienser","steg","bildeUrl"]
   .forEach(id=>{$(id).value="";});
  $("spraak").value="auto";
  $("bildeFil").value="";bildeFilData=null;
  $("bildeForhandsvis").classList.add("hidden");
  $("bildeForhandsvis").removeAttribute("src");
  $("meta").textContent="";visFlagg([]);
  $("resultat").classList.add("hidden");
  $("mealieBoks").classList.add("hidden");
  ryddStatus();
  window.scrollTo({top:0,behavior:"smooth"});
  $("tekst").focus();
}
$("nyOppskriftTopp").onclick=nyOppskrift;
$("nyOppskriftBunn").onclick=nyOppskrift;

function visBilde(src){
  const img=$("bildeForhandsvis");
  if(src){img.src=src;img.classList.remove("hidden");}
  else{img.classList.add("hidden");img.removeAttribute("src");}
}
$("bildeUrl").addEventListener("input",()=>{
  if(bildeFilData)return;
  const url=$("bildeUrl").value.trim();
  visBilde(/^https?:\/\//i.test(url)?url:null);
});
$("bildeFil").addEventListener("change",()=>{
  const fil=$("bildeFil").files[0];
  bildeFilData=null;
  if(!fil){visBilde(null);return;}
  if(fil.size>8_000_000){status("Bildet er for stort (maks 8 MB).",false);
    $("bildeFil").value="";return;}
  const leser=new FileReader();
  leser.onload=()=>{
    const dataUrl=String(leser.result);
    const ext=(fil.name.split(".").pop()||"").toLowerCase()
      || (fil.type.split("/").pop()||"").replace("jpeg","jpg");
    bildeFilData={base64:dataUrl.split(",")[1]||"",extension:ext};
    visBilde(dataUrl);
  };
  leser.readAsDataURL(fil);
});

$("konverter").onclick=async()=>{
  const tekst=$("tekst").value.trim();
  if(!tekst){status("Lim inn en oppskrift først.",false);return;}
  $("konverter").disabled=true;ryddStatus();
  try{
    const r=await fetch("/api/konverter",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({tekst,tittel:$("tittelOverstyr").value.trim(),
        lang:$("spraak").value})});
    const d=await r.json();
    if(!r.ok)throw new Error(d.feil||"Noe gikk galt.");
    $("tittel").value=d.tittel||"";
    $("beskrivelse").value=d.beskrivelse||"";
    $("porsjoner").value=d.porsjoner||"";
    $("tid").value=d.tid||"";
    $("forberedelse").value=d.forberedelse||"";
    $("steketid").value=d.steketid||"";
    $("temp").value=d.temperatur||"";
    $("ingredienser").value=d.ingredienser.join("\n");
    $("steg").value=d.steg.join("\n");
    $("meta").textContent=[yieldTekst(d.porsjoner),
      d.tid?"Tid: "+d.tid:"",d.temperatur?"Temperatur: "+d.temperatur:""]
      .filter(Boolean).join(" · ");
    visFlagg(d.flagg);
    $("resultat").classList.remove("hidden");
    $("mealieBoks").classList.remove("hidden");
    $("resultat").scrollIntoView({behavior:"smooth"});
  }catch(e){status("Feil: "+e.message,false);}
  finally{$("konverter").disabled=false;}
};

function redigert(){
  return {tittel:$("tittel").value.trim(),beskrivelse:$("beskrivelse").value.trim(),
    porsjoner:$("porsjoner").value.trim(),tid:$("tid").value.trim(),
    forberedelse:$("forberedelse").value.trim(),
    steketid:$("steketid").value.trim(),
    temperatur:$("temp").value.trim(),
    bildeUrl:$("bildeUrl").value.trim(),
    ingredienser:$("ingredienser").value.split("\n").map(s=>s.trim()).filter(Boolean),
    steg:$("steg").value.split("\n").map(s=>s.trim()).filter(Boolean)};
}
// "4" -> "4 porsjoner" og "4–6" -> "4–6 porsjoner", men
// "4–6 porsjoner"/"2 dusin kjeks"/"2 brød" beholdes som de er
// (ingen dobbel "porsjoner", ingenting kuttes).
function yieldTekst(p){
  p=String(p==null?"":p).trim();
  if(!p)return "";
  return /^\d+(?:\s*[-–—]\s*\d+)?$/.test(p)?p+" porsjoner":p;
}
function mealieJson(){
  const r=redigert();
  return {name:r.tittel,description:r.beskrivelse,
    recipeYield:yieldTekst(r.porsjoner),
    totalTime:r.tid,prepTime:r.forberedelse,cookTime:r.steketid,
    recipeIngredient:r.ingredienser.map(n=>({note:n})),
    recipeInstructions:r.steg.map(t=>({title:"",text:t})),
    extras:r.temperatur?{temperatur:r.temperatur}:{}};
}
// "1 t 30 min" / "25 min" / "ca 1 time" -> ISO 8601 ("PT1H30M"), ellers null.
function isoVarighet(tekst){
  let total=0,funnet=false;
  const re=/(\d+(?:[.,]\d+)?)(?:\s*[-–]\s*(\d+(?:[.,]\d+)?))?\s*(timer|time|hours?|hrs?|t|minutter|minutt|minutes?|mins?|min)\b/gi;
  let m;
  while((m=re.exec(tekst||""))!==null){
    const v=parseFloat((m[2]||m[1]).replace(",","."));
    total+=/^(t|h)/i.test(m[3])?v*60:v;funnet=true;
  }
  if(!funnet||!total)return null;
  const t=Math.round(total),h=Math.floor(t/60),min=t%60;
  return "PT"+(h?h+"H":"")+(min||!h?min+"M":"");
}
function jsonLd(){
  const r=redigert();
  const doc={"@context":"https://schema.org","@type":"Recipe"};
  if(r.tittel)doc.name=r.tittel;
  if(r.beskrivelse)doc.description=r.beskrivelse;
  if(/^https?:\/\//i.test(r.bildeUrl))doc.image=r.bildeUrl;
  const y=yieldTekst(r.porsjoner);if(y)doc.recipeYield=y;
  const total=isoVarighet(r.tid);if(total)doc.totalTime=total;
  const prep=isoVarighet(r.forberedelse);if(prep)doc.prepTime=prep;
  const cook=isoVarighet(r.steketid);if(cook)doc.cookTime=cook;
  if(r.ingredienser.length)doc.recipeIngredient=r.ingredienser;
  if(r.steg.length)doc.recipeInstructions=
    r.steg.map(t=>({"@type":"HowToStep",text:t}));
  return doc;
}
async function kopier(tekst,hva){
  // navigator.clipboard krever sikker kontekst og feiler ofte over ren
  // HTTP på LAN; da brukes skjult textarea + execCommand som fallback.
  try{
    if(navigator.clipboard&&window.isSecureContext){
      await navigator.clipboard.writeText(tekst);
    }else{
      const ta=document.createElement("textarea");
      ta.value=tekst;ta.style.position="fixed";ta.style.opacity="0";
      document.body.appendChild(ta);ta.focus();ta.select();
      const ok=document.execCommand("copy");
      document.body.removeChild(ta);
      if(!ok)throw new Error("execCommand feilet");
    }
    status(hva+" er kopiert.",true);
  }catch(e){status("Kunne ikke kopiere automatisk – marker teksten manuelt.",false);}
}
$("kopierJson").onclick=()=>kopier(JSON.stringify(mealieJson(),null,2),"Mealie-JSON");
$("kopierJsonLd").onclick=()=>kopier(JSON.stringify(jsonLd(),null,2),"JSON-LD");
$("kopierTekst").onclick=()=>{
  const r=redigert();
  const meta=[yieldTekst(r.porsjoner)?"Porsjoner: "+yieldTekst(r.porsjoner):"",
    r.tid?"Tid: "+r.tid:"",
    r.forberedelse?"Forberedelse: "+r.forberedelse:"",
    r.steketid?"Steke-/koketid: "+r.steketid:"",
    r.temperatur?"Temperatur: "+r.temperatur:""].filter(Boolean).join(" | ");
  kopier([r.tittel,"",r.beskrivelse,meta,"","Ingredienser:",
    ...r.ingredienser.map(i=>"- "+i),"","Fremgangsmåte:",
    ...r.steg.map((s,n)=>(n+1)+". "+s)].filter((l,i,a)=>l!==""||a[i-1]!=="")
    .join("\n"),"Ryddig tekst");};
$("lastNed").onclick=()=>{
  const blob=new Blob([JSON.stringify(mealieJson(),null,2)],{type:"application/json"});
  const a=document.createElement("a");a.href=URL.createObjectURL(blob);
  const navn=(redigert().tittel||"oppskrift").toLowerCase()
    .replace(/[^a-z0-9æøå]+/g,"-").replace(/^-+|-+$/g,"")||"oppskrift";
  a.download=navn+".json";
  a.click();URL.revokeObjectURL(a.href);};

if(localStorage.getItem("mealieToken")){
  $("token").value=localStorage.getItem("mealieToken");$("huskToken").checked=true;}
// Fjern husket token med én gang når avhukingen tas bort.
$("huskToken").addEventListener("change",()=>{
  if(!$("huskToken").checked)localStorage.removeItem("mealieToken");});
$("sendMealie").onclick=async()=>{
  const token=$("token").value.trim();
  if(!token){status("Lim inn Mealie-token først, eller bruk «Kopier Mealie-JSON».",false);return;}
  if(!redigert().tittel){status("Oppskriften trenger en tittel.",false);return;}
  if($("huskToken").checked)localStorage.setItem("mealieToken",token);
  else localStorage.removeItem("mealieToken");
  $("sendMealie").disabled=true;ryddStatus();
  try{
    const r=await fetch("/api/send-mealie",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({oppskrift:mealieJson(),token,
      bildeUrl:redigert().bildeUrl,bildeFil:bildeFilData})});
    const d=await r.json();
    if(!r.ok)throw new Error(d.feil||"Mealie avviste forespørselen.");
    status("Oppskriften er lagt inn i Mealie."+(d.bilde?" "+d.bilde:""),true,d.url);
  }catch(e){status("Feil: "+e.message,false);}
  finally{$("sendMealie").disabled=false;}
};
</script>
</body>
</html>
"""


def recipe_dict(r):
    """Felter frontenden faktisk bruker. JSON-LD bygges i nettleseren fra
    de redigerte feltene, så den alltid stemmer med det brukeren ser."""
    return {
        "tittel": r.title,
        "beskrivelse": r.description,
        # yield_text ("2 dusin") vinner over porsjonstall; tallet sendes
        # som streng så feltet kan redigeres fritt uten dobbel "porsjoner".
        "porsjoner": r.yield_text or (str(r.portions) if r.portions else ""),
        "tid": r.total_time_text,
        "forberedelse": r.prep_time_text,
        "steketid": r.cook_time_text,
        "temperatur": r.temperature,
        "spraak": r.language,
        "ingredienser": [i.as_text() for i in r.ingredients],
        "steg": r.steps,
        "flagg": r.flags,
    }


def mealie_send(oppskrift, token, bilde_url="", bilde_fil=None):
    """Send til Mealie via felles funksjoner i oppskrift.py.

    Returner (slug, visnings-URL, bildemelding). Bildet sendes etter
    oppskriften; feiler det, beholdes oppskriften og meldingen sier
    det ærlig i stedet for rollback. Tokenet eksponeres aldri."""
    slug, url = mealie_send_recipe(
        MEALIE_BASE, token, oppskrift, group=MEALIE_GROUP,
        public_url=MEALIE_PUBLIC_URL or None,
        update_method=MEALIE_UPDATE_METHOD)
    bilde_melding = ""
    if bilde_fil or bilde_url:
        try:
            if bilde_fil:
                mealie_set_image(
                    MEALIE_BASE, token, slug,
                    image_bytes=bilde_fil["bytes"],
                    extension=bilde_fil["extension"])
            else:
                mealie_set_image(MEALIE_BASE, token, slug,
                                 image_url=bilde_url)
            bilde_melding = "Bildet er lagt på oppskriften."
        except MealieError as e:
            bilde_melding = (f"Bildet feilet ({e}) — oppskriften er "
                             "lagret uten bilde.")
    return slug, url, bilde_melding


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Kun metode/sti/status — aldri body eller token.
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/helse":
            self._send(200, {"ok": True, "mealie": MEALIE_BASE})
        else:
            self._send(404, {"feil": "Ikke funnet."})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            return self._send(400, {"feil": "Ugyldig Content-Length."})
        if length < 0:
            return self._send(400, {"feil": "Ugyldig Content-Length."})
        maks = MAX_BODY_BILDE if self.path == "/api/send-mealie" else MAX_BODY
        if length > maks:
            return self._send(413, {"feil": "Teksten er for lang."})
        raw = self.rfile.read(length)
        try:
            tekst_body = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self._send(400, {"feil": "Ugyldig UTF-8 i forespørselen."})
        try:
            data = json.loads(tekst_body or "{}")
        except json.JSONDecodeError:
            return self._send(400, {"feil": "Ugyldig JSON i forespørselen."})
        if not isinstance(data, dict):
            return self._send(400, {"feil": "Forespørselen må være et JSON-objekt."})

        if self.path == "/api/konverter":
            tekst = data.get("tekst", "")
            tittel = data.get("tittel", "")
            lang = data.get("lang", "auto")
            if not isinstance(tekst, str) or not isinstance(tittel, str) \
                    or not isinstance(lang, str):
                return self._send(400, {"feil": "tekst, tittel og lang må være tekst."})
            if lang not in ("auto", "no", "en"):
                return self._send(400, {"feil": "lang må være auto, no eller en."})
            if not tekst.strip():
                return self._send(400, {"feil": "Lim inn en oppskrift først."})
            r = parse_recipe(tekst, lang=lang)
            if tittel.strip():
                r.title = tittel.strip()
                r.flags = [f for f in r.flags if f != "Fant ingen tittel."]
            return self._send(200, recipe_dict(r))

        if self.path == "/api/send-mealie":
            token = data.get("token", "")
            oppskrift = data.get("oppskrift")
            if not isinstance(token, str):
                return self._send(400, {"feil": "token må være tekst."})
            if not isinstance(oppskrift, dict):
                return self._send(400, {"feil": "oppskrift må være et JSON-objekt."})
            if "name" in oppskrift and not isinstance(oppskrift["name"], str):
                return self._send(400, {"feil": "oppskrift.name må være tekst."})
            if not token.strip():
                return self._send(400, {"feil": "Mangler Mealie-token."})
            bilde_url = data.get("bildeUrl", "") or ""
            bilde_fil_raw = data.get("bildeFil")
            if not isinstance(bilde_url, str):
                return self._send(400, {"feil": "bildeUrl må være tekst."})
            bilde_fil = None
            if bilde_fil_raw is not None:
                if not isinstance(bilde_fil_raw, dict) \
                        or not isinstance(bilde_fil_raw.get("base64"), str) \
                        or not isinstance(bilde_fil_raw.get("extension"), str):
                    return self._send(400, {
                        "feil": "bildeFil må ha base64 og extension som tekst."})
                try:
                    bilde_bytes = base64.b64decode(
                        bilde_fil_raw["base64"], validate=True)
                except (binascii.Error, ValueError):
                    return self._send(400, {"feil": "Ugyldig bilde (base64)."})
                if len(bilde_bytes) > BILDE_MAKS_BYTES:
                    return self._send(413, {"feil": "Bildet er for stort (maks 8 MB)."})
                bilde_fil = {"bytes": bilde_bytes,
                             "extension": bilde_fil_raw["extension"]}
            try:
                slug, url, bilde = mealie_send(
                    oppskrift, token.strip(), bilde_url=bilde_url.strip(),
                    bilde_fil=bilde_fil)
            except MealieError as e:
                # Meldingen er allerede lesbar og uten token.
                return self._send(502, {"feil": str(e)})
            return self._send(200, {"slug": slug, "url": url, "bilde": bilde})

        return self._send(404, {"feil": "Ikke funnet."})


if __name__ == "__main__":
    print(f"Norsk Mealie-konverter på port {PORT}, Mealie: {MEALIE_BASE}",
          flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
