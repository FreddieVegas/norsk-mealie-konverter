#!/usr/bin/env python3
"""Tester for oppskrift.py og web/app.py. Kun stdlib unittest.

Mealie testes mot en lokal mock-server på 127.0.0.1 (ephemeral port) —
aldri mot ekte Mealie. Kjør fra workspace/oppskrift-verktoy/:

    python3 -m unittest discover -s tests -v
"""
import http.client
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import oppskrift  # noqa: E402
from oppskrift import (  # noqa: E402
    ENGLISH_FLAG, MealieError, convert_en_unit, format_amount,
    load_mealie_config, mealie_payload, mealie_send_recipe, normalize_text,
    parse_amount, parse_ingredient, parse_recipe, tidy_text, to_jsonld,
    validate_jsonld,
)


def load_web_app():
    spec = importlib.util.spec_from_file_location(
        "web_app", ROOT / "web" / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


web_app = load_web_app()


class EksempelTest(unittest.TestCase):
    def test_norsk_eksempel(self):
        tekst = (ROOT / "eksempel-rotete.txt").read_text(encoding="utf-8")
        r = parse_recipe(tekst)
        self.assertEqual(r.language, "no")
        self.assertNotIn(ENGLISH_FLAG, r.flags)
        ryddig = tidy_text(r)
        # 1,5 dl forblir 1,5 dl (desimalkomma for volum), ikke 1 1/2.
        self.assertIn("1,5 dl tomatsaus", ryddig)
        self.assertNotIn("1 1/2 dl", ryddig)
        # Skjeer beholder brøk.
        self.assertIn("1/2 ts salt", ryddig)
        self.assertEqual(r.portions, 4)
        self.assertEqual(len(r.ingredients), 10)
        self.assertEqual(len(r.steps), 5)

    def test_engelsk_eksempel(self):
        tekst = (ROOT / "eksempel-engelsk.txt").read_text(encoding="utf-8")
        r = parse_recipe(tekst)
        self.assertEqual(r.language, "en")
        self.assertIn(ENGLISH_FLAG, r.flags)
        ryddig = tidy_text(r)
        self.assertIn("kle en stekeplate med bakepapir", ryddig)
        self.assertNotIn("kle a stekeplate", ryddig)
        self.assertIn("flaksalt", ryddig)
        self.assertNotIn("flak havsalt", ryddig)
        # Eggstørrelse beholdes og flagges, forsvinner ikke stille.
        self.assertIn("1 stort egg", ryddig)
        self.assertTrue(any("Eggstørrelse" in f for f in r.flags))
        # totalTime regnet fra prep+cook, med pen tekst.
        self.assertEqual(r.total_minutes, 25)
        self.assertEqual(r.total_time_text, "25 min")
        self.assertEqual(to_jsonld(r)["totalTime"], "PT25M")
        # chocolate chips i cups gir volum-advarsel.
        self.assertTrue(any("chocolate chips" in f and "cup er volum" in f
                            for f in r.flags))

    def test_eksempelfiler_stemmer_med_koden(self):
        for inn, ut in (("eksempel-rotete.txt", "eksempel-ryddig.txt"),
                        ("eksempel-engelsk.txt", "eksempel-engelsk-ryddig.txt")):
            r = parse_recipe((ROOT / inn).read_text(encoding="utf-8"))
            self.assertEqual(
                tidy_text(r), (ROOT / ut).read_text(encoding="utf-8"),
                f"{ut} er ikke regenerert fra ny kode")
        for inn, ut in (("eksempel-rotete.txt", "eksempel.jsonld"),
                        ("eksempel-engelsk.txt", "eksempel-engelsk.jsonld")):
            r = parse_recipe((ROOT / inn).read_text(encoding="utf-8"))
            self.assertEqual(
                json.dumps(to_jsonld(r), ensure_ascii=False, indent=2) + "\n",
                (ROOT / ut).read_text(encoding="utf-8"),
                f"{ut} er ikke regenerert fra ny kode")


class KanttilfellerTest(unittest.TestCase):
    def test_broek_med_nevner_null(self):
        with self.assertRaises(ValueError):
            parse_amount("1/0")
        r = parse_recipe("Test\nIngredienser:\n1/0 ts salt\n2 dl melk\n"
                         "Fremgangsmåte:\nBland alt.")
        self.assertTrue(any("Ugyldig mengde" in f for f in r.flags))

    def test_nummerert_steg_uten_overskrift_er_ikke_ingrediens(self):
        r = parse_recipe(
            "Cookies\n2 cups flour\n1 tsp salt\n"
            "1. Preheat the oven to 350°F.\n2. Mix everything well.")
        navn = [i.as_text() for i in r.ingredients]
        self.assertEqual(len(navn), 2)
        self.assertTrue(any("Forvarm ovnen" in s for s in r.steps))

    def test_oppskrift_overskrift_foer_ingredienser(self):
        r = parse_recipe(
            "Pizza\nOppskrift:\n500 g hvetemel\n3 dl vann\n"
            "Fremgangsmåte:\nElt deigen.")
        self.assertEqual([i.as_text() for i in r.ingredients],
                         ["500 g hvetemel", "3 dl vann"])
        self.assertEqual(r.steps, ["Elt deigen."])

    def test_bake_at_temperatur_slettes_ikke(self):
        r = parse_recipe(
            "Cookies\nIngredients:\n2 cups flour\n"
            "Instructions:\nBake @180°C for 10 minutes until golden.")
        self.assertEqual(len(r.steps), 1)
        self.assertIn("180 °C", r.steps[0])

    def test_ekte_steg_med_promo_avslutning_beholdes(self):
        r = parse_recipe(
            "Cookies\nIngredients:\n2 cups flour\n"
            "Instructions:\nBake for 10 minutes until golden. "
            "Thanks for watching!")
        self.assertEqual(len(r.steps), 1)
        self.assertIn("Stek i 10 min", r.steps[0])
        self.assertNotIn("Thanks", r.steps[0])

    def test_steketid_inne_i_fremgangsmaate_stjeles_ikke(self):
        r = parse_recipe(
            "Brød\nIngredienser:\n500 g mel\nFremgangsmåte:\n"
            "Elt deigen godt.\nSteketid: ca. 30 minutter i ovnen.\n"
            "Avkjøl på rist.")
        self.assertEqual(len(r.steps), 3)
        self.assertTrue(any(s.startswith("Steketid:") for s in r.steps))
        self.assertIsNone(r.cook_minutes)

    def test_yield_med_enhet_er_ikke_porsjoner(self):
        r = parse_recipe("Cookies\nYield: 2 dozen\nIngredients:\n2 cups flour")
        self.assertIsNone(r.portions)
        self.assertEqual(r.yield_text, "2 dusin")
        self.assertEqual(to_jsonld(r)["recipeYield"], "2 dusin")
        self.assertTrue(any("dusin" in f for f in r.flags))
        r2 = parse_recipe("Bread\nYield: 2 loaves\nIngredients:\n4 cups flour")
        self.assertEqual(r2.yield_text, "2 brød")
        r3 = parse_recipe("Soup\nServes: 4\nIngredients:\n2 cups water")
        self.assertEqual(r3.portions, 4)
        self.assertEqual(r3.yield_text, "")

    def test_norsk_metadata_gir_ikke_engelsk_flagg(self):
        r = parse_recipe(
            "Brød\nForberedelsestid: 15 minutter\nSteketid: 30 minutter\n"
            "Ingredienser:\n500 g mel\nFremgangsmåte:\nElt og stek.")
        self.assertNotIn(ENGLISH_FLAG, r.flags)
        self.assertEqual(r.prep_minutes, 15)
        self.assertEqual(r.cook_minutes, 30)
        self.assertEqual(r.total_time_text, "45 min")

    def test_norsk_bake_og_and_oversettes_ikke(self):
        r = parse_recipe(
            "And med tilbehør\n4 personer\nIngredienser:\n1 and\n"
            "500 g poteter\nFremgangsmåte:\nBake potetene i ovnen og "
            "server anden ved siden av.")
        self.assertEqual(r.language, "no")
        self.assertNotIn(ENGLISH_FLAG, r.flags)
        steg = " ".join(r.steps)
        self.assertIn("Bake potetene", steg)
        self.assertIn("anden", steg)

    def test_lang_flagg_tvinger_spraak(self):
        tekst = "Cookies\nIngredients:\n2 cups flour\nInstructions:\nMix well."
        self.assertEqual(parse_recipe(tekst, lang="en").language, "en")
        r_no = parse_recipe(tekst, lang="no")
        self.assertEqual(r_no.language, "no")
        # Med tvunget norsk kjøres ikke steg-ordlista.
        self.assertIn("Mix", " ".join(r_no.steps))

    def test_total_time_fra_prep_pluss_cook(self):
        r = parse_recipe(
            "Kake\nPrep time: 30 minutes\nCook time: 1 hour\n"
            "Ingredients:\n2 cups flour\nInstructions:\nBake it.")
        self.assertEqual(r.total_minutes, 90)
        self.assertEqual(r.total_time_text, "1 t 30 min")
        payload = mealie_payload(r)
        self.assertEqual(payload["steg_2"]["body"]["totalTime"], "1 t 30 min")
        self.assertIn("Tid: 1 t 30 min", tidy_text(r))

    def test_fl_oz_er_monotont(self):
        # 2 fl oz skal ikke bli mindre enn 1,9 fl oz.
        tekst_19, enhet_19, verdi_19 = convert_en_unit(1.9, "floz")
        tekst_20, enhet_20, verdi_20 = convert_en_unit(2.0, "floz")
        ml_19 = verdi_19 if enhet_19 == "ml" else verdi_19 * 100
        ml_20 = verdi_20 if enhet_20 == "ml" else verdi_20 * 100
        self.assertGreaterEqual(ml_20, ml_19)
        self.assertEqual((tekst_20, enhet_20), ("60", "ml"))
        forie = [convert_en_unit(x / 10, "floz") for x in range(1, 100)]
        ml = [v if u == "ml" else v * 100 for _, u, v in forie]
        self.assertEqual(ml, sorted(ml))

    def test_liten_cup_rundes_fint(self):
        tekst, enhet, verdi = convert_en_unit(0.25, "cup")
        self.assertEqual((tekst, enhet), ("0,6", "dl"))  # ikke 0,5 dl
        self.assertAlmostEqual(verdi, 0.6)

    def test_entall_flertall(self):
        self.assertEqual(convert_en_unit(1, "slice")[1], "skive")
        self.assertEqual(convert_en_unit(2, "slices")[1], "skiver")
        self.assertEqual(convert_en_unit(1, "pinch")[1], "klype")
        self.assertEqual(convert_en_unit(2, "pinches")[1], "klyper")
        self.assertEqual(convert_en_unit(1, "can")[1], "boks")
        self.assertEqual(convert_en_unit(2, "cans")[1], "bokser")
        flags = []
        self.assertEqual(parse_ingredient("1 slice cheese", flags).as_text(),
                         "1 skive ost")
        self.assertEqual(parse_ingredient("2 cans tomatoes", []).as_text(),
                         "2 bokser tomater")

    def test_enkelttommer_og_negative_temperaturer(self):
        flags = []
        self.assertIn("23 cm", normalize_text('Use a 9" pan', flags, lang="en"))
        self.assertIn("23 cm", normalize_text("Use a 9 in. pan", flags, lang="en"))
        self.assertIn("-25 °C", normalize_text("Freeze at -10°F", flags, lang="en"))
        flags2 = []
        ut = normalize_text("Frys ved -18°C", flags2, lang="no")
        self.assertIn("-18 °C", ut)
        self.assertFalse(any("Mistenkelig temperatur" in f for f in flags2))

    def test_intervall_med_desimal_i_oevre_del(self):
        flags = []
        ut = normalize_text("Bruk 1–1,5 liter vann", flags, lang="no")
        self.assertIn("1–1,5 l", ut)

    def test_saltet_smoer_gir_ikke_salt_alarm(self):
        flags = []
        parse_ingredient("100 g saltet smør", flags)
        self.assertFalse(any("Mye salt" in f for f in flags))
        flags = []
        parse_ingredient("100 g salt", flags)
        self.assertTrue(any("Mye salt" in f for f in flags))

    def test_null_mengde_flagges_paa_begge_grener(self):
        flags = []
        parse_ingredient("0 g salt", flags)
        self.assertTrue(any("Mengde 0" in f for f in flags))
        flags = []
        parse_ingredient("0 oz salt", flags)  # engelsk gren
        self.assertTrue(any("Mengde 0" in f for f in flags))
        flags = []
        parse_ingredient("10 tbsp salt", flags)  # salt-sjekk på engelsk gren
        self.assertTrue(any("Mye salt" in f for f in flags))

    def test_cup_advarsel_for_flere_toerrvarer(self):
        for linje in ("1 cup chocolate chips", "1 cup oats",
                      "1/2 cup cocoa", "2 cups havregryn"):
            flags = []
            parse_ingredient(linje, flags)
            self.assertTrue(any("cup er volum" in f for f in flags), linje)

    def test_fluid_oz_i_ingrediens(self):
        for linje in ("4 fl oz milk", "4 fluid oz milk",
                      "4 fluid ounces milk"):
            ing = parse_ingredient(linje, [])
            self.assertEqual(ing.unit, "dl", linje)
            self.assertEqual(ing.name, "melk", linje)

    def test_desimalkomma_regel(self):
        self.assertEqual(format_amount(1.5, "dl"), "1,5")
        self.assertEqual(format_amount(1.5, "ss"), "1 1/2")
        self.assertEqual(format_amount(0.5, "ts"), "1/2")
        self.assertEqual(format_amount(2.5, "kg"), "2,5")
        ing = parse_ingredient("1,5 dl tomatsaus", [])
        self.assertEqual(ing.as_text(), "1,5 dl tomatsaus")
        # Hele tall med nuller skal ikke strippes (60 ml, 100 g).
        self.assertEqual(oppskrift.fmt_dec(60, 0), "60")
        self.assertEqual(convert_en_unit(3.5, "oz")[:2], ("100", "g"))

    def test_engelsk_enhet_i_fritekst_flagges(self):
        flags = []
        ut = normalize_text("Tilsett 2 cups mel og rør", flags, lang="no")
        self.assertIn("4,75 dl", ut)
        self.assertIn(ENGLISH_FLAG, flags)
        flags = []
        normalize_text("Tilsett 100 cups mel", flags, lang="no")
        self.assertTrue(any("Mistenkelig stor mengde" in f for f in flags))

    def test_validate_jsonld_varigheter(self):
        basis = {"@context": "https://schema.org", "@type": "Recipe",
                 "name": "X", "recipeIngredient": ["1 egg"],
                 "recipeInstructions": [{"@type": "HowToStep", "text": "Gjør."}]}
        feil, _ = validate_jsonld(dict(basis, totalTime="PT"))
        self.assertTrue(any("totalTime" in f for f in feil))
        feil, _ = validate_jsonld(dict(basis, prepTime="PT", cookTime="abc"))
        self.assertTrue(any("prepTime" in f for f in feil))
        self.assertTrue(any("cookTime" in f for f in feil))
        feil, _ = validate_jsonld(
            dict(basis, totalTime="PT1H30M", prepTime="PT15M",
                 cookTime="PT1H"))
        self.assertEqual(feil, [])


class SisteRundeTest(unittest.TestCase):
    """Regresjonstester for siste avgrensede feilrettingsrunde."""

    def test_intervall_med_blandede_enheter(self):
        # Begge enhetene skrives ut; aldri tall fra én enhet med
        # benevning fra en annen («60–1,2 dl» / «30–1,42 kg»).
        ing = parse_ingredient("2–4 fl oz milk", [])
        self.assertEqual(ing.as_text(), "60 ml–1,2 dl melk")
        ing = parse_ingredient("1–50 oz flour", [])
        self.assertEqual(ing.as_text(), "30 g–1,42 kg hvetemel")
        # Samme enhet i begge ender skrives fortsatt én gang.
        ing = parse_ingredient("2-4 cups flour", [])
        self.assertEqual(ing.as_text(), "4,75–9,5 dl hvetemel")

    def test_korte_steg_med_promo_hale_beholdes(self):
        r = parse_recipe(
            "Cookies\nIngredients:\n2 cups flour\nInstructions:\n"
            "Mix well. Thanks for watching!\nServe hot. Subscribe!")
        self.assertEqual(r.steps, ["Bland godt.", "Server varm."])
        self.assertTrue(any("Fjernet promo-del" in f for f in r.flags))
        # Rene promo-smuler fjernes fortsatt.
        r = parse_recipe(
            "Cookies\nIngredients:\n2 cups flour\nInstructions:\n"
            "Mix well.\n@someone more\nLink in bio for recipe")
        self.assertEqual(r.steps, ["Bland godt."])

    def test_naken_artikkel_odelegger_ikke(self):
        flags = []
        ut = normalize_text("Vitamin A and Grade A eggs", flags, lang="en")
        self.assertIn("Vitamin A", ut)
        self.assertIn("Grade A egg", ut)
        self.assertNotIn("Vitamin en", ut)
        self.assertNotIn("Grade en", ut)
        # «a glass» blir ikke «en glass» av en naken a-regel.
        ut = normalize_text("Pour into a glass", [], lang="en")
        self.assertNotIn("en glass", ut)
        # Flerordsfrasene virker fortsatt.
        ut = normalize_text(
            "Line a baking sheet with parchment paper", [], lang="en")
        self.assertIn("kle en stekeplate med bakepapir", ut)

    def test_serves_makes_yield_intervall_og_restfrase(self):
        r = parse_recipe("Soup\nServes: 4-6\nIngredients:\n2 cups water")
        self.assertEqual(r.yield_text, "4–6 porsjoner")
        self.assertEqual(r.yield_display, "4–6 porsjoner")
        self.assertEqual(to_jsonld(r)["recipeYield"], "4–6 porsjoner")
        self.assertIn("Gir: 4–6 porsjoner", tidy_text(r))
        payload = mealie_payload(r)
        self.assertEqual(payload["steg_2"]["body"]["recipeYield"],
                         "4–6 porsjoner")
        r = parse_recipe("Muffins\nMakes: 10-12 muffins\n"
                         "Ingredients:\n2 cups flour")
        self.assertIsNone(r.portions)
        self.assertEqual(r.yield_text, "10–12 muffins")
        self.assertTrue(any("10–12 muffins" in f for f in r.flags))
        r = parse_recipe("Cookies\nYield: 2 dozen cookies\n"
                         "Ingredients:\n2 cups flour")
        self.assertIsNone(r.portions)
        self.assertEqual(r.yield_text, "2 dusin kjeks")
        # Norsk intervall kuttes heller ikke til øvre tall.
        r = parse_recipe("Suppe\n4–6 porsjoner\nIngredienser:\n1 l vann")
        self.assertEqual(r.yield_text, "4–6 porsjoner")

    def test_tommer_med_bindestrek(self):
        self.assertIn("23 cm", normalize_text("Use a 9-inch pan", [],
                                              lang="en"))
        self.assertIn("23 x 33 cm",
                      normalize_text("Use a 9x13-inch pan", [], lang="en"))
        # Intervall i tommer konverteres i begge ender.
        ut = normalize_text("9–10 inches", [], lang="en")
        self.assertEqual(ut, "23–25,5 cm")

    def test_hovedtemperatur_prioriterer_ovn(self):
        r = parse_recipe(
            "Kake\nIngredienser:\n500 g mel\nFremgangsmåte:\n"
            "Frys ved -18 °C i en time.\nStek på 200 °C i 30 minutter.")
        self.assertEqual(r.temperature, "200 °C")
        # Uten ovnssteg brukes første temperatur >= 50 °C …
        r = parse_recipe(
            "Kake\nIngredienser:\n500 g mel\nFremgangsmåte:\n"
            "Kjøl ved 4 °C.\nVarm opp til 180 °C.")
        self.assertEqual(r.temperature, "180 °C")
        # … og ellers første treff.
        r = parse_recipe(
            "Is\nIngredienser:\n5 dl fløte\nFremgangsmåte:\n"
            "Frys ved -18 °C.")
        self.assertEqual(r.temperature, "-18 °C")

    def test_kjol_og_romtemperatur_flagges_ikke(self):
        for tekst in ("Kjøl ved 4 °C", "Hev ved 20 °C", "Frys ved -18 °C"):
            flags = []
            normalize_text(tekst, flags, lang="no")
            self.assertFalse(
                any("Mistenkelig temperatur" in f for f in flags), tekst)
        flags = []
        normalize_text("Stek ved 350 °C", flags, lang="no")
        self.assertTrue(any("Mistenkelig temperatur" in f for f in flags))

    def test_salt_som_adjektiv_gir_ikke_alarm(self):
        for linje in ("3 ss salt soyasaus", "100 g salt kjøtt"):
            flags = []
            parse_ingredient(linje, flags)
            self.assertFalse(any("Mye salt" in f for f in flags), linje)
        for linje in ("3 ss salt", "3 ss fint salt", "100 g havsalt",
                      "100 g flaksalt"):
            flags = []
            parse_ingredient(linje, flags)
            self.assertTrue(any("Mye salt" in f for f in flags), linje)

    def test_tom_public_url_i_miljoeet_tommer_config(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({
                "base_url": "http://fra-fil:1", "api_key": "fil-nokkel",
                "public_url": "http://fra-fil:2"}), encoding="utf-8")
            # Eksplisitt tom MEALIE_PUBLIC_URL tømmer filverdien.
            cfg = load_mealie_config(
                config_path=cfg_path, environ={"MEALIE_PUBLIC_URL": ""})
            self.assertEqual(cfg["public_url"], "")
            # Uten miljøvariabel brukes filverdien som før.
            cfg = load_mealie_config(config_path=cfg_path, environ={})
            self.assertEqual(cfg["public_url"], "http://fra-fil:2")
            # Tom påkrevd variabel faller tilbake til filen (brytes ikke).
            cfg = load_mealie_config(
                config_path=cfg_path,
                environ={"MEALIE_BASE_URL": "", "MEALIE_API_KEY": ""})
            self.assertEqual(cfg["base_url"], "http://fra-fil:1")
            self.assertEqual(cfg["api_key"], "fil-nokkel")

    def test_serve_content_length_statuskoder(self):
        # Innebygd --serve i egen prosess på localhost (ingen eksterne
        # kall): negativ Content-Length -> 400, for stor -> 413.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, "-c", f"import oppskrift; oppskrift.serve({port})"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                try:
                    with socket.create_connection(("127.0.0.1", port),
                                                  timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                self.fail("serve() startet ikke på localhost")

            def raw(content_length):
                with socket.create_connection(("127.0.0.1", port),
                                              timeout=5) as s:
                    s.sendall(
                        b"POST / HTTP/1.1\r\nHost: localhost\r\n"
                        b"Content-Type: application/x-www-form-urlencoded\r\n"
                        b"Content-Length: " + content_length +
                        b"\r\nConnection: close\r\n\r\n")
                    svar = b""
                    while True:
                        del_ = s.recv(4096)
                        if not del_:
                            break
                        svar += del_
                return svar.decode("utf-8", "replace")

            svar = raw(b"-5")
            self.assertIn(" 400 ", svar.splitlines()[0])
            self.assertIn("Ugyldig Content-Length.", svar)
            svar = raw(str(oppskrift.MAX_BODY + 1).encode())
            self.assertIn(" 413 ", svar.splitlines()[0])
        finally:
            proc.terminate()
            proc.wait(timeout=5)


class MockMealie:
    """Lokal mock av Mealie-API-et. Registrerer alle kall."""

    def __init__(self, create_body='"test-oppskrift"', create_status=201,
                 update_status=200, update_body='{"ok": true}',
                 image_status=200):
        self.create_body = create_body
        self.create_status = create_status
        self.update_status = update_status
        self.update_body = update_body
        self.image_status = image_status
        self.calls = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _svar(self, status, body):
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _registrer(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length) if length else b""
                mock.calls.append((self.command, self.path, body))

            def do_POST(self):
                self._registrer()
                if self.path.endswith("/image"):
                    self._svar(mock.image_status, '{"ok": true}')
                else:
                    self._svar(mock.create_status, mock.create_body)

            def do_PUT(self):
                self._registrer()
                if self.path.endswith("/image"):
                    self._svar(mock.image_status, '{"ok": true}')
                else:
                    self._svar(mock.update_status, mock.update_body)

            def do_PATCH(self):
                self._registrer()
                self._svar(mock.update_status, mock.update_body)

            def do_DELETE(self):
                self._registrer()
                self._svar(200, '{"ok": true}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


BODY = {"name": "Test oppskrift", "description": "",
        "recipeIngredient": [{"note": "1 egg"}],
        "recipeInstructions": [{"title": "", "text": "Bland."}]}
TOKEN = "hemmelig-test-token-skal-aldri-logges"


class MealieMockTest(unittest.TestCase):
    def test_slug_som_streng(self):
        with MockMealie(create_body='"min-slug"') as mock:
            slug, url = mealie_send_recipe(
                mock.base + "/", TOKEN, BODY)  # avsluttende / strippes
        self.assertEqual(slug, "min-slug")
        self.assertEqual(url, f"{mock.base}/g/home/r/min-slug")
        self.assertEqual([c[0] for c in mock.calls], ["POST", "PUT"])
        self.assertEqual(mock.calls[1][1], "/api/recipes/min-slug")

    def test_slug_som_dict_og_gruppe_og_public_url(self):
        with MockMealie(create_body='{"slug": "dict-slug"}') as mock:
            slug, url = mealie_send_recipe(
                mock.base, TOKEN, BODY, group="familien",
                public_url="http://100.64.0.1:9925/",
                update_method="PATCH")
        self.assertEqual(slug, "dict-slug")
        self.assertEqual(url, "http://100.64.0.1:9925/g/familien/r/dict-slug")
        self.assertEqual([c[0] for c in mock.calls], ["POST", "PATCH"])

    def test_slug_url_encodes(self):
        with MockMealie(create_body='"slug med mellomrom/æ"') as mock:
            mealie_send_recipe(mock.base, TOKEN, BODY)
        self.assertEqual(mock.calls[1][1],
                         "/api/recipes/slug%20med%20mellomrom%2F%C3%A6")

    def test_rollback_ved_feilet_update(self):
        with MockMealie(update_status=500,
                        update_body='{"detail": "boom"}') as mock:
            with self.assertRaises(MealieError) as ctx:
                mealie_send_recipe(mock.base, TOKEN, BODY)
        self.assertEqual([c[0] for c in mock.calls],
                         ["POST", "PUT", "DELETE"])
        self.assertIn("rollback", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_http200_med_ugyldig_json(self):
        with MockMealie(create_body="<html>proxy-feil</html>") as mock:
            with self.assertRaises(MealieError) as ctx:
                mealie_send_recipe(mock.base, TOKEN, BODY)
        self.assertIn("ugyldig JSON", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_ugyldig_json_i_update_gir_rollback(self):
        with MockMealie(update_body="<html>ikke json</html>") as mock:
            with self.assertRaises(MealieError):
                mealie_send_recipe(mock.base, TOKEN, BODY)
        self.assertEqual([c[0] for c in mock.calls],
                         ["POST", "PUT", "DELETE"])

    def test_ingen_kontakt_gir_lesbar_feil_uten_token(self):
        # Port 1 på localhost: ingenting lytter der.
        with self.assertRaises(MealieError) as ctx:
            mealie_send_recipe("http://127.0.0.1:1", TOKEN, BODY, timeout=2)
        self.assertIn("Fikk ikke kontakt", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_config_miljoe_overstyrer_fil(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({
                "base_url": "http://fra-fil:1/", "api_key": "fil-nokkel",
                "group": "filgruppe", "update_method": "PATCH"}),
                encoding="utf-8")
            cfg = load_mealie_config(
                config_path=cfg_path,
                environ={"MEALIE_BASE_URL": "http://fra-miljoe:2/",
                         "MEALIE_API_KEY": "miljoe-nokkel"})
        self.assertEqual(cfg["base_url"], "http://fra-miljoe:2")
        self.assertEqual(cfg["api_key"], "miljoe-nokkel")
        self.assertEqual(cfg["group"], "filgruppe")
        self.assertEqual(cfg["update_method"], "PATCH")

    def test_ugyldig_update_method(self):
        with self.assertRaises(MealieError):
            mealie_send_recipe("http://127.0.0.1:1", TOKEN, BODY,
                               update_method="POST")


class WebAppTest(unittest.TestCase):
    """web/app.py mot lokal server på ephemeral port. Ingen eksterne kall:
    Mealie-adressen peker på mocken i send-testen."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, path, body, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", path, body=body,
                     headers={"Content-Type": ctype})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def post_json(self, path, obj):
        status, data = self.post(path, json.dumps(obj).encode())
        return status, json.loads(data)

    def test_helse_og_forside(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/helse")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(resp.read())["ok"])
        conn.request("GET", "/")
        resp = conn.getresponse()
        side = resp.read().decode("utf-8")
        conn.close()
        self.assertEqual(resp.status, 200)
        # XSS-fikser og frontend-forbedringer er på plass i siden.
        self.assertNotIn("innerHTML", side)
        self.assertIn("textContent", side)
        self.assertIn("execCommand", side)          # clipboard-fallback
        self.assertIn("Kopier JSON-LD", side)
        self.assertIn('id="forberedelse"', side)    # redigerbar prep
        self.assertIn('id="steketid"', side)        # redigerbar cook
        self.assertIn("localStorage.removeItem", side)
        # yieldTekst: intervall uten enhet får «porsjoner», tekst med
        # enhet («4–6 porsjoner», «2 dusin kjeks») beholdes uendret.
        self.assertIn(r"/^\d+(?:\s*[-–—]\s*\d+)?$/", side)

    def test_konverter(self):
        status, d = self.post_json("/api/konverter", {
            "tekst": (ROOT / "eksempel-engelsk.txt").read_text(encoding="utf-8"),
            "tittel": "", "lang": "auto"})
        self.assertEqual(status, 200)
        self.assertEqual(d["porsjoner"], "24")
        self.assertEqual(d["forberedelse"], "15 min")
        self.assertEqual(d["tid"], "25 min")
        self.assertNotIn("jsonld", d)  # ubrukte felter er fjernet

    def test_konverter_validering(self):
        self.assertEqual(self.post_json("/api/konverter",
                                        {"tekst": 123})[0], 400)
        self.assertEqual(self.post_json("/api/konverter",
                                        {"tekst": "x", "tittel": 5})[0], 400)
        self.assertEqual(self.post_json("/api/konverter",
                                        {"tekst": "x", "lang": "fr"})[0], 400)
        self.assertEqual(self.post_json("/api/konverter",
                                        ["ikke", "objekt"])[0], 400)
        self.assertEqual(self.post("/api/konverter", b"{ugyldig json")[0], 400)
        self.assertEqual(self.post("/api/konverter", b"\xff\xfe\x00")[0], 400)

    def test_send_mealie_validering(self):
        self.assertEqual(self.post_json("/api/send-mealie",
                                        {"token": 123, "oppskrift": {}})[0],
                         400)
        self.assertEqual(self.post_json("/api/send-mealie",
                                        {"token": "x",
                                         "oppskrift": "ikke-objekt"})[0], 400)
        self.assertEqual(self.post_json("/api/send-mealie",
                                        {"token": "", "oppskrift": {}})[0],
                         400)

    def test_konverter_yield_intervall_og_enhet(self):
        # yield_text/porsjonsintervall kuttes ikke og får ikke dobbel
        # «porsjoner» på vei til UI-et (mealieJson bruker yieldTekst).
        status, d = self.post_json("/api/konverter", {
            "tekst": "Soup\nServes: 4-6\nIngredients:\n2 cups water\n"
                     "Instructions:\nBoil it.", "tittel": "", "lang": "auto"})
        self.assertEqual(status, 200)
        self.assertEqual(d["porsjoner"], "4–6 porsjoner")
        status, d = self.post_json("/api/konverter", {
            "tekst": "Cookies\nYield: 2 dozen cookies\n"
                     "Ingredients:\n2 cups flour\nInstructions:\nBake.",
            "tittel": "", "lang": "auto"})
        self.assertEqual(status, 200)
        self.assertEqual(d["porsjoner"], "2 dusin kjeks")

    def raw_post(self, content_length):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"POST /api/konverter HTTP/1.1\r\nHost: localhost\r\n"
                      b"Content-Type: application/json\r\n"
                      b"Content-Length: " + content_length +
                      b"\r\nConnection: close\r\n\r\n")
            svar = b""
            while True:
                del_ = s.recv(4096)
                if not del_:
                    break
                svar += del_
        return svar.decode("utf-8", "replace")

    def test_content_length_abc_og_for_stor_body(self):
        svar = self.raw_post(b"abc")
        self.assertIn(" 400 ", svar.splitlines()[0])
        svar = self.raw_post(str(web_app.MAX_BODY + 1).encode())
        self.assertIn(" 413 ", svar.splitlines()[0])

    def test_negativ_content_length(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"POST /api/konverter HTTP/1.1\r\nHost: localhost\r\n"
                      b"Content-Type: application/json\r\n"
                      b"Content-Length: -5\r\nConnection: close\r\n\r\n")
            svar = s.recv(4096).decode("utf-8", "replace")
        self.assertIn("400", svar.splitlines()[0])

    def test_send_til_mock_mealie(self):
        with MockMealie(create_body='"web-slug"') as mock:
            gammel = web_app.MEALIE_BASE
            web_app.MEALIE_BASE = mock.base
            try:
                status, d = self.post_json("/api/send-mealie", {
                    "token": TOKEN, "oppskrift": BODY})
            finally:
                web_app.MEALIE_BASE = gammel
        self.assertEqual(status, 200)
        self.assertEqual(d["slug"], "web-slug")
        self.assertEqual(d["url"], f"{mock.base}/g/home/r/web-slug")
        self.assertNotIn(TOKEN, json.dumps(d))

    def test_send_videresender_public_url_gruppe_og_metode(self):
        # MEALIE_PUBLIC_URL / MEALIE_GROUP / MEALIE_UPDATE_METHOD skal
        # nå mealie_send_recipe: PATCH mot mock, gruppe og public URL
        # i den returnerte visningslenken.
        with MockMealie(create_body='"web-slug"') as mock:
            gamle = (web_app.MEALIE_BASE, web_app.MEALIE_PUBLIC_URL,
                     web_app.MEALIE_GROUP, web_app.MEALIE_UPDATE_METHOD)
            web_app.MEALIE_BASE = mock.base
            web_app.MEALIE_PUBLIC_URL = "http://100.64.0.1:9925"
            web_app.MEALIE_GROUP = "familien"
            web_app.MEALIE_UPDATE_METHOD = "PATCH"
            try:
                status, d = self.post_json("/api/send-mealie", {
                    "token": TOKEN, "oppskrift": BODY})
            finally:
                (web_app.MEALIE_BASE, web_app.MEALIE_PUBLIC_URL,
                 web_app.MEALIE_GROUP,
                 web_app.MEALIE_UPDATE_METHOD) = gamle
        self.assertEqual(status, 200)
        self.assertEqual([c[0] for c in mock.calls], ["POST", "PATCH"])
        self.assertEqual(d["url"],
                         "http://100.64.0.1:9925/g/familien/r/web-slug")
        self.assertNotIn(TOKEN, json.dumps(d))

    def test_send_med_bilde_url(self):
        with MockMealie(create_body='"web-slug"') as mock:
            gammel = web_app.MEALIE_BASE
            web_app.MEALIE_BASE = mock.base
            try:
                status, d = self.post_json("/api/send-mealie", {
                    "token": TOKEN, "oppskrift": BODY,
                    "bildeUrl": "https://example.com/rett.jpg"})
            finally:
                web_app.MEALIE_BASE = gammel
        self.assertEqual(status, 200)
        self.assertIn("Bildet er lagt på", d["bilde"])
        self.assertEqual([c[0] for c in mock.calls], ["POST", "PUT", "POST"])
        self.assertEqual(mock.calls[2][1], "/api/recipes/web-slug/image")
        self.assertIn(b"example.com/rett.jpg", mock.calls[2][2])

    def test_send_med_bildefil_og_bildefeil_beholder_oppskrift(self):
        import base64 as b64
        with MockMealie(create_body='"web-slug"', image_status=500) as mock:
            gammel = web_app.MEALIE_BASE
            web_app.MEALIE_BASE = mock.base
            try:
                status, d = self.post_json("/api/send-mealie", {
                    "token": TOKEN, "oppskrift": BODY,
                    "bildeFil": {"base64": b64.b64encode(b"\xff\xd8fake").decode(),
                                 "extension": "jpg"}})
            finally:
                web_app.MEALIE_BASE = gammel
        # Oppskriften er lagret selv om bildet feilet; ingen rollback.
        self.assertEqual(status, 200)
        self.assertIn("lagret uten bilde", d["bilde"])
        self.assertEqual([c[0] for c in mock.calls], ["POST", "PUT", "PUT"])
        self.assertIn(b"fake", mock.calls[2][2])
        self.assertNotIn(TOKEN, json.dumps(d))

    def test_send_med_ugyldig_bilde_gir_400(self):
        status, d = self.post_json("/api/send-mealie", {
            "token": TOKEN, "oppskrift": BODY,
            "bildeFil": {"base64": "!!!ikke-base64!!!", "extension": "jpg"}})
        self.assertEqual(status, 400)

    def test_send_feil_lekker_ikke_token(self):
        with MockMealie(update_status=401,
                        update_body='{"detail": "unauthorized"}') as mock:
            gammel = web_app.MEALIE_BASE
            web_app.MEALIE_BASE = mock.base
            try:
                status, d = self.post_json("/api/send-mealie", {
                    "token": TOKEN, "oppskrift": BODY})
            finally:
                web_app.MEALIE_BASE = gammel
        self.assertEqual(status, 502)
        self.assertNotIn(TOKEN, json.dumps(d))
        self.assertEqual([c[0] for c in mock.calls],
                         ["POST", "PUT", "DELETE"])


class PromoOgOrdlisteTest(unittest.TestCase):
    """Fanget live 1. januar 2027: «Full video at» ble hengende igjen
    i beskrivelsen, og vanlige stegord manglet i ordlista."""

    TEKST = """Mac and cheese
Ultimate comfort food for busy weeknights! Full video at https://example.com/video #macandcheese
Serves: 4-6
Ingredients:
- 1 lb elbow macaroni
- 1/2 cup breadcrumbs
- black pepper, to taste
Instructions:
1. Grease a 9x13-inch baking pan.
2. Cook macaroni in salted water until almost tender, then drain and set aside.
3. Melt butter in a large saucepan, add garlic and stir for 1 min.
4. Whisk in flour, then slowly pour in milk until smooth.
5. Stir in cheese until melted. Top with breadcrumbs drizzled with olive oil.
6. Bake at 375°F until golden and bubbling.
7. Serve hot. Thanks for watching!
8. Store leftovers at 4°C for up to 3 days."""

    def test_full_video_fjernes_fra_beskrivelse(self):
        r = oppskrift.parse_recipe(self.TEKST)
        self.assertNotIn("Full video", r.description)
        self.assertIn("Ultimate comfort food", r.description)

    def test_vanlige_stegord_oversettes(self):
        r = oppskrift.parse_recipe(self.TEKST)
        steg = " ".join(r.steps)
        self.assertIn("Smør en 23 x 33 cm stekeform", steg)
        self.assertIn("i saltet vann til den er nesten mør", steg)
        self.assertIn("hell av vannet og sett til side", steg)
        self.assertIn("Smelt smør i en stor kjele", steg)
        self.assertIn("Visp inn hvetemel", steg)
        self.assertIn("hell sakte i melk", steg)
        self.assertIn("til det er smeltet", steg)
        self.assertIn("topp med brødsmuler rislet med olivenolje", steg)
        self.assertIn("ved 190 °C", steg)
        self.assertIn("bobler", steg)
        self.assertIn("Server varm", steg)
        self.assertIn("Oppbevar rester ved 4 °C i opptil 3 dager", steg)

    def test_ingrediensord_oversettes(self):
        r = oppskrift.parse_recipe(self.TEKST)
        navn = [i.name for i in r.ingredients]
        self.assertIn("makaroni", navn)
        self.assertIn("brødsmuler", navn)
        self.assertTrue(any("svart pepper" in n and "etter smak" in n
                            for n in navn), navn)


if __name__ == "__main__":
    unittest.main()
