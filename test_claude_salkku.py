"""claude_salkku.py: jakauman jasennys ja validointi (fail closed), kulusuodatin, vanhentunut jakauma, lahteen valinta."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta

import claude_salkku as cs
import rajat
import salkku
from test_k3 import ALKU, S, markkina

TANAAN = date(2026, 12, 21)


def kirjoita(polku, sisalto):
    with open(polku, "w", encoding="utf-8") as f:
        f.write(sisalto)


def lue(polku):
    with open(polku, encoding="utf-8") as f:
        return f.read()


def teksti(**muutos):
    d = {"versio": 1, "salkku": "claude", "paatetty": "2026-01-01", "paattaja": "pilvi-Claude",
         "painot": {"BTCUSDT": 0.10, "ETHUSDT": 0.05}}
    d.update(muutos)
    return json.dumps(d)


def jakauma(painot, paatetty=ALKU - timedelta(days=1)):
    return {"paatetty": paatetty, "painot": painot, "sha": "testi"}


class JasennysTesti(unittest.TestCase):
    def test_kelvollinen(self):
        j = cs.jasenna(teksti(), tanaan=TANAAN)
        self.assertEqual(j["paatetty"], date(2026, 1, 1))
        self.assertEqual(j["painot"], {"BTCUSDT": 0.10, "ETHUSDT": 0.05})
        self.assertEqual(len(j["sha"]), 12)

    def test_tyhja_painot_on_kaikki_kateista(self):
        self.assertEqual(cs.jasenna(teksti(painot={}), tanaan=TANAAN)["painot"], {})

    def test_summa_tasan_yksi_kelpaa(self):
        p = {"BTCUSDT": 0.5, "ETHUSDT": 0.5}
        self.assertEqual(cs.jasenna(teksti(painot=p), tanaan=TANAAN)["painot"], p)

    def test_virheelliset_hylataan(self):
        huonot = [
            "", "[]", "{", "null", teksti(painot=[["BTCUSDT", 0.1]]),
            teksti(painot={"BTCUSDT": 0.6, "ETHUSDT": 0.5}),            # summa > 1
            teksti(painot={"BTCUSDT": -0.1}), teksti(painot={"BTCUSDT": 1.5}),
            teksti(painot={"BTCUSDT": True}), teksti(painot={"BTCUSDT": "0.1"}), teksti(painot={"BTCUSDT": None}),
            teksti(painot={"FOOUSDT": 0.1}),                              # tuntematon kolikko
            teksti(painot={"btcusdt": 0.1}), teksti(painot={"BTC": 0.1}), teksti(painot={"USDC": 0.5}),
            teksti(versio=2), teksti(versio=True), teksti(salkku="pro"), teksti(paatetty="21.12.2026"),
            teksti(paatetty="2026-02-30"), teksti(paatetty="2026-12-23"),  # tulevaisuudessa (> tanaan + 1)
            teksti(perustelu=["x"]), teksti(perustelu="x" * (cs.MAX_PERUSTELU + 1)),
            teksti(ylimaarainen=1),                                       # tuntematon kentta
            json.dumps({"versio": 1, "salkku": "claude", "paatetty": "2026-01-01"}),   # painot puuttuu
            '{"versio": 1, "salkku": "claude", "paatetty": "2026-01-01", "painot": {"BTCUSDT": NaN}}',
            '{"versio": 1, "salkku": "claude", "paatetty": "2026-01-01", "painot": {"BTCUSDT": Infinity}}',
            '{"versio": 1, "salkku": "claude", "paatetty": "2026-01-01", "painot": {"BTCUSDT": 0.1, "BTCUSDT": 0.2}}',
            b"\xff\xfe", b"{" + b" " * cs.MAX_KOKO + b"}",
        ]
        for h in huonot:
            with self.assertRaises(cs.Jakaumavirhe, msg=repr(h)[:80]):
                cs.jasenna(h, tanaan=TANAAN)

    def test_huomenna_kelpaa_aikavyohykevara(self):
        cs.jasenna(teksti(paatetty="2026-12-22"), tanaan=TANAAN)

    def test_esimerkkitiedosto_kelpaa(self):
        polku = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jakauma", "esimerkki.json")
        j, v = cs.lue_tiedosto(polku, tanaan=TANAAN)
        self.assertIsNone(v)
        self.assertTrue(j["painot"])

    def test_tarkista_komento(self):
        with tempfile.TemporaryDirectory() as d:
            ok, huono = os.path.join(d, "ok.json"), os.path.join(d, "huono.json")
            kirjoita(ok, teksti())
            kirjoita(huono, teksti(painot={"FOOUSDT": 0.1}))
            self.assertEqual(cs.main(["--tarkista", ok]), 0)
            self.assertEqual(cs.main(["--tarkista", huono]), 2)
            self.assertEqual(cs.main(["--tarkista", os.path.join(d, "puuttuu.json")]), 2)


def ajo(jakaumat, hinnat=None, universumi=S):
    """jakaumat: lista paivakohtaisia jakaumia (tai None). Palauttaa [(sim, tila, huom)] ja kannan."""
    pv = len(jakaumat) + 2
    mk = markkina(hinnat or {s: [(100, 100)] * pv for s in S})
    con = salkku.avaa(":memory:")
    ulos = []
    for i, j in enumerate(jakaumat):
        ulos.append(cs.aja_paiva(con, mk, ALKU + timedelta(days=i), j, set(universumi)))
    return ulos, con


class PaivaajoTesti(unittest.TestCase):
    def test_alkupaoma_sama_kuin_flash_ja_pro(self):
        _, con = ajo([None])
        self.assertEqual(float(salkku._hae(con, "alkupaoma")), rajat.ALKUPAOMA)

    def test_tasapainottaa_tavoitteeseen(self):
        (r,), con = ajo([jakauma({"BTCUSDT": 0.10, "ETHUSDT": 0.05})])
        sim, tila, _ = r
        self.assertEqual(tila, "ok")
        self.assertEqual(sorted((k[1], k[2]) for k in sim["kaupat"]), [("BTCUSDT", "BUY"), ("ETHUSDT", "BUY")])
        nyky = cs.nykypainot(con, markkina({s: [(100, 100)] * 3 for s in S}), ALKU + timedelta(days=1))
        self.assertAlmostEqual(nyky["BTCUSDT"], 0.10, places=2)
        self.assertAlmostEqual(nyky["ETHUSDT"], 0.05, places=2)

    def test_kulusuodatin_pieni_poikkeama_ei_kauppaa(self):
        j1 = jakauma({"BTCUSDT": 0.10})
        j2 = jakauma({"BTCUSDT": 0.14})                  # +4 %-yks <= 5 -> ei kauppaa
        t, _ = ajo([j1, j2, j2])
        self.assertTrue(t[0][0]["kaupat"])
        self.assertEqual([x[1] for x in t[1:]], ["kynnys", "kynnys"])
        self.assertEqual([x[0]["kaupat"] for x in t[1:]], [[], []])

    def test_kulusuodatin_iso_poikkeama_kauppaa(self):
        t, _ = ajo([jakauma({"BTCUSDT": 0.10}), jakauma({"BTCUSDT": 0.0, "ETHUSDT": 0.10})])
        self.assertEqual(t[1][1], "ok")
        self.assertEqual(sorted((k[1], k[2]) for k in t[1][0]["kaupat"]), [("BTCUSDT", "SELL"), ("ETHUSDT", "BUY")])

    def test_kulusuodatin_hintojen_ajautuma(self):
        # BTC kaksinkertaistuu: 10 % -> ~18 %, poikkeama > 5 -> tasapainotus takaisin kohti 10 %:a (myynti)
        hinnat = {"BTCUSDT": [(100, 100), (200, 200), (200, 200), (200, 200)], "ETHUSDT": [(100, 100)] * 4,
                  "SOLUSDT": [(100, 100)] * 4}
        j = jakauma({"BTCUSDT": 0.10})
        t, _ = ajo([j, j], hinnat)
        self.assertEqual(t[1][1], "ok")
        self.assertEqual([(k[1], k[2]) for k in t[1][0]["kaupat"]], [("BTCUSDT", "SELL")])

    def test_kynnys_vertaa_riskivahdin_rajaamaan_tavoitteeseen(self):
        # 0,5 rajataan MAX_POSITIO:on: toisena paivana ei saa syntya turhaa kauppaa
        j = jakauma({"BTCUSDT": 0.5})
        t, _ = ajo([j, j])
        self.assertEqual(t[1][1], "kynnys")
        self.assertEqual(t[1][0]["kaupat"], [])

    def test_virheellinen_jakauma_ei_kauppoja_positiot_pysyvat(self):
        t, con = ajo([jakauma({"BTCUSDT": 0.10}), None, None])
        self.assertEqual([x[1] for x in t[1:]], ["virhe", "virhe"])
        self.assertEqual([x[0]["kaupat"] for x in t[1:]], [[], []])
        self.assertIn("BTCUSDT", salkku.positiot(con))

    def test_virhe_alussa_pysyy_kateisena(self):
        t, con = ajo([None])
        self.assertEqual(t[0][1], "virhe")
        self.assertEqual(t[0][0]["kaupat"], [])
        self.assertEqual(salkku.positiot(con), {})

    def test_vanhentunut_pidetaan_ei_ostoja(self):
        vanha = ALKU - timedelta(days=cs.MAX_IKA_PV)       # paiva 0: ika 9 = viela kelpaa, paiva 1: ika 10 = vanha
        t, con = ajo([jakauma({"BTCUSDT": 0.10}, vanha), jakauma({"BTCUSDT": 0.0, "ETHUSDT": 0.15}, vanha)])
        self.assertEqual(t[0][1], "ok")
        self.assertEqual(t[1][1], "vanha")
        self.assertEqual(t[1][0]["kaupat"], [])
        self.assertIn("BTCUSDT", salkku.positiot(con))
        self.assertNotIn("ETHUSDT", salkku.positiot(con))
        self.assertTrue(any("vanhentunut" in h for h in t[1][2]))

    def test_ei_voimassa_ennen_paatospaivan_jalkeista_paivaa(self):
        t, con = ajo([jakauma({"BTCUSDT": 0.10}, ALKU), jakauma({"BTCUSDT": 0.10}, ALKU)])
        self.assertEqual(t[0][1], "ei_voimassa")
        self.assertEqual(t[0][0]["kaupat"], [])
        self.assertEqual(t[1][1], "ok")
        self.assertTrue(t[1][0]["kaupat"])

    def test_universumista_pudonnut_pieni_omistus_myydaan_kynnyksesta_huolimatta(self):
        j = jakauma({"BTCUSDT": 0.10, "SOLUSDT": 0.03})
        mk = markkina({s: [(100, 100)] * 4 for s in S})
        con = salkku.avaa(":memory:")
        cs.aja_paiva(con, mk, ALKU, j, set(S))
        sim, tila, huom = cs.aja_paiva(con, mk, ALKU + timedelta(days=1), j, {"BTCUSDT", "ETHUSDT"})
        self.assertEqual(tila, "ok")
        self.assertEqual([(k[1], k[2]) for k in sim["kaupat"]], [("SOLUSDT", "SELL")])
        self.assertNotIn("SOLUSDT", salkku.positiot(con))

    def test_universumin_ulkopuolinen_jatetaan_pois(self):
        t, _ = ajo([jakauma({"BTCUSDT": 0.10, "SOLUSDT": 0.05})], universumi={"BTCUSDT", "ETHUSDT"})
        sim, tila, huom = t[0]
        self.assertEqual(tila, "ok")
        self.assertEqual([(k[1], k[2]) for k in sim["kaupat"]], [("BTCUSDT", "BUY")])
        self.assertTrue(any("SOLUSDT ei ole" in h for h in huom))


class LahdeTesti(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.d.name, "claude.json")
        self.vm = os.path.join(self.d.name, "valimuisti.json")

    def tearDown(self):
        self.d.cleanup()

    def test_haku_onnistuu_on_maaraava_ja_tallentuu_valimuistiin(self):
        kirjoita(self.repo, teksti(paatetty="2026-12-20"))
        j, lahde, _ = cs.valitse_jakauma(self.repo, self.vm, True, lambda u: teksti(paatetty="2026-12-14").encode(), TANAAN)
        self.assertEqual((j["paatetty"], lahde), (date(2026, 12, 14), "main"))
        self.assertTrue(os.path.exists(self.vm))

    def test_virheellinen_haettu_on_virhe_eika_ylikirjoita_valimuistia(self):
        kirjoita(self.vm, teksti(paatetty="2026-12-14"))
        j, lahde, huom = cs.valitse_jakauma(self.repo, self.vm, True, lambda u: b"{rikki", TANAAN)
        self.assertIsNone(j)
        self.assertEqual(lahde, "main")
        self.assertIn("2026-12-14", lue(self.vm))

    def test_haku_epaonnistuu_uudempi_kelvollinen_valitaan(self):
        kirjoita(self.repo, teksti(paatetty="2026-12-07"))
        kirjoita(self.vm, teksti(paatetty="2026-12-14"))

        def kaatuu(u):
            raise OSError("verkko")
        j, lahde, huom = cs.valitse_jakauma(self.repo, self.vm, True, kaatuu, TANAAN)
        self.assertEqual((j["paatetty"], lahde), (date(2026, 12, 14), "valimuisti"))
        self.assertTrue(any("OSError" in h for h in huom))

    def test_virheellinen_paikallinen_ei_ohiteta_vanhemmalla_valimuistilla(self):
        kirjoita(self.vm, teksti(paatetty="2026-12-14"))
        kirjoita(self.repo, teksti(paatetty="2026-12-21", painot={"FOOUSDT": 0.1}))
        for hae, hakija in ((False, None), (True, lambda u: (_ for _ in ()).throw(OSError("verkko")))):
            j, _, huom = cs.valitse_jakauma(self.repo, self.vm, hae, hakija, TANAAN)
            self.assertIsNone(j)
            self.assertTrue(any("tuntematon kolikko" in h for h in huom))

    def test_virheellinen_valimuisti_on_virhe(self):
        kirjoita(self.vm, "{rikki")
        kirjoita(self.repo, teksti(paatetty="2026-12-21"))
        self.assertIsNone(cs.valitse_jakauma(self.repo, self.vm, False, None, TANAAN)[0])

    def test_tasapelissa_paikallinen_voittaa(self):
        kirjoita(self.vm, teksti(paatetty="2026-12-14", painot={"BTCUSDT": 0.1}))
        kirjoita(self.repo, teksti(paatetty="2026-12-14", painot={"ETHUSDT": 0.1}))
        j, lahde, _ = cs.valitse_jakauma(self.repo, self.vm, False, None, TANAAN)
        self.assertEqual((lahde, j["painot"]), ("repo", {"ETHUSDT": 0.1}))

    def test_puuttuva_paikallinen_ei_esta_valimuistia(self):
        kirjoita(self.vm, teksti(paatetty="2026-12-14"))
        j, lahde, _ = cs.valitse_jakauma(self.repo, self.vm, False, None, TANAAN)
        self.assertEqual(lahde, "valimuisti")

    def test_vain_paikallinen(self):
        kirjoita(self.repo, teksti())
        j, lahde, _ = cs.valitse_jakauma(self.repo, self.vm, False, None, TANAAN)
        self.assertEqual(lahde, "repo")

    def test_virheellinen_paikallinen_ilman_muita_on_virhe(self):
        kirjoita(self.repo, teksti(painot={"FOOUSDT": 0.1}))
        j, _, huom = cs.valitse_jakauma(self.repo, None, False, None, TANAAN)
        self.assertIsNone(j)
        self.assertTrue(any("tuntematon kolikko" in h for h in huom))

    def test_puuttuva_on_virhe(self):
        j, _, huom = cs.valitse_jakauma(self.repo, self.vm, False, None, TANAAN)
        self.assertIsNone(j)
        self.assertTrue(huom)


class MainHalytysTesti(unittest.TestCase):
    """Paiva-ajo main(): virhe- ja vanha-tila lahettavat halytyksen; virhe -> paluukoodi 1, ei kauppoja."""

    def setUp(self):
        import config
        import db
        import notify
        from unittest import mock
        self.d = tempfile.TemporaryDirectory()
        mk = os.path.join(self.d.name, "markkina.db")
        con = db.avaa(mk)
        from test_k3 import ms
        for s in S:
            db.lisaa_hinnat(con, s, [(ms(ALKU + timedelta(days=i)), 100, 101, 99, 100, 1, 1, 1) for i in range(40)])
        con.close()
        self.viim = ALKU + timedelta(days=39)
        self.tg = os.path.join(self.d.name, "tg.env")
        kirjoita(self.tg, "")
        self.lahetetyt = []
        self.paikat = [mock.patch.object(config, "DB_POLKU", mk),
                       mock.patch.object(rajat, "PYSAYTYS", os.path.join(self.d.name, "PYSAYTYS")),
                       mock.patch.object(notify, "laheta", lambda t, e: self.lahetetyt.append(t) or True),
                       mock.patch.object(config, "SYMBOLIT", sorted(S))]
        for p in self.paikat:
            p.start()

    def tearDown(self):
        for p in self.paikat:
            p.stop()
        self.d.cleanup()

    def aja(self, jakauma_teksti=None):
        polku = os.path.join(self.d.name, "claude.json")
        if jakauma_teksti is not None:
            kirjoita(polku, jakauma_teksti)
        db = os.path.join(self.d.name, "salkku_claude.db")
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            rc = cs.main(["--salkku-db", db, "--jakauma", polku, "--valimuisti", os.path.join(self.d.name, "vm.json"),
                          "--tg-env", self.tg])
        con = sqlite3.connect(db)
        try:
            kaupat = con.execute("SELECT COUNT(*) FROM kaupat").fetchone()[0]
        finally:
            con.close()
        return rc, kaupat

    def test_puuttuva_jakauma_halyttaa_ei_kauppoja_rc1(self):
        rc, kaupat = self.aja()
        self.assertEqual((rc, kaupat), (1, 0))
        self.assertTrue(any("HALYTYS" in t and "virheellinen" in t for t in self.lahetetyt))

    def test_virheellinen_jakauma_halyttaa(self):
        rc, kaupat = self.aja(teksti(paatetty=(self.viim - timedelta(days=1)).isoformat(), painot={"FOOUSDT": 0.1}))
        self.assertEqual((rc, kaupat), (1, 0))
        self.assertTrue(any("HALYTYS" in t and "FOOUSDT" in t for t in self.lahetetyt))

    def test_vanha_jakauma_halyttaa_ei_ostoja(self):
        rc, kaupat = self.aja(teksti(paatetty=(self.viim - timedelta(days=10)).isoformat()))
        self.assertEqual((rc, kaupat), (0, 0))
        self.assertTrue(any("HALYTYS" in t and "vanhentunut" in t for t in self.lahetetyt))

    def test_kelvollinen_jakauma_ostaa_ei_halytysta(self):
        rc, kaupat = self.aja(teksti(paatetty=(self.viim - timedelta(days=1)).isoformat()))
        self.assertEqual(rc, 0)
        self.assertGreater(kaupat, 0)
        self.assertFalse(any("HALYTYS" in t for t in self.lahetetyt))


class HalytysTesti(unittest.TestCase):
    def test_kerran_paivassa_ja_vain_onnistuneen_jalkeen(self):
        con = salkku.avaa(":memory:")
        lahetetyt = []
        self.assertFalse(cs.halyta(con, "x", {}, TANAAN, lambda t, e: False))
        self.assertTrue(cs.halyta(con, "x", {}, TANAAN, lambda t, e: lahetetyt.append(t) or True))
        self.assertFalse(cs.halyta(con, "x", {}, TANAAN, lambda t, e: lahetetyt.append(t) or True))
        self.assertTrue(cs.halyta(con, "x", {}, TANAAN + timedelta(days=1), lambda t, e: lahetetyt.append(t) or True))
        self.assertEqual(len(lahetetyt), 2)


if __name__ == "__main__":
    unittest.main()
