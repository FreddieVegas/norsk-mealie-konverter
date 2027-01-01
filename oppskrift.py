#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2027 FreddieVegas
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lite lokalt oppskriftsverktøy. Kun Python stdlib.

Hovedbruk: lim inn en oppskrift fra en video på sosiale medier eller en
engelsk oppskrift, og få den på norsk med norske enheter. Rotete tekst
(emojis, hashtags, lenker, prat) ryddes og flagges. Norske oppskrifter
normaliseres som før. Gir strukturert resultat, schema.org/Recipe
JSON-LD med validering, og Mealie-payload (dry-run).

Språk: engelsk ordliste kjøres bare på engelsk tekst. Språket gjettes
fra teksten (``--lang auto``, standard) eller tvinges med ``--lang no``
/ ``--lang en``. Usikre ting flagges, de gjettes aldri stille.

Mengdeformat (én regel): volum/vekt (dl, l, ml, cl, g, kg) skrives med
norsk desimalkomma (``1,5 dl`` forblir ``1,5 dl``); skjeer og antall
(ss, ts, stk, fedd, skive …) skrives som enkle brøker (``1/2 ts``).

Bruk:
  python3 oppskrift.py eksempel-rotete.txt
  python3 oppskrift.py eksempel-engelsk.txt --lang en
  python3 oppskrift.py eksempel-rotete.txt --format jsonld
  python3 oppskrift.py eksempel-rotete.txt --mealie-dry-run
  cat rotete.txt | python3 oppskrift.py -
  python3 oppskrift.py --serve 8765
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.error
import uuid
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote

MEALIE_BASE_DEFAULT = "http://localhost:9925"
MEALIE_GROUP_DEFAULT = "home"
# PUT er standard inntil Mealies /docs er sjekket; PATCH kan velges med
# MEALIE_UPDATE_METHOD / "update_method" i config.json.
MEALIE_UPDATE_METHOD_DEFAULT = "PUT"
MAX_BODY = 200_000

UNICODE_FRACTIONS = {
    "½": (1, 2), "¼": (1, 4), "¾": (3, 4), "⅓": (1, 3), "⅔": (2, 3),
    "⅛": (1, 8), "⅜": (3, 8), "⅝": (5, 8), "⅞": (7, 8),
}

# Normaliserte enheter. Nøkkel = variant i teksten, verdi = kanonisk form.
UNIT_MAP = {
    "ss": "ss", "spsk": "ss", "spiseskje": "ss", "spiseskjeer": "ss",
    "msk": "ss", "matskje": "ss", "matskjeer": "ss",
    "ts": "ts", "tsk": "ts", "teskje": "ts", "teskjeer": "ts",
    "dl": "dl", "desiliter": "dl",
    "l": "l", "liter": "l",
    "ml": "ml", "milliliter": "ml",
    "cl": "cl", "centiliter": "cl",
    "g": "g", "gram": "g",
    "kg": "kg", "kilo": "kg", "kilogram": "kg",
    "stk": "stk", "stykk": "stk", "stykker": "stk",
    "fedd": "fedd", "skive": "skive", "skiver": "skiver",
}
# Kjente, men upresise "enheter": beholdes, men flagges i stedet for å gjette.
VAGUE_UNITS = {
    "kopp", "kopper", "neve", "neven", "klype", "klyper", "pakke", "pakker",
    "boks", "bokser", "glass", "pose", "poser", "bunt", "bunter",
    "dråpe", "dråper", "sprut", "klatt", "dæsj",
}
# Enheter som skrives med desimalkomma (volum/vekt). Resten (skjeer/antall)
# skrives som enkle brøker. Se modul-docstring.
DECIMAL_UNITS = {"dl", "l", "ml", "cl", "g", "kg"}
# Grov øvre grense før en mengde regnes som mistenkelig (flagges, ikke rettes).
SUSPICIOUS_MAX = {"dl": 50, "l": 20, "ml": 5000, "g": 5000, "kg": 10,
                  "ss": 30, "ts": 30}

# Engelske enheter -> norske. Konvertering med fornuftige avrundinger:
# cup = 2,37 dl, oz = 28,35 g (nærmeste 5 g), lb = 454 g,
# fl oz = 29,57 ml, pint = 4,73 dl, quart = 9,46 dl,
# stick (smør) = 113 g. tbsp/tsp er 1:1 til ss/ts.
# dl-avrunding: nærmeste 0,05 dl under 2 dl (små cup-mål, f.eks.
# 1/4 cup ≈ 0,59 dl -> 0,6 dl i stedet for 0,5 dl), ellers 0,25 dl.
# fl oz under 100 ml blir ml (nærmeste 5 ml), fra 100 ml blir det dl —
# slik er resultatet monotont: mer inn gir aldri mindre ut.
EN_UNITS = {
    "cup", "cups", "tbsp", "tbs", "tablespoon", "tablespoons",
    "tsp", "teaspoon", "teaspoons", "oz", "ounce", "ounces",
    "lb", "lbs", "pound", "pounds", "floz", "pint", "pints",
    "quart", "quarts", "pinch", "pinches", "stick", "sticks",
    "clove", "cloves", "can", "cans", "slice", "slices",
}

# Enkel ordliste for vanlige ingredienser/ord (lengste fraser først).
# Dette er ikke full oversettelse — ukjente engelske ord beholdes.
# Kjøres bare på engelsk tekst (se detect_language / --lang).
NAME_TRANSLATIONS = [
    ("all-purpose flour", "hvetemel"), ("plain flour", "hvetemel"),
    ("self-raising flour", "selvhevende mel"), ("whole wheat flour", "fullkornsmel"),
    ("brown sugar", "brunt sukker"), ("granulated sugar", "sukker"),
    ("powdered sugar", "melis"), ("icing sugar", "melis"),
    ("baking powder", "bakepulver"), ("baking soda", "natron"),
    ("vanilla extract", "vaniljeekstrakt"), ("chocolate chips", "sjokoladebiter"),
    ("cocoa powder", "kakao"), ("olive oil", "olivenolje"),
    ("vegetable oil", "nøytral olje"), ("coconut oil", "kokosolje"),
    ("heavy cream", "kremfløte"), ("sour cream", "rømme"),
    ("cream cheese", "kremost"), ("ground beef", "kjøttdeig"),
    ("chicken breast", "kyllingfilet"),
    ("flaky sea salt", "flaksalt"), ("flaky salt", "flaksalt"),
    ("sea salt flakes", "flaksalt"), ("sea salt", "havsalt"),
    ("black pepper", "svart pepper"), ("bell pepper", "paprika"),
    ("spring onions", "vårløk"), ("green onions", "vårløk"),
    ("flour", "hvetemel"), ("sugar", "sukker"), ("butter", "smør"),
    ("eggs", "egg"), ("egg", "egg"), ("milk", "melk"), ("water", "vann"),
    ("cream", "fløte"), ("cheese", "ost"), ("chicken", "kylling"),
    ("beef", "storfe"), ("pork", "svin"), ("onions", "løk"), ("onion", "løk"),
    ("garlic", "hvitløk"), ("tomatoes", "tomater"), ("tomato", "tomat"),
    ("potatoes", "poteter"), ("potato", "potet"), ("carrots", "gulrøtter"),
    ("carrot", "gulrot"), ("lemon", "sitron"), ("lime", "lime"),
    ("honey", "honning"), ("yeast", "gjær"), ("cinnamon", "kanel"),
    ("nutmeg", "muskat"), ("ginger", "ingefær"), ("parsley", "persille"),
    ("basil", "basilikum"), ("oregano", "oregano"), ("rice", "ris"),
    ("pasta", "pasta"), ("oats", "havregryn"), ("almonds", "mandler"),
    ("walnuts", "valnøtter"), ("peanuts", "peanøtter"), ("chocolate", "sjokolade"),
    ("vanilla", "vanilje"), ("salt", "salt"), ("pepper", "pepper"),
    ("softened", "romtemperert"), ("melted", "smeltet"), ("chopped", "hakket"),
    ("finely chopped", "finhakket"), ("minced", "finhakket"),
    ("grated", "revet"), ("peeled", "skrelt"), ("diced", "i terninger"),
    ("sliced", "i skiver"), ("large", "stor"), ("small", "liten"),
    ("fresh", "fersk"), ("dried", "tørket"), ("packed", "godt pakket"),
    ("warm", "lun"), ("cold", "kald"), ("hot", "varm"),
    ("room temperature", "romtemperert"),
    ("elbow macaroni", "makaroni"), ("macaroni", "makaroni"),
    ("breadcrumbs", "brødsmuler"), ("bread crumbs", "brødsmuler"),
    ("cheddar cheese", "cheddarost"), ("to taste", "etter smak"),
]
# Merk: "large egg"/"small egg" står bevisst ikke i lista over. Størrelsen
# beholdes ("stort egg"/"lite egg") og flagges i parse_ingredient i stedet
# for å forsvinne stille.

# Vanlige fraser i fremgangsmåte (lengste først). Kjøres bare på engelsk
# tekst, og aldri på ingrediensnavn.
STEP_PHRASES = [
    ("preheat the oven to", "forvarm ovnen til"),
    ("preheat oven to", "forvarm ovnen til"),
    ("preheat the oven", "forvarm ovnen"), ("preheat oven", "forvarm ovnen"),
    ("line a baking sheet with parchment paper", "kle en stekeplate med bakepapir"),
    ("line a baking tray with parchment paper", "kle en stekeplate med bakepapir"),
    ("line a baking pan with parchment paper", "kle en stekeform med bakepapir"),
    ("line a pan with parchment paper", "kle en form med bakepapir"),
    ("lined with parchment paper", "med bakepapir"),
    ("in a large bowl", "i en stor bolle"), ("in a bowl", "i en bolle"),
    ("in a separate bowl", "i en egen bolle"),
    ("a baking sheet", "en stekeplate"), ("a baking tray", "en stekeplate"),
    ("a baking pan", "en stekeform"),
    ("baking pan", "stekeform"), ("baking sheet", "stekeplate"),
    ("baking tray", "stekeplate"),
    ("until golden brown", "til det er gyllenbrunt"),
    ("until golden", "til det er gyllent"),
    ("until creamy", "til det er kremete"),
    ("until smooth", "til det er glatt"),
    ("until combined", "til alt er blandet"),
    ("until almost tender", "til den er nesten mør"),
    ("until tender", "til den er mør"),
    ("until melted", "til det er smeltet"),
    ("in salted water", "i saltet vann"), ("salted water", "saltet vann"),
    ("in a large saucepan", "i en stor kjele"),
    ("large saucepan", "stor kjele"), ("saucepan", "kjele"),
    ("grease a", "smør en"), ("grease", "smør"),
    ("whisk in", "visp inn"), ("slowly pour in", "hell sakte i"),
    ("pour in", "hell i"), ("top with", "topp med"),
    ("drain", "hell av vannet"), ("melt", "smelt"),
    ("slowly", "sakte"), ("gradually", "litt etter litt"),
    ("drizzled with", "rislet med"), ("drizzle with", "risle med"),
    ("drizzled", "rislet"), ("drizzle", "risle"),
    ("until bubbling", "til det bobler"), ("bubbling", "bobler"),
    ("store leftovers", "oppbevar rester"), ("leftovers", "rester"),
    ("for up to", "i opptil"), ("up to", "opptil"), ("days", "dager"),
    ("at", "ved"),
    ("bake for", "stek i"), ("cook for", "kok/stek i"),
    ("let cool for", "la avkjøle i"), ("chill for", "sett kaldt i"),
    ("rest for", "la hvile i"), ("about", "ca."),
    ("line", "kle"), ("parchment paper", "bakepapir"),
    ("sprinkle with", "strø over"), ("sprinkle", "strø"),
    ("extra crispy edges", "ekstra sprø kanter"), ("in a", "i en"),
    ("let cool", "la avkjøle"), ("let it cool", "la det avkjøle"),
    ("set aside", "sett til side"), ("fold in", "vend inn"),
    ("stir in", "rør inn"), ("mix well", "bland godt"),
    ("mix together", "bland sammen"), ("beat", "pisk"), ("whisk", "visp"),
    ("stir", "rør"), ("mix", "bland"), ("add", "tilsett"),
    ("pour", "hell"), ("bake", "stek"), ("cook", "kok/stek"),
    ("fry", "stek"), ("boil", "kok"), ("simmer", "la småkoke"),
    ("season with", "krydre med"), ("season", "krydre"),
    ("serve", "server"), ("enjoy", "nyt"), ("repeat", "gjenta"),
    ("remove from the oven", "ta ut av ovnen"),
    ("transfer to", "legg over på"), ("place", "legg"), ("put", "legg"),
    ("use a", "bruk en"), ("use", "bruk"), ("cover", "dekk til"),
    ("and then", "og deretter"), ("then", "deretter"),
    ("with", "med"), ("and", "og"), ("the", ""),
    # Merk: nakne ("a", "en") / ("an", "en") står bevisst IKKE her.
    # Ubetinget erstatning ødela «Vitamin A» -> «Vitamin en»,
    # «Grade A eggs» og ga feil kjønn («a glass» -> «en glass»).
    # Flerordsfrasene over («line a baking sheet», «in a bowl»,
    # «in a», «use a» …) dekker de sikre tilfellene.
]

ENGLISH_FLAG = ("Engelsk oppskrift: enheter konvertert til norske og vanlige "
                "ord oversatt med enkel ordliste — kontroller fremgangsmåten, "
                "ukjente engelske ord er beholdt.")

# Tørre varer der cup (volum) ikke bør bli gram uten veiing. Sjekkes mot
# navnet før oversettelse, derfor både engelske og norske ord.
CUP_DRY_RE = re.compile(
    r"\b(flour|sugar|mel|sukker|chocolate chips|sjokoladebiter|oats|"
    r"havregryn|cocoa|kakao|rice|ris|almonds|mandler|walnuts|valnøtter|"
    r"peanuts|peanøtter|nuts|nøtter|breadcrumbs|brødsmuler|"
    r"cornstarch|maisenna|powdered sugar|melis|brown sugar)\b", re.I)

# Salt som egen ingrediens — ikke "saltet smør"/"salted butter".
SALT_RE = re.compile(r"\b(?:havsalt|flaksalt|salt)\b", re.I)

# Ord som kan stå etter «salt» uten at salt blir adjektiv for en annen
# ingrediens («salt og pepper», «salt etter smak»). Står det et annet
# substantiv etter («salt soyasaus», «salt kjøtt»), er salt adjektiv og
# skal ikke gi «mye salt»-alarm.
_SALT_ETTER_ORD = {
    "og", "etter", "smak", "til", "på", "i", "med", "and", "to", "taste",
    "flakes", "flak",
}


def _salt_er_hovedingrediens(name):
    """True for rent salt/havsalt/flaksalt/fint salt o.l., False når
    «salt» bare er adjektiv foran en annen ingrediens."""
    ord_ = re.findall(r"[a-zæøå]+", (name or "").lower())
    for i, w in enumerate(ord_):
        if w in ("havsalt", "flaksalt"):
            return True
        if w == "salt":
            etter = ord_[i + 1:]
            # «sea salt»/«fint salt»: salt sist (eller bare kvalifiserende
            # ord etter) er hovedingrediens. Substantiv etter = adjektiv.
            return all(o in _SALT_ETTER_ORD for o in etter)
    return False


def fmt_dec(value, decimals=2):
    """4.75 -> '4,75', 2.5 -> '2,5', 60 -> '60' (nuller strippes bare
    etter desimalpunktet)."""
    s = f"{value:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def _round_to(value, step):
    return round(value / step) * step


def _round_dl(value):
    """dl-avrunding: 0,05-steg under 2 dl, ellers 0,25-steg (monotont)."""
    return _round_to(value, 0.05 if value < 2 else 0.25)


def format_amount(value, unit=""):
    """Float -> norsk form.

    Volum/vekt (DECIMAL_UNITS) får desimalkomma: 1,5 dl forblir 1,5 dl.
    Skjeer/antall får enkel brøk: 1/2 ts, 1 1/2 ss.
    """
    if value == int(value):
        return str(int(value))
    if unit in DECIMAL_UNITS:
        return fmt_dec(value)
    whole = int(value)
    frac = value - whole
    for den in (2, 3, 4, 8):
        num = round(frac * den)
        if num and abs(frac - num / den) < 0.01:
            return f"{whole} {num}/{den}" if whole else f"{num}/{den}"
    return fmt_dec(value)


def format_duration_text(minutes):
    """90 -> '1 t 30 min', 25 -> '25 min', 120 -> '2 t'."""
    total = int(round(minutes))
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} t {m} min"
    if h:
        return f"{h} t"
    return f"{m} min"


def convert_en_unit(amount, unit):
    """Engelsk mengde+enhet -> (mengdetekst, norsk enhet, tallverdi i ny enhet)."""
    u = unit.lower()
    if u in ("cup", "cups"):
        v = _round_dl(amount * 2.37)
        return fmt_dec(v), "dl", v
    if u in ("tbsp", "tbs", "tablespoon", "tablespoons"):
        return format_amount(amount, "ss"), "ss", amount
    if u in ("tsp", "teaspoon", "teaspoons"):
        return format_amount(amount, "ts"), "ts", amount
    if u in ("oz", "ounce", "ounces", "lb", "lbs", "pound", "pounds", "stick", "sticks"):
        factor = {"oz": 28.35, "ounce": 28.35, "ounces": 28.35,
                  "stick": 113, "sticks": 113}.get(u, 454)
        g = _round_to(amount * factor, 5)
        if g >= 1000:
            return fmt_dec(g / 1000, 3), "kg", g / 1000
        return fmt_dec(g, 0), "g", g
    if u == "floz":
        exact_ml = amount * 29.57
        if exact_ml >= 100:
            v = _round_dl(exact_ml / 100)
            return fmt_dec(v), "dl", v
        v = _round_to(exact_ml, 5)
        return fmt_dec(v, 0), "ml", v
    if u in ("pint", "pints", "quart", "quarts"):
        v = _round_dl(amount * (4.73 if u.startswith("p") else 9.46))
        return fmt_dec(v), "dl", v
    if u in ("pinch", "pinches"):
        enhet = "klype" if amount == 1 else "klyper"
        return format_amount(amount, enhet), enhet, amount
    if u in ("clove", "cloves"):
        return format_amount(amount, "fedd"), "fedd", amount
    if u in ("can", "cans"):
        enhet = "boks" if amount == 1 else "bokser"
        return format_amount(amount, enhet), enhet, amount
    if u in ("slice", "slices"):
        enhet = "skive" if amount == 1 else "skiver"
        return format_amount(amount, enhet), enhet, amount
    return format_amount(amount, u), u, amount


def translate_phrases(text, phrases):
    s = text
    for en, no in sorted(phrases, key=lambda kv: -len(kv[0])):
        s = re.sub(rf"\b{re.escape(en)}\b", no, s, flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip(" ,")


# --- Språkgjenkjenning -------------------------------------------------
# Enkel ordbasert telling. "bake" og "and" er bevisst ikke sterke
# indikatorer: begge er vanlige norske ord (å bake; en and).
_EN_WORDS = {
    "ingredients", "instructions", "directions", "serves", "servings",
    "yield", "preheat", "cups", "cup", "tbsp", "tsp", "tablespoon",
    "tablespoons", "teaspoon", "teaspoons", "ounces", "ounce", "flour",
    "sugar", "butter", "whisk", "mix", "stir", "bowl", "oven", "minutes",
    "the", "with", "until", "add", "pour", "recipe",
}
_NO_WORDS = {
    "ingredienser", "fremgangsmåte", "framgangsmåte", "porsjoner",
    "personer", "steketid", "forberedelsestid", "koketid", "minutter",
    "minutt", "grader", "hvetemel", "sukker", "smør", "bland", "rør",
    "stek", "ovnen", "deigen", "tilsett", "hell", "oppskrift", "tid",
    "temperatur", "lunkent", "revet", "finhakket",
}


def detect_language(text):
    """'en' eller 'no' ut fra indikatorord. Uavgjort/ukjent -> 'no'
    (da kjøres ingen engelsk ordliste på teksten)."""
    words = re.findall(r"[a-zæøå]+", text.lower())
    en = sum(1 for w in words if w in _EN_WORDS)
    no = sum(1 for w in words if w in _NO_WORDS)
    # æ/ø/å i teksten er et sterkt norsk signal, men telles begrenset så
    # en engelsk tekst med ett norsk ord ikke vipper.
    no += min(3, sum(1 for ch in text if ch in "æøåÆØÅ"))
    return "en" if en > no else "no"


def _resolve_lang(text, lang):
    if lang in ("no", "en"):
        return lang
    return detect_language(text)


def clean_noise(line, flags):
    """Fjern lenker/hashtags/emojis fra en linje og flagg at det er gjort."""
    s = re.sub(r"^#{1,6}\s+", "", line)  # markdown-overskrift, ikke hashtag
    if re.search(r"https?://|www\.", s):
        flags.append("Fjernet lenke(r) fra teksten (støy fra videobeskrivelse).")
        s = re.sub(r"https?://\S+|www\.\S+", "", s)
    if "#" in s:
        flags.append("Fjernet hashtag(s) fra teksten (støy fra videobeskrivelse).")
        s = re.sub(r"#\w+", "", s)
    emoji_re = ("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d"
                "\U0001F1E6-\U0001F1FF]")
    if re.search(emoji_re, s):
        flags.append("Fjernet emojis fra teksten (støy fra videobeskrivelse).")
        s = re.sub(emoji_re, "", s)
    return re.sub(r"\s{2,}", " ", s).strip(" -–—|•·")


AMOUNT_RE = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:[.,]\d+)?|[½¼¾⅓⅔⅛⅜⅝⅞])"
INTERVAL_RE = rf"({AMOUNT_RE})(?:\s*[-–—]\s*|\s+til\s+)({AMOUNT_RE})"


def parse_amount(text):
    """'1 1/2' / '1/2' / '½' / '1,5' -> float. '1/0' gir ValueError."""
    text = text.strip()
    if text in UNICODE_FRACTIONS:
        n, d = UNICODE_FRACTIONS[text]
        return n / d
    parts = text.split()
    if len(parts) == 2 and "/" in parts[1]:
        n, d = parts[1].split("/")
        if int(d) == 0:
            raise ValueError(f"Ugyldig brøk med nevner 0: «{text}»")
        return float(parts[0]) + int(n) / int(d)
    if "/" in text:
        n, d = text.split("/")
        if int(d) == 0:
            raise ValueError(f"Ugyldig brøk med nevner 0: «{text}»")
        return int(n) / int(d)
    return float(text.replace(",", "."))


def normalize_text(text, flags, context="tekst", lang="auto", kind="step"):
    """Normaliser enheter, tider, temperatur og brøker i fritekst.

    lang: 'auto'|'no'|'en' — engelsk ordliste kjøres bare ved 'en'.
    kind: 'step' (steg-fraser + ingrediensord), 'ingredient' (bare
    ingrediensord, aldri steg-fraser) eller 'none' (ingen ordliste,
    f.eks. tid/temperatur-metadata).
    """
    resolved = _resolve_lang(text, lang)
    s = text.strip()
    # Upresise engelske angivelser (faktisk engelsk, flagges uansett språkvalg)
    if re.search(r"\bto taste\b", s, re.I):
        flags.append("«to taste» er upresist — oversatt til «etter smak», ikke gjettet mengde.")
        s = re.sub(r"\bto taste\b", "etter smak", s, flags=re.I)
    if re.search(r"\b(?:a\s+)?pinch of\b", s, re.I):
        flags.append("«a pinch of» er upresist — oversatt til «en klype», ikke gjettet mengde.")
        s = re.sub(r"\ba pinch of\b", "en klype", s, flags=re.I)
        s = re.sub(r"\bpinch of\b", "klype", s, flags=re.I)
    # Fahrenheit -> Celsius, rundet til nærmeste 5 (350 °F -> 175 °C).
    # Negative temperaturer håndteres (-10 °F -> -25 °C).
    def f_sub(m):
        c = _round_to((int(m.group(1)) - 32) * 5 / 9, 5)
        return f"{int(c)} °C"
    s = re.sub(r"(-?\d+)\s*(?:°\s*F\b|degrees?\s*(?:F\b|Fahrenheit)|Fahrenheit)",
               f_sub, s, flags=re.I)
    # Formstørrelse: 9x13 inches / 9x13" -> 23 x 33 cm; 9" pan -> 23 cm form.
    # Enkelttommer skrives ", ″ eller in. — men ikke et hermetegn etter et
    # ord (mønsteret krever tall rett før).
    def inch_cm(num):
        return fmt_dec(_round_to(float(num.replace(",", ".")) * 2.54, 0.5))
    # Bindestrek før enheten støttes («9-inch pan», «9x13-inch pan»).
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*[x×]\s*(\d+(?:[.,]\d+)?)\s*[-–]?\s*"
               r"(?:inches|inch|in\.|\"|″)",
               lambda m: f"{inch_cm(m.group(1))} x {inch_cm(m.group(2))} cm",
               s, flags=re.I)
    # Intervall i tommer («9–10 inches») konverteres i begge ender, så
    # det ikke blir «9–25,5 cm» (blanding av tommer og cm).
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*[-–—]\s*(\d+(?:[.,]\d+)?)\s*"
               r"(?:inches|inch|in\.|\"|″)",
               lambda m: f"{inch_cm(m.group(1))}–{inch_cm(m.group(2))} cm",
               s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?)\s*[-–]?\s*(?:inches|inch|in\.|\"|″)",
               lambda m: f"{inch_cm(m.group(1))} cm", s, flags=re.I)
    # Engelske tider: bake for 25 minutes -> ... 25 min
    s = re.sub(r"\bhalf an hour\b", "30 min", s, flags=re.I)
    s = re.sub(r"\ban hour\b", "1 t", s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)\s*(?:seconds?|secs?)\b",
               r"\1 sek", s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)\s*(?:minutes?|mins?)\b",
               r"\1 min", s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)\s*(?:hours?|hrs?)\b",
               r"\1 t", s, flags=re.I)
    # 1½ -> 1 1/2, ½ -> 1/2
    for ch, (n, d) in UNICODE_FRACTIONS.items():
        s = re.sub(rf"(\d){ch}", rf"\1 {n}/{d}", s)
        s = s.replace(ch, f"{n}/{d}")
    # Desimalpunkt -> desimalkomma (1.5 -> 1,5), men ikke i 1.000 e.l. med 3 siffer
    s = re.sub(r"(\d)\.(\d{1,2})(?!\d)", r"\1,\2", s)
    # Intervaller: 20-25 -> 20–25 (ikke for negative tall: krever siffer før -)
    s = re.sub(r"(\d)\s*-\s*(\d)", r"\1–\2", s)
    # Temperatur: 200 grader / 200°C / 200 C / 200 celsius -> 200 °C.
    # Bare ekstreme verdier flagges. Kjøleskap (4 °C), rom-/hevetemperatur
    # (20 °C) og frys (-18 °C) er normale og flagges ikke — en lav
    # temperatur er ikke mistenkelig i seg selv, den er bare ikke en
    # steketemperatur (det skilles i valg av r.temperature, se
    # parse_recipe).
    def temp_sub(m):
        val = int(m.group(1))
        if val > 300 or val < -60:
            flags.append(f"Mistenkelig temperatur i {context}: {val} °C — sjekk tallet.")
        return f"{val} °C"
    s = re.sub(r"(-?\d+)\s*(?:grader(?:\s*celsius)?|°\s*c|celsius|°)(?![a-zæøå])",
               temp_sub, s, flags=re.I)
    s = re.sub(r"(-?\d{2,3})\s+C\b", temp_sub, s)
    # Tider: minutter/minutt -> min, timer/time -> t, halv time -> 30 min
    s = re.sub(r"\bhalv(?:e)?\s+time\b", "30 min", s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?(?:–\d+(?:[.,]\d+)?)?)\s*(?:minutter|minutt|min)\b\.?",
               r"\1 min", s, flags=re.I)
    s = re.sub(r"(\d+(?:[.,]\d+)?(?:–\d+(?:[.,]\d+)?)?)\s*(?:timer|time)\b",
               r"\1 t", s, flags=re.I)
    # Enhetsord i fritekst (intervall med desimal i øvre del beholdes:
    # 1–1,5 liter -> 1–1,5 l)
    for word, canon in sorted(UNIT_MAP.items(), key=lambda kv: -len(kv[0])):
        if word != canon and len(word) > 2:
            s = re.sub(rf"(\d+(?:[.,]\d+)?(?:–\d+(?:[.,]\d+)?)?)\s*{word}\b",
                       rf"\1 {canon}", s, flags=re.I)
    # Engelske enheter i fritekst: 2 cups -> 4,75 dl, 8 oz -> 225 g.
    # Dette er faktisk engelsk, så det flagges som engelsk konvertering,
    # og mistenkelig store mengder flagges som i ingredienslista.
    def en_unit_sub(m):
        unit = re.sub(r"\s+", "", m.group(2).lower())
        unit = {"fluidounce": "floz", "fluidounces": "floz"}.get(unit, unit)
        try:
            amt, canon, value = convert_en_unit(parse_amount(m.group(1)), unit)
        except ValueError:
            flags.append(f"Ugyldig mengde «{m.group(0)}» i {context} — beholdt som den er.")
            return m.group(0)
        flags.append(ENGLISH_FLAG)
        if canon in SUSPICIOUS_MAX and value > SUSPICIOUS_MAX[canon]:
            flags.append(f"Mistenkelig stor mengde i {context}: {amt} {canon} — sjekk tallet.")
        return f"{amt} {canon}"
    s = re.sub(rf"({AMOUNT_RE})\s*(fl\s*oz|fluid ounces?|cups?|tbsp|tbs|"
               r"tablespoons?|tsp|teaspoons?|ounces?|oz|lbs?|pounds?|"
               r"pints?|quarts?)\b", en_unit_sub, s, flags=re.I)
    # Engelsk ordliste — bare på engelsk tekst, og ingrediensnavn får
    # aldri steg-fraser (og aldri dobbel oversettelse).
    if resolved == "en" and kind == "step":
        s = translate_phrases(s, STEP_PHRASES)
        s = translate_phrases(s, NAME_TRANSLATIONS)
    elif resolved == "en" and kind == "ingredient":
        s = translate_phrases(s, NAME_TRANSLATIONS)
    s = re.sub(r"\s+([.,;:])", r"\1", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


@dataclass
class Ingredient:
    raw: str
    amount_text: str = ""
    amount_value: float = None
    unit: str = ""
    name: str = ""

    def as_text(self):
        return " ".join(p for p in (self.amount_text, self.unit, self.name) if p)


@dataclass
class Recipe:
    title: str = ""
    description: str = ""
    portions: int = None
    # "2 dusin" / "2 brød" o.l. når yield-enheten ikke er porsjoner.
    yield_text: str = ""
    total_minutes: float = None
    total_time_text: str = ""
    prep_minutes: float = None
    prep_time_text: str = ""
    cook_minutes: float = None
    cook_time_text: str = ""
    temperature: str = ""
    language: str = "no"
    ingredients: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    flags: list = field(default_factory=list)

    @property
    def yield_display(self):
        if self.yield_text:
            return self.yield_text
        if self.portions:
            return f"{self.portions} porsjoner"
        return ""


def _check_amount(raw, amount_text, unit, value, name, flags):
    """Felles sjekker for begge ingrediensgrener (norsk og engelsk enhet)."""
    if value is None:
        return
    if value == 0:
        flags.append(f"Mengde 0 i «{raw}» — mistenkelig.")
    if unit in SUSPICIOUS_MAX and value > SUSPICIOUS_MAX[unit]:
        flags.append(f"Mistenkelig stor mengde i «{raw}» ({amount_text} {unit}) — sjekk tallet.")
    if _salt_er_hovedingrediens(name) and ((unit == "ss" and value > 2) or
                                           (unit == "g" and value > 25)):
        flags.append(f"Mye salt i «{raw}» — sjekk om mengden stemmer.")


def _ingredient_name(name, raw, flags, lang):
    """Normaliser et ingrediensnavn én gang (ingen steg-fraser, ingen
    dobbel oversettelse). Eggstørrelse beholdes og flagges."""
    s = name.strip()
    m = re.search(r"\b(large|small)\s+(eggs?)\b", s, re.I)
    if m and _resolve_lang(raw, lang) == "en":
        stor = m.group(1).lower() == "large"
        flertall = m.group(2).lower() == "eggs"
        norsk = ("store egg" if flertall else "stort egg") if stor else \
                ("små egg" if flertall else "lite egg")
        flags.append(f"Eggstørrelse i «{raw}» er beholdt som «{norsk}» — "
                     "sjekk om størrelsen betyr noe for oppskriften.")
        s = s[:m.start()] + norsk + s[m.end():]
    return normalize_text(s, flags, "ingrediens", lang=lang,
                          kind="ingredient").rstrip(".")


# Entall/flertall for upresise enheter som beholdes.
_PLURAL = {"klype": "klyper", "boks": "bokser", "pakke": "pakker",
           "skive": "skiver", "pose": "poser", "bunt": "bunter",
           "kopp": "kopper"}
_SINGULAR = {v: k for k, v in _PLURAL.items()}


def _adjust_plural(unit, value):
    if value == 1 and unit in _SINGULAR:
        return _SINGULAR[unit]
    if value != 1 and unit in _PLURAL:
        return _PLURAL[unit]
    return unit


def parse_ingredient(line, flags, lang="auto"):
    """Parse én ingredienslinje.

    Merk: med lang="auto" gjettes språket fra denne ene linjen alene,
    og det er for lite tekst til å være pålitelig (f.eks. gjenkjennes
    ikke «1 large egg» som engelsk uten enhet som indikator).
    Enkeltlinjekall med kjent språk bør derfor sende lang="en" eller
    lang="no" eksplisitt. parse_recipe sender alltid hele tekstens
    språk videre.
    """
    raw = line.strip().lstrip("-*• ").strip()
    resolved = _resolve_lang(raw, lang)
    # «a pinch of salt» / «salt to taste»: upresist, flagges — ikke gjettet.
    m = re.match(r"^(?:a\s+)?pinch of\s+(.+)$", raw, re.I)
    if m:
        flags.append(ENGLISH_FLAG)
        flags.append(f"Upresis mengde «a pinch of» i «{raw}» — oversatt til "
                     "«en klype», vurder å angi vekt.")
        name = _ingredient_name(m.group(1), raw, flags, resolved)
        return Ingredient(raw=raw, amount_text="en", unit="klype", name=name)
    m = re.match(rf"^(?:{INTERVAL_RE}|({AMOUNT_RE}))\s*([A-Za-zÆØÅæøå]+)?\.?\s*(.*)$", raw)
    if not m:
        if re.search(r"\bto taste\b", raw, re.I):
            flags.append(ENGLISH_FLAG)
            flags.append(f"Upresis mengde «to taste» i «{raw}» — oversatt til "
                         "«etter smak», ikke gjettet mengde.")
            name = _ingredient_name(
                re.sub(r"\bto taste\b", "", raw, flags=re.I), raw, flags, resolved)
            return Ingredient(raw=raw, name=f"{name}, etter smak")
        flags.append(f"Ingrediens uten mengde (ikke gjettet): «{raw}»")
        name = _ingredient_name(raw, raw, flags, resolved)
        return Ingredient(raw=raw, name=name)
    lo, hi, single, unit_word, rest = m.groups()
    # Toords enheter: «4 fl oz milk», «4 fluid oz milk», «4 fluid ounces milk»
    if unit_word and unit_word.lower() == "fl" and re.match(r"oz\b", rest, re.I):
        unit_word, rest = "floz", re.sub(r"^oz\.?\s*", "", rest, flags=re.I)
    elif unit_word and unit_word.lower() == "fluid" and \
            re.match(r"(?:oz|ounces?)\b", rest, re.I):
        unit_word = "floz"
        rest = re.sub(r"^(?:oz|ounces?)\.?\s*", "", rest, flags=re.I)
    try:
        lo_v = parse_amount(lo) if lo is not None else None
        hi_v = parse_amount(hi) if hi is not None else None
        single_v = parse_amount(single) if single is not None else None
    except ValueError:
        flags.append(f"Ugyldig mengde i «{raw}» (brøk med nevner 0?) — "
                     "linjen er beholdt uten mengde, sjekk tallet.")
        name = _ingredient_name(raw, raw, flags, resolved)
        return Ingredient(raw=raw, name=name)
    if unit_word and unit_word.lower() in EN_UNITS:
        w = unit_word.lower()
        flags.append(ENGLISH_FLAG)
        if lo is not None:
            lo_t, lo_unit, _ = convert_en_unit(lo_v, w)
            hi_t, unit, value = convert_en_unit(hi_v, w)
            if lo_unit != unit:
                # Intervallet krysser en enhetsterskel (f.eks.
                # 2–4 fl oz -> ml/dl, 1–50 oz -> g/kg). Begge enhetene
                # skrives ut («60 ml–1,2 dl») i stedet for å blande tall
                # fra én enhet med benevning fra en annen.
                amount_text = f"{lo_t} {lo_unit}–{hi_t}"
            else:
                amount_text = f"{lo_t}–{hi_t}"
        else:
            amount_text, unit, value = convert_en_unit(single_v, w)
        name_raw = re.sub(r"^of\s+", "", rest.strip(), flags=re.I)
        if w in ("cup", "cups"):
            if CUP_DRY_RE.search(name_raw):
                flags.append(f"«{raw}»: cup er volum, så tørrvaren er blitt dl, "
                             "ikke gram (tetthet varierer) — vei gjerne selv.")
            exact_dl = (hi_v if hi is not None else single_v) * 2.37
            if exact_dl and abs(value - exact_dl) / exact_dl > 0.10:
                flags.append(f"«{raw}»: cup-målet er avrundet fra ca. "
                             f"{fmt_dec(exact_dl)} dl til {amount_text} dl "
                             "(over 10 % avvik) — sjekk mengden.")
        if unit in ("klype", "klyper", "boks", "bokser"):
            flags.append(f"Upresis enhet i «{raw}» — beholdes som «{unit}», "
                         "vurder å angi vekt/volum.")
        _check_amount(raw, amount_text, unit, value, name_raw, flags)
        name = _ingredient_name(name_raw, raw, flags, "en")
        return Ingredient(raw=raw, amount_text=amount_text, amount_value=value,
                          unit=unit, name=name)
    # Norsk/ukjent enhet: finn enheten først, så mengden formateres etter
    # regelen for enheten (desimalkomma for volum/vekt, brøk for skjeer).
    value = hi_v if lo is not None else single_v
    unit, name_raw = "", rest.strip()
    if unit_word:
        w = unit_word.lower()
        if w in UNIT_MAP:
            unit = UNIT_MAP[w]
        elif w in VAGUE_UNITS:
            unit = w
            flags.append(f"Upresis enhet «{w}» i «{raw}» — beholdes som den er, "
                         "vurder å angi vekt/volum.")
        elif w == "t":
            unit = "t"
            flags.append(f"Tvetydig enhet «t» i «{raw}» — ts eller time? Ikke gjettet.")
        else:
            # Ordet etter mengden er en del av navnet, f.eks. «2 egg».
            name_raw = f"{unit_word} {rest}".strip()
    unit = _adjust_plural(unit, value)
    if lo is not None:
        amount_text = (f"{format_amount(lo_v, unit)}–"
                       f"{format_amount(hi_v, unit)}")
    else:
        amount_text = format_amount(single_v, unit)
    _check_amount(raw, amount_text, unit, value, name_raw, flags)
    name = _ingredient_name(name_raw, raw, flags, resolved)
    return Ingredient(raw=raw, amount_text=amount_text, amount_value=value,
                      unit=unit, name=name)


def parse_duration_minutes(text):
    """'1 time 20 minutter' / '45 min' / '1,5 t' -> minutter (float) eller None.
    Ved intervall brukes øvre verdi."""
    total, found = 0.0, False
    for m in re.finditer(
            r"(\d+(?:[.,]\d+)?)(?:\s*[-–]\s*(\d+(?:[.,]\d+)?))?\s*"
            r"(timer|time|hours?|hrs?|t|minutter|minutt|minutes?|mins?|min)\b",
            text, flags=re.I):
        val = float((m.group(2) or m.group(1)).replace(",", "."))
        total += val * 60 if m.group(3).lower()[0] in "th" else val
        found = True
    return total if found else None


def iso_duration(minutes):
    if not minutes:
        return None
    h, m = divmod(int(round(minutes)), 60)
    return "PT" + (f"{h}H" if h else "") + (f"{m}M" if m or not h else "")


SECTION_ING = re.compile(
    r"^(ingredienser|du trenger|dette trenger du|ingredients?|"
    r"you(?:'ll| will)? need|what you(?:'ll| will)? need|shopping list)\s*:?$", re.I)
# Merk: "oppskrift" alene er bevisst ikke en steg-overskrift — en linje
# «Oppskrift:» før ingredienslista skal ikke sende ingrediensene til
# fremgangsmåten. Den ignoreres som overskrift i parse_recipe.
SECTION_STEPS = re.compile(
    r"^(fremgangsmåte|framgangsmåte|slik gjør du|instruksjoner|"
    r"tilberedning|instructions?|directions?|method|steps?|"
    r"preparation|how to make( it)?)\s*:?$", re.I)
IGNORED_HEADING = re.compile(r"^(oppskrift|recipe)\s*:?$", re.I)

# Åpenbar promo-prat fra videobeskrivelser. @-mønsteret krever bokstav
# først og minst 3 tegn, så «bake @180°C» ikke treffes.
_PROMO_PATTERNS = [
    r"thanks for watching[!.]?",
    r"like and subscribe[!.]?",
    r"subscribe(?: for more)?[!.]?",
    r"follow (?:me|us)(?: for [^.!@]*)?[!.]?",
    r"follow for [^.!@]*[!.]?",
    r"link in bio[!.]?",
    r"full (?:recipe|video) (?:at|on|below|in bio)[^.!]*[!.]?",
    r"check out my [^.!]*[!.]?",
    r"@[A-Za-z][\w.]{2,}",
]
PROMO_RE = re.compile("|".join(f"(?:{p})" for p in _PROMO_PATTERNS), re.I)


# Rester som bare er promo-smuler, ikke innhold («more», «here» …).
_PROMO_REST_STOPP = {
    "more", "here", "now", "please", "below", "for", "and", "og", "the",
    "a", "an", "me", "us", "my", "your", "recipe", "recipes",
}
# Imperativer som starter et ekte (kort) steg, engelsk og norsk.
_STEG_VERB = {
    "mix", "serve", "bake", "cook", "stir", "add", "enjoy", "whisk",
    "beat", "fold", "pour", "fry", "boil", "chill", "rest", "repeat",
    "bland", "server", "stek", "kok", "rør", "tilsett", "nyt", "visp",
    "pisk", "hell", "avkjøl", "gjenta",
}


def _strip_promo(line, flags):
    """Fjern promo-deler av en linje. Returner resten, eller None hvis
    hele linjen var promo. Et ekte steg med promo-avslutning beholdes,
    også korte steg som «Mix well. Thanks for watching!»."""
    if not PROMO_RE.search(line):
        return line
    rest = PROMO_RE.sub("", line)
    rest = re.sub(r"\s{2,}", " ", rest).strip(" -–—|•·,;")
    ord_ = re.findall(r"[a-zæøå]+", rest.lower())
    # Reelt innhold: flere ord, eller et kort steg (imperativ først,
    # eller egen setning med punktum/utropstegn før promo-halen).
    # Rene promo-smuler («more», «here», «for more») fjernes fortsatt.
    ekte = bool(ord_) and not all(o in _PROMO_REST_STOPP for o in ord_) and (
        len(ord_) >= 4
        or ord_[0] in _STEG_VERB
        or (len(ord_) >= 2 and re.search(r"[.!?]", rest)))
    if ekte:
        flags.append(f"Fjernet promo-del fra linjen: «{line}» "
                     f"(beholdt: «{rest}»)")
        return rest
    flags.append(f"Fjernet promo-/pratlinje fra videobeskrivelse: «{line}»")
    return None


# Yield-enheter som ikke er porsjoner: beholdes/oversettes og flagges.
_YIELD_UNITS = {
    "dozen": "dusin", "loaves": "brød", "loaf": "brød",
    "cookies": "kjeks", "cookie": "kjeks", "muffins": "muffins",
    "muffin": "muffin", "rolls": "rundstykker", "roll": "rundstykke",
    "buns": "boller", "bun": "bolle", "bars": "barer", "bar": "bar",
    "slices": "skiver", "slice": "skive",
    "pieces": "stykker", "piece": "stykke", "cups": "kopper",
}
_PORTION_WORDS = {"servings", "serving", "portions", "portion", "people",
                  "persons", "porsjoner", "porsjon", "personer"}


def _oversett_yield_frase(frase):
    """«dozen cookies» -> «dusin kjeks». Ukjente ord beholdes som de er."""
    return " ".join(_YIELD_UNITS.get(o.lower(), o)
                    for o in frase.split())


def parse_recipe(text, lang="auto"):
    """Parse rotete oppskriftstekst. lang: 'auto'|'no'|'en'."""
    if lang not in ("auto", "no", "en"):
        raise ValueError(f"Ugyldig språkvalg: {lang!r} (bruk auto, no eller en)")
    resolved = _resolve_lang(text, lang)
    r = Recipe(language=resolved)
    flags = r.flags
    mode = None  # None | 'ing' | 'steps'
    desc_lines = []
    for raw_line in text.splitlines():
        line = clean_noise(raw_line.strip().lstrip("* "), flags)
        if not line:
            continue
        line = _strip_promo(line, flags)
        if not line:
            continue
        if SECTION_ING.match(line):
            mode = "ing"
            if re.search(r"ingredient|need|shopping", line, re.I):
                flags.append(ENGLISH_FLAG)
            continue
        if SECTION_STEPS.match(line):
            mode = "steps"
            if re.search(r"instruction|direction|method|steps|preparation|how to",
                         line, re.I):
                flags.append(ENGLISH_FLAG)
            continue
        if IGNORED_HEADING.match(line):
            continue
        # Metadata sjekkes bare utenfor fremgangsmåten, så et steg som
        # starter med «Steketid: …» ikke rives ut av stegene.
        if mode != "steps":
            low = line.lower()
            # Engelsk metadata: Serves: 4 / Serves: 4-6 /
            # Yield: 2 dozen cookies / Makes: 10-12 muffins.
            # Intervall og hele restfrasen beholdes — ingenting kuttes.
            m = re.match(r"^(serves|servings|yield|makes|portions?)\s*:?\s*"
                         r"(\d+)(?:\s*[-–—]\s*(\d+))?\s*(.*?)\s*$", line, re.I)
            if m:
                flags.append(ENGLISH_FLAG)
                lo, hi = int(m.group(2)), m.group(3)
                antall = f"{lo}–{int(hi)}" if hi else str(lo)
                rest = m.group(4).strip(" .!").strip()
                rest = re.sub(r"^of\s+", "", rest, flags=re.I)
                ord_ = rest.lower().split()
                if not rest or all(o in _PORTION_WORDS for o in ord_):
                    if hi:
                        # Intervall er ikke ett porsjonstall; behold det
                        # som tekst i stedet for å gjette ett tall.
                        r.yield_text = f"{antall} porsjoner"
                        flags.append(
                            f"«{line}»: porsjonsintervall er beholdt som "
                            f"«{r.yield_text}», ikke rundet til ett tall.")
                    else:
                        r.portions = lo
                else:
                    r.yield_text = f"{antall} {_oversett_yield_frase(rest)}"
                    flags.append(
                        f"«{line}»: yield er beholdt som "
                        f"«{r.yield_text}», ikke tolket som porsjoner.")
                continue
            m = re.match(r"^(prep(?:aration)? time|forberedelsestid)\s*:\s*(.+)$",
                         line, re.I)
            if m:
                r.prep_minutes = parse_duration_minutes(m.group(2))
                r.prep_time_text = normalize_text(
                    m.group(2), flags, "tid", lang=resolved, kind="none")
                if m.group(1).lower().startswith("prep"):
                    flags.append(ENGLISH_FLAG)
                continue
            m = re.match(r"^(cook(?:ing)? time|bake time|steketid|koketid)\s*:\s*(.+)$",
                         line, re.I)
            if m:
                r.cook_minutes = parse_duration_minutes(m.group(2))
                r.cook_time_text = normalize_text(
                    m.group(2), flags, "tid", lang=resolved, kind="none")
                if re.match(r"(cook|bake)", m.group(1), re.I):
                    flags.append(ENGLISH_FLAG)
                continue
            m = re.match(r"^(?:tittel|navn|title)\s*:\s*(.+)$", line, re.I)
            if m:
                r.title = m.group(1).strip()
                continue
            # Norsk porsjonsintervall: «4–6 porsjoner» / «Porsjoner: 4-6»
            # beholdes som tekst, kuttes ikke til øvre tall.
            m = (re.search(r"(\d+)\s*[-–—]\s*(\d+)\s*"
                           r"(?:porsjoner|porsjon|personer|pers\.?)\b", low)
                 or re.match(r"^(?:porsjoner|antall(?:\s+porsjoner)?|gir|til)"
                             r"\s*:?\s*(\d+)\s*[-–—]\s*(\d+)\s*$", low))
            if m and (low.startswith(("porsjoner", "antall", "til", "gir")) or
                      mode is None and len(line.split()) <= 4):
                r.yield_text = f"{int(m.group(1))}–{int(m.group(2))} porsjoner"
                flags.append(
                    f"«{line}»: porsjonsintervall er beholdt som "
                    f"«{r.yield_text}», ikke rundet til ett tall.")
                continue
            m = re.search(r"(\d+)\s*(?:porsjoner|porsjon|personer|pers\.?)\b", low)
            if m and (low.startswith(("porsjoner", "antall", "til", "gir")) or
                      re.fullmatch(r".{0,25}", line) and mode is None
                      and r.portions is None and len(line.split()) <= 4):
                r.portions = int(m.group(1))
                continue
            m = re.match(r"^((?:total\s*)?tid|total time|time)\s*:\s*(.+)$",
                         line, re.I)
            if m:
                r.total_minutes = parse_duration_minutes(m.group(2))
                r.total_time_text = normalize_text(
                    m.group(2), flags, "tid", lang=resolved, kind="none")
                if "time" in m.group(1).lower():
                    flags.append(ENGLISH_FLAG)
                continue
            m = re.match(r"^((?:steke)?temperatur|temperature)\s*:\s*(.+)$",
                         line, re.I)
            if m:
                r.temperature = normalize_text(
                    m.group(2), flags, "temperatur", lang=resolved, kind="none")
                if m.group(1).lower() == "temperature":
                    flags.append(ENGLISH_FLAG)
                continue
        if mode == "ing":
            r.ingredients.append(parse_ingredient(line, flags, lang=resolved))
            continue
        if mode == "steps":
            step = re.sub(r"^\d+\s*[.)]\s*", "", line)
            step = normalize_text(step, flags, "fremgangsmåte", lang=resolved)
            if step:
                step = step[0].upper() + step[1:]
                if step[-1] not in ".!?":
                    step += "."
                r.steps.append(step)
            continue
        # Uten seksjoner: første korte linje = tittel, mengdelinjer =
        # ingredienser, nummererte linjer = steg, resten = beskrivelse.
        if not r.title and len(line) <= 80 and not re.match(rf"^{AMOUNT_RE}\b", line) \
                and not re.match(r"^\d+[.)]\s+", line):
            title = line.rstrip(":!").strip()
            r.title = title.capitalize() if title.isupper() else title
            continue
        if re.match(r"^\d+[.)]\s+", line):
            # Nummerert steg i fallback-modus — aldri ingrediens.
            step = re.sub(r"^\d+\s*[.)]\s*", "", line)
            desc_lines.append(normalize_text(step, flags, "fremgangsmåte",
                                             lang=resolved))
            continue
        if re.match(rf"^[-*•]?\s*{AMOUNT_RE}\b", line):
            r.ingredients.append(parse_ingredient(line, flags, lang=resolved))
            continue
        desc_lines.append(normalize_text(line, flags, "tekst", lang=resolved))
    if desc_lines:
        # Lange linjer uten seksjon tolkes som fremgangsmåte hvis det finnes
        # ingredienser; ellers som beskrivelse.
        if r.ingredients and not r.steps:
            r.steps = [d[0].upper() + d[1:] + ("" if d.endswith((".", "!", "?")) else ".")
                       for d in desc_lines if d]
        else:
            r.description = " ".join(desc_lines)
            if r.ingredients or r.steps:
                flags.append("Tekst før/etter selve oppskriften er beholdt som "
                             "beskrivelse — sjekk om noe er prat som kan slettes.")
    if r.total_minutes is None and (r.prep_minutes or r.cook_minutes):
        r.total_minutes = (r.prep_minutes or 0) + (r.cook_minutes or 0)
        r.total_time_text = format_duration_text(r.total_minutes)
    if not r.temperature:
        # Hovedtemperatur = ovns-/steketemperatur, ikke første treff:
        # «Frys ved -18 °C» før «Stek på 200 °C» skal gi 200 °C.
        # Prioritet: 1) steg med stek/forvarm/ovn (eller engelske
        # bake/preheat/oven) og >= 50 °C, 2) første temperatur
        # >= 50 °C, 3) første temperaturtreff i det hele tatt.
        treff = [(int(m.group(1)), m.group(0), step.lower())
                 for step in r.steps
                 for m in re.finditer(r"(-?\d+)\s*°C", step)]
        ovn_ord = ("stek", "forvarm", "ovn", "bake", "preheat", "oven")
        for krav in (lambda v, s: v >= 50 and any(o in s for o in ovn_ord),
                     lambda v, s: v >= 50,
                     lambda v, s: True):
            valgt = next((t for t in treff if krav(t[0], t[2])), None)
            if valgt:
                r.temperature = valgt[1]
                break
    if r.total_minutes and r.total_minutes > 12 * 60:
        flags.append(f"Mistenkelig lang totaltid: "
                     f"{r.total_time_text or format_duration_text(r.total_minutes)} "
                     "— sjekk tallet.")
    if not r.title:
        flags.append("Fant ingen tittel.")
    if r.portions is None and not r.yield_text:
        flags.append("Fant ingen porsjonsangivelse.")
    # Fjern duplikater, behold rekkefølge.
    r.flags = list(dict.fromkeys(flags))
    return r


def to_jsonld(r):
    doc = {"@context": "https://schema.org", "@type": "Recipe"}
    if r.title:
        doc["name"] = r.title
    if r.description:
        doc["description"] = r.description
    if r.yield_display:
        doc["recipeYield"] = r.yield_display
    if r.total_minutes:
        doc["totalTime"] = iso_duration(r.total_minutes)
    if r.prep_minutes:
        doc["prepTime"] = iso_duration(r.prep_minutes)
    if r.cook_minutes:
        doc["cookTime"] = iso_duration(r.cook_minutes)
    if r.ingredients:
        doc["recipeIngredient"] = [i.as_text() for i in r.ingredients]
    if r.steps:
        doc["recipeInstructions"] = [
            {"@type": "HowToStep", "text": s} for s in r.steps]
    return doc


# ISO 8601-varighet med minst én av H/M/S — tom "PT" er ugyldig.
_ISO_DURATION_RE = re.compile(r"PT(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+S)?")


def validate_jsonld(doc):
    """Returner (feil, manglende_anbefalte)."""
    errors, warnings = [], []
    if doc.get("@context") != "https://schema.org":
        errors.append("@context mangler eller er feil (skal være https://schema.org)")
    if doc.get("@type") != "Recipe":
        errors.append("@type mangler eller er ikke Recipe")
    for felt in ("name", "recipeIngredient", "recipeInstructions"):
        if not doc.get(felt):
            errors.append(f"Påkrevd felt mangler: {felt}")
    for felt in ("description", "recipeYield", "totalTime", "prepTime",
                 "cookTime", "image", "author", "recipeCategory",
                 "keywords", "nutrition"):
        if not doc.get(felt):
            warnings.append(f"Anbefalt felt mangler: {felt}")
    for felt in ("totalTime", "prepTime", "cookTime"):
        verdi = doc.get(felt)
        if verdi and not _ISO_DURATION_RE.fullmatch(str(verdi)):
            errors.append(f"{felt} er ikke gyldig ISO 8601-varighet: {verdi}")
    return errors, warnings


def tidy_text(r):
    lines = [r.title or "(uten tittel)", "=" * max(len(r.title), 12)]
    if r.description:
        lines += ["", r.description]
    meta = []
    if r.yield_text:
        meta.append(f"Gir: {r.yield_text}")
    elif r.portions:
        meta.append(f"Porsjoner: {r.portions}")
    if r.total_time_text:
        meta.append(f"Tid: {r.total_time_text}")
    elif r.total_minutes:
        meta.append(f"Tid: {format_duration_text(r.total_minutes)}")
    if r.prep_time_text:
        meta.append(f"Forberedelse: {r.prep_time_text}")
    if r.cook_time_text:
        meta.append(f"Steke-/koketid: {r.cook_time_text}")
    if r.temperature:
        meta.append(f"Temperatur: {r.temperature}")
    if meta:
        lines += ["", " | ".join(meta)]
    lines += ["", "Ingredienser:"]
    lines += [f"- {i.as_text()}" for i in r.ingredients] or ["- (ingen funnet)"]
    lines += ["", "Fremgangsmåte:"]
    lines += [f"{n}. {s}" for n, s in enumerate(r.steps, 1)] or ["(ingen funnet)"]
    lines += ["", "Flagg (sjekk disse — ingenting er gjettet stille):"]
    lines += [f"- {f}" for f in r.flags] or ["- Ingen flagg."]
    errors, warnings = validate_jsonld(to_jsonld(r))
    lines += ["", "Validering av schema.org/Recipe JSON-LD:"]
    lines += [f"- FEIL: {e}" for e in errors] or ["- Ingen feil i påkrevde felt."]
    lines += [f"- Mangler anbefalt: {w.split(': ')[-1]}" for w in warnings]
    return "\n".join(lines) + "\n"


# --- Mealie ------------------------------------------------------------
# Felles Mealie-logikk for CLI og web/app.py, så de ikke glir fra
# hverandre. Formen er testet mot lokal mock, IKKE mot ekte Mealie:
# sjekk /docs på Mealie-instansen før første ekte opplasting, særlig
# PUT kontra PATCH, slug-formatet, gruppe-stien /g/{gruppe}/r/{slug} og
# om ingredienser skal være {"note": ...} eller strukturerte (ev. via
# /api/parser/ingredients).

class MealieError(Exception):
    """Brukervennlig Mealie-feil. Inneholder aldri API-nøkkel/token."""


def _clean_base(url):
    return (url or "").strip().rstrip("/")


def _validate_update_method(method):
    method = (method or MEALIE_UPDATE_METHOD_DEFAULT).strip().upper()
    if method not in ("PUT", "PATCH"):
        raise MealieError(
            f"Ugyldig MEALIE_UPDATE_METHOD: {method!r} (bruk PUT eller PATCH).")
    return method


def mealie_recipe_body(r):
    """Selve oppskriftsobjektet som sendes i oppdateringssteget."""
    return {
        "name": r.title,
        "description": r.description,
        "recipeYield": r.yield_display,
        "totalTime": r.total_time_text,
        "prepTime": r.prep_time_text,
        "cookTime": r.cook_time_text,
        "recipeIngredient": [{"note": i.as_text()} for i in r.ingredients],
        "recipeInstructions": [{"title": "", "text": s} for s in r.steps],
        "extras": {"temperatur": r.temperature} if r.temperature else {},
    }


def mealie_payload(r, base_url=MEALIE_BASE_DEFAULT, group=MEALIE_GROUP_DEFAULT,
                   public_url=None, update_method=MEALIE_UPDATE_METHOD_DEFAULT):
    """Payload som VILLE blitt sendt til Mealie. Ingenting sendes her."""
    base = _clean_base(base_url)
    method = _validate_update_method(update_method)
    update = dict(mealie_recipe_body(r), slug="<slug-fra-mealie>")
    return {
        "dry_run": True,
        "base_url": base,
        "group": group,
        "public_url": _clean_base(public_url) or None,
        "update_method": method,
        "headers": {"Authorization": "Bearer <MEALIE_API_KEY>",
                    "Content-Type": "application/json"},
        "steg_1": {"method": "POST", "url": f"{base}/api/recipes",
                   "body": {"name": r.title}},
        "steg_2": {"method": method,
                   "url": f"{base}/api/recipes/<slug-fra-mealie>",
                   "body": update},
        "visning_url": (f"{_clean_base(public_url) or base}"
                        f"/g/{quote(group or MEALIE_GROUP_DEFAULT, safe='')}"
                        "/r/<slug-fra-mealie>"),
    }


def load_mealie_config(config_path=None, environ=None):
    """Les Mealie-konfigurasjon. Miljøvariabler overstyrer ALLTID
    config.json (konsekvent for alle felt):

      MEALIE_BASE_URL       / "base_url"       (standard: http://localhost:9925)
      MEALIE_API_KEY        / "api_key"        (ingen standard)
      MEALIE_GROUP          / "group"          (standard: home)
      MEALIE_PUBLIC_URL     / "public_url"     (valgfri visnings-URL)
      MEALIE_UPDATE_METHOD  / "update_method"  (PUT standard, eller PATCH)

    Unntak for tom miljøvariabel: MEALIE_PUBLIC_URL="" (eksplisitt tom)
    tømmer public_url, også om config.json har en verdi. For de øvrige
    feltene (base_url, api_key, group, update_method) faller en tom
    miljøvariabel tilbake til config.json/standard som før, så en tom
    variabel aldri sletter en påkrevd verdi stille.
    """
    env = os.environ if environ is None else environ
    cfg = {}
    cfg_path = Path(config_path) if config_path else \
        Path(__file__).with_name("config.json")
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise MealieError(f"Kunne ikke lese {cfg_path.name}: {e}") from None
        if not isinstance(cfg, dict):
            raise MealieError(f"{cfg_path.name} må inneholde et JSON-objekt.")

    def pick(env_name, cfg_key, default="", tom_env_tommer=False):
        if tom_env_tommer and env_name in env:
            # Eksplisitt satt (også tom) i miljøet vinner — tom streng
            # tømmer feltet i stedet for å falle tilbake til filen.
            return env[env_name] or ""
        return env.get(env_name) or cfg.get(cfg_key) or default

    return {
        "base_url": _clean_base(pick("MEALIE_BASE_URL", "base_url",
                                     MEALIE_BASE_DEFAULT)),
        "api_key": pick("MEALIE_API_KEY", "api_key"),
        "group": pick("MEALIE_GROUP", "group", MEALIE_GROUP_DEFAULT),
        "public_url": _clean_base(pick("MEALIE_PUBLIC_URL", "public_url",
                                       tom_env_tommer=True)),
        "update_method": _validate_update_method(
            pick("MEALIE_UPDATE_METHOD", "update_method",
                 MEALIE_UPDATE_METHOD_DEFAULT)),
    }


def _extract_slug(created):
    """Mealie kan svare med slug som ren JSON-streng eller som objekt."""
    if isinstance(created, str):
        return created.strip() or None
    if isinstance(created, dict):
        slug = created.get("slug") or created.get("id")
        if slug is not None and str(slug).strip():
            return str(slug).strip()
    return None


def mealie_send_recipe(base_url, token, body, group=MEALIE_GROUP_DEFAULT,
                       public_url=None,
                       update_method=MEALIE_UPDATE_METHOD_DEFAULT,
                       timeout=30):
    """Send en oppskrift til Mealie. Returner (slug, visnings-URL).

    Steg 1: POST /api/recipes {"name": ...} gir en slug (streng eller
    objekt). Steg 2: PUT/PATCH /api/recipes/{slug} med hele oppskriften.
    Feiler steg 2, forsøkes best-effort rollback med
    DELETE /api/recipes/{slug} så det ikke blir liggende en tom
    oppskrift. Alle feil er MealieError med lesbar melding — aldri rå
    traceback, og tokenet forekommer aldri i meldingen.
    """
    base = _clean_base(base_url)
    if not base:
        raise MealieError("Mangler Mealie-adresse (MEALIE_BASE_URL).")
    if not token:
        raise MealieError("Mangler Mealie API-nøkkel/token.")
    if not isinstance(body, dict):
        raise MealieError("Oppskriften må være et JSON-objekt.")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise MealieError("Oppskriften mangler tittel.")
    method = _validate_update_method(update_method)

    def redact(text):
        return text.replace(token, "<redacted>") if token else text

    def call(http_method, url, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            url, method=http_method, data=data,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            hint = ("Tokenet ble avvist – sjekk at det er riktig og ikke utløpt."
                    if e.code in (401, 403) else f"Mealie svarte {e.code}.")
            raise MealieError(redact(f"{hint} ({detail})" if detail else hint)) \
                from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise MealieError(
                f"Fikk ikke kontakt med Mealie på {base}. Kjører den? ({e})") \
                from None
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            snippet = redact(raw.decode("utf-8", "replace")[:200])
            raise MealieError(
                "Mealie svarte med ugyldig JSON (kanskje en proxy/feilside): "
                f"{snippet}") from None

    created = call("POST", f"{base}/api/recipes", {"name": name.strip()})
    slug = _extract_slug(created)
    if not slug:
        raise MealieError(
            f"Mealie svarte uten slug: {redact(repr(created)[:200])}")
    recipe_url = f"{base}/api/recipes/{quote(slug, safe='')}"
    try:
        call(method, recipe_url, dict(body, slug=slug))
    except MealieError as e:
        # Best-effort rollback: slett den tomme oppskriften fra steg 1.
        try:
            call("DELETE", recipe_url)
            note = (" Den tomme oppskriften som ble opprettet, er slettet "
                    "igjen (rollback).")
        except MealieError:
            note = (f" Den tomme oppskriften «{slug}» kunne ikke slettes "
                    "automatisk — sjekk Mealie og slett den manuelt.")
        raise MealieError(f"{e}{note}") from None
    visning_base = _clean_base(public_url) or base
    url = (f"{visning_base}/g/{quote(group or MEALIE_GROUP_DEFAULT, safe='')}"
           f"/r/{quote(slug, safe='')}")
    return slug, url


BILDE_ENDINGER = {"jpg", "jpeg", "png", "webp", "gif"}
BILDE_MAKS_BYTES = 8_000_000


def mealie_set_image(base_url, token, slug, image_url=None,
                     image_bytes=None, extension=None, timeout=30):
    """Sett bilde på en oppskrift i Mealie.

    Enten image_url (Mealie henter bildet selv via
    POST /api/recipes/{slug}/image med {"url": ...}) eller
    image_bytes + extension (PUT multipart til samme sti).
    Endepunktene er verifisert mot Mealies OpenAPI-skjema 1. januar
    2027. Kaster MealieError med lesbar melding; tokenet eksponeres
    aldri. Kalleren avgjør om bildefeil skal være fatal (i web-appen
    er den det ikke: oppskriften er allerede lagret)."""
    base = _clean_base(base_url)
    if not base or not token or not slug:
        raise MealieError("Mangler Mealie-adresse, token eller slug for bilde.")
    url = f"{base}/api/recipes/{quote(slug, safe='')}/image"
    if image_url:
        if not re.match(r"https?://", image_url.strip(), re.I):
            raise MealieError("Bilde-URL må starte med http:// eller https://.")
        data = json.dumps({"url": image_url.strip()}).encode()
        req = urllib.request.Request(
            url, method="POST", data=data,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"})
    elif image_bytes:
        ext = (extension or "").strip().lower().lstrip(".")
        if ext not in BILDE_ENDINGER:
            raise MealieError(
                f"Ustøttet bildeformat «{ext}» (bruk jpg, png, webp eller gif).")
        if len(image_bytes) > BILDE_MAKS_BYTES:
            raise MealieError("Bildet er for stort (maks 8 MB).")
        boundary = "----oppskrift" + uuid.uuid4().hex
        data = b"".join([
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="image"; '
            b'filename="bilde.' + ext.encode() + b'"\r\n',
            b"Content-Type: application/octet-stream\r\n\r\n",
            image_bytes,
            f"\r\n--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="extension"\r\n\r\n',
            ext.encode(),
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        req = urllib.request.Request(
            url, method="PUT", data=data,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        raise MealieError("Ingen bilde-URL eller bildefil gitt.")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            detail = ""
        melding = f"Mealie avviste bildet ({e.code})."
        if detail:
            melding += f" ({detail.replace(token, '<redacted>')})"
        raise MealieError(melding) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MealieError(
            f"Fikk ikke kontakt med Mealie for bildeopplasting. ({e})") from None
    return True


def mealie_upload(r, config=None):
    """Ekte opplasting fra CLI. Kjøres kun med --mealie-upload --yes."""
    cfg = config or load_mealie_config()
    if not cfg["api_key"]:
        sys.exit("Ingen nøkkel: sett MEALIE_API_KEY eller fyll inn config.json "
                 "(se mealie_config.example.json). Ingenting er sendt.")
    try:
        slug, url = mealie_send_recipe(
            cfg["base_url"], cfg["api_key"], mealie_recipe_body(r),
            group=cfg["group"], public_url=cfg["public_url"],
            update_method=cfg["update_method"])
    except MealieError as e:
        sys.exit(f"Mealie-opplasting feilet: {e}")
    print(f"Lastet opp til Mealie: {url}")
    return slug, url


def serve(port, lang="auto"):
    """Enkel innebygd webside på localhost (forhåndsvisning, dry-run)."""
    try:
        cfg = load_mealie_config()
    except MealieError:
        cfg = {"base_url": MEALIE_BASE_DEFAULT, "group": MEALIE_GROUP_DEFAULT,
               "public_url": "", "update_method": MEALIE_UPDATE_METHOD_DEFAULT}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _page(self, result_html=""):
            body = f"""<!DOCTYPE html><html lang="no"><head><meta charset="utf-8">
<title>Norsk Mealie-konverter</title>
<style>body{{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}}
textarea{{width:100%}}pre{{background:#f4f4f4;padding:1em;white-space:pre-wrap}}</style>
</head><body><h1>Norsk Mealie-konverter</h1>
<form method="post"><textarea name="tekst" rows="18"
placeholder="Lim inn rotete oppskrift her …"></textarea><br>
<label>Språk: <select name="lang">
<option value="auto">Automatisk</option>
<option value="no">Norsk</option>
<option value="en">Engelsk</option>
</select></label>
<button type="submit">Rydd opp</button></form>{result_html}</body></html>"""
            self._send(200, body)

        def do_GET(self):
            self._page()

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                return self._send(400, "Ugyldig Content-Length.",
                                  "text/plain; charset=utf-8")
            if length < 0:
                return self._send(400, "Ugyldig Content-Length.",
                                  "text/plain; charset=utf-8")
            if length > MAX_BODY:
                return self._send(413, "Teksten er for lang.",
                                  "text/plain; charset=utf-8")
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            valgt = form.get("lang", [lang])[0]
            if valgt not in ("auto", "no", "en"):
                valgt = "auto"
            r = parse_recipe(form.get("tekst", [""])[0], lang=valgt)
            result = (
                "<h2>Ryddig oppskrift</h2><pre>" + html.escape(tidy_text(r)) +
                "</pre><h2>JSON-LD</h2><pre>" +
                html.escape(json.dumps(to_jsonld(r), ensure_ascii=False, indent=2)) +
                "</pre><h2>Mealie (dry-run, ingenting sendes)</h2><pre>" +
                html.escape(json.dumps(
                    mealie_payload(r, cfg["base_url"], group=cfg["group"],
                                   public_url=cfg["public_url"],
                                   update_method=cfg["update_method"]),
                    ensure_ascii=False, indent=2)) +
                "</pre>")
            self._page(result)

    print(f"Oppskriftsverktøy på http://localhost:{port} (Ctrl+C for å stoppe)")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main(argv=None):
    p = argparse.ArgumentParser(description="Rydd opp rotete oppskriftstekst.")
    p.add_argument("fil", nargs="?", help="Tekstfil, eller - for stdin")
    p.add_argument("--format", choices=("text", "jsonld", "json", "mealie-dry-run"),
                   default="text")
    p.add_argument("--lang", choices=("auto", "no", "en"), default="auto",
                   help="Språk i teksten: auto (gjett), no eller en. "
                        "Engelsk ordliste kjøres bare på engelsk tekst.")
    p.add_argument("--mealie-dry-run", action="store_true",
                   help="Vis nøyaktig Mealie-payload uten å sende noe")
    p.add_argument("--mealie-upload", action="store_true",
                   help="Last opp til Mealie (krever --yes og MEALIE_API_KEY)")
    p.add_argument("--yes", action="store_true", help="Bekreft ekte opplasting")
    p.add_argument("--serve", type=int, metavar="PORT",
                   help="Start enkel webside på localhost:PORT")
    args = p.parse_args(argv)

    if args.serve:
        serve(args.serve, lang=args.lang)
        return
    if not args.fil or args.fil == "-":
        text = sys.stdin.read()
    else:
        text = Path(args.fil).read_text(encoding="utf-8")
    r = parse_recipe(text, lang=args.lang)

    if args.mealie_upload:
        if not args.yes:
            sys.exit("Ekte opplasting krever --yes. Bruk --mealie-dry-run for å se payload først.")
        mealie_upload(r)
        return
    fmt = "mealie-dry-run" if args.mealie_dry_run else args.format
    if fmt == "jsonld":
        print(json.dumps(to_jsonld(r), ensure_ascii=False, indent=2))
    elif fmt == "mealie-dry-run":
        try:
            cfg = load_mealie_config()
        except MealieError as e:
            sys.exit(str(e))
        print(json.dumps(
            mealie_payload(r, cfg["base_url"], group=cfg["group"],
                           public_url=cfg["public_url"],
                           update_method=cfg["update_method"]),
            ensure_ascii=False, indent=2))
    elif fmt == "json":
        errors, warnings = validate_jsonld(to_jsonld(r))
        print(json.dumps({
            "tittel": r.title, "porsjoner": r.portions,
            "gir": r.yield_text or None, "spraak": r.language,
            "tid_minutter": r.total_minutes, "tid": r.total_time_text,
            "temperatur": r.temperature,
            "ingredienser": [{"mengde": i.amount_text, "enhet": i.unit,
                              "navn": i.name} for i in r.ingredients],
            "fremgangsmåte": r.steps, "flagg": r.flags,
            "jsonld": to_jsonld(r),
            "validering": {"feil": errors, "manglende_anbefalte": warnings},
        }, ensure_ascii=False, indent=2))
    else:
        print(tidy_text(r), end="")


if __name__ == "__main__":
    main()
