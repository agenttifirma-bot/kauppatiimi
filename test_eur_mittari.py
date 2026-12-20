"""EUR-mittari (A1369 kohta 6): salkun arvo ja tuotot euroina EURUSDT-historiasta. Ei verkkoa."""
import contextlib
import io
import os
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from unittest import mock

import db
import historia_lataus as hl
import lahde
import mittarit
import salkkuraportti as sr
from test_salkkuraportti import A, Pohja, ms, p, tee_salkku

EURO = "\u20ac"


def tee_eurkanta(polku, kurssit):
    """kurssit: {paiva_indeksi: (open, close)} -> EURUSDT-rivit hinnat-tauluun."""
    con = db.avaa(polku)
    db.lisaa_hinnat(con, "EURUSDT", [(ms(A + timedelta(days=i)), o, max(o, c), min(o, c), c, 1, 1, 1)
                                     for i, (o, c) in sorted(kurssit.items())])
    con.close()


class PuhtaatTesti(unittest.TestCase):
    def test_usdt_eur_on_usdt_kertaa_eur_per_usdt(self):
        # EURUSDT = 1,25 USDT/EUR -> 1 USDT = 0,8 EUR -> 1000 USDT = 800 EUR
        self.assertAlmostEqual(mittarit.usdt_eur(1000.0, 1.25), 1000.0 * (1 / 1.25))
        self.assertAlmostEqual(mittarit.usdt_eur(1000.0, 1.25), 800.0)

    def test_puuttuva_tai_kelvoton_kurssi_ei_ole_nolla(self):
        for k in (None, 0.0, -1.0, float("nan"), float("inf")):
            self.assertIsNone(mittarit.usdt_eur(1000.0, k), k)
        self.assertIsNone(mittarit.tuotto_eur(1000.0, None, 1100.0, 1.1))
        self.assertIsNone(mittarit.tuotto_eur(1000.0, 1.1, 1100.0, None))

    def test_tuotto_eur_erottaa_valuuttaliikkeen(self):
        # USDT-arvo ei muutu, mutta euro vahvistuu 1,00 -> 1,25: euroina salkku laskee 20 %
        self.assertAlmostEqual(mittarit.tuotto_eur(1000.0, 1.0, 1000.0, 1.25), -0.20)

    def test_oletus_pois(self):
        self.assertFalse(mittarit.eur_paalla({}))
        self.assertFalse(mittarit.eur_paalla({"KAUPPA_EUR_MITTARI": "0"}))
        self.assertFalse(mittarit.eur_paalla({"KAUPPA_EUR_MITTARI": ""}))
        self.assertTrue(mittarit.eur_paalla({"KAUPPA_EUR_MITTARI": "1"}))

    def test_lahdekoodi_on_ascii(self):
        for nimi in ("test_eur_mittari.py",):
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), nimi), "rb") as f:
                f.read().decode("ascii")


class EurPohja(Pohja):
    def setUp(self):
        super().setUp()
        self.ek = os.path.join(self.td.name, "eurkurssi.db")

    def avaa_eur(self):
        e = sr.avaa_ro(self.ek)
        self.addCleanup(e.close)
        return e


class PaivaraporttiEurTesti(EurPohja):
    def test_kurssit_historiasta_ja_arvo_euroina(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20), 1: (1.20, 1.15), 2: (1.15, 1.10)})
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0), (p(2), 1045.0)])
        s, m = self.avaa()
        L = sr.luvut(s, m, eurkanta=self.avaa_eur(), eur=True)
        self.assertEqual(L["eur"][A], (1.25, 1.20))
        teksti = sr.paivaraportti("agentti_1000", L, raja=10)
        rivit = teksti.split("\n")
        self.assertLessEqual(len(rivit), 6)
        # 1045 USDT / 1,10 = 950,00 EUR; alkupaoma 1000 USDT / 1,25 (aloituspaivan avaus) = 800 EUR -> +18,75 %
        self.assertIn("euroina 950,00 %s, alusta EUR +18,75 %% / USDT +4,50 %% (EURUSDT 1,1000)" % EURO, rivit[3])
        self.assertIn("Arvo 1045,00 USDT", rivit[1])
        self.assertIn("kulut 0,00 USDT", rivit[2])
        self.assertIn("kuukausiosto 1000 USDT", rivit[4])

    def test_puuttuva_kurssi_kerrotaan_selvasti(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20)})            # paivan 2 kurssi puuttuu
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0), (p(2), 1045.0)])
        s, m = self.avaa()
        teksti = sr.paivaraportti("x", sr.luvut(s, m, eurkanta=self.avaa_eur(), eur=True))
        self.assertIn("EUR-kurssi puuttuu (%s)" % p(2), teksti)
        self.assertNotIn("euroina", teksti)
        self.assertNotIn("0,00 %s" % EURO, teksti)

    def test_ei_kurssikantaa(self):
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1000.0)])
        s, m = self.avaa()
        teksti = sr.paivaraportti("x", sr.luvut(s, m, eurkanta=None, eur=True))
        self.assertIn("EUR-kurssi puuttuu (%s, %s)" % (p(0), p(1)), teksti)

    def test_pois_paalta_vanha_raportti(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20), 1: (1.20, 1.15)})
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1000.0)])
        s, m = self.avaa()
        L = sr.luvut(s, m, eurkanta=self.avaa_eur(), eur=False)
        self.assertIsNone(L["eur"])
        teksti = sr.paivaraportti("x", L)
        self.assertNotIn("EUR", teksti)
        self.assertNotIn("USDT", teksti)
        self.assertIn("Arvo 1000,00 %s" % EURO, teksti)


class ViikkoEurTesti(EurPohja):
    def test_viikko_ja_kumulatiivinen_seka_usdt_etta_eur(self):
        arvot = [(p(i), v) for i, v in enumerate([1000, 1010, 980, 1000, 1005, 1020, 1030, 1040, 1050])]
        kurssit = {i: (1.00 + 0.01 * i, 1.01 + 0.01 * i) for i in range(9)}
        tee_eurkanta(self.ek, kurssit)
        tee_salkku(self.sk, arvot)
        s, m = self.avaa()
        t = sr.viikkoyhteenveto(s, m, "agentti_1000", p(8), eurkanta=self.avaa_eur(), eur=True)
        rivit = t.split("\n")
        self.assertEqual(len(rivit), 5)
        # viikko p2..p8: lahto = p1:n paatosarvo 1010 p1:n sulkukurssilla 1,02; loppu 1050 kurssilla 1,09
        usdt_vk = 1050 / 1010 - 1
        eur_vk = (1050 / 1.09) / (1010 / 1.02) - 1
        usdt_alusta = 1050 / 1000 - 1
        eur_alusta = (1050 / 1.09) / (1000 / 1.00) - 1
        odotettu = "Tuotto viikko: USDT %s %%, EUR %s %% | alusta: USDT %s %%, EUR %s %%" % tuple(
            sr.fi_etumerkki(100 * x) for x in (usdt_vk, eur_vk, usdt_alusta, eur_alusta))
        self.assertEqual(rivit[4], odotettu)
        self.assertEqual(rivit[4], "Tuotto viikko: USDT +3,96 %, EUR -2,72 % | alusta: USDT +5,00 %, EUR -3,67 %")
        self.assertIn("USDT)", rivit[2])                  # pahin paiva USDT-merkilla

    def test_lyhyt_salkku_viikko_alkaa_alkupaomasta(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20), 1: (1.20, 1.10)})
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0)])
        s, m = self.avaa()
        t = sr.viikkoyhteenveto(s, m, "x", p(1), eurkanta=self.avaa_eur(), eur=True)
        # 1100/1,10 = 1000 EUR vs 1000/1,25 = 800 EUR -> +25 % seka viikko etta alusta
        self.assertIn("Tuotto viikko: USDT +10,00 %, EUR +25,00 % | alusta: USDT +10,00 %, EUR +25,00 %", t)

    def test_viikon_puuttuva_kurssi(self):
        tee_eurkanta(self.ek, {0: (1.0, 1.0)})
        tee_salkku(self.sk, [(p(0), 1000.0), (p(1), 1010.0)])
        s, m = self.avaa()
        t = sr.viikkoyhteenveto(s, m, "x", p(1), eurkanta=self.avaa_eur(), eur=True)
        self.assertIn("Tuotto viikko: USDT +1,00 % | alusta: USDT +1,00 % | EUR-kurssi puuttuu (" + p(1) + ")", t)

    def test_pois_paalta_nelja_rivia(self):
        tee_salkku(self.sk, [(p(0), 1000.0), (p(1), 1010.0)])
        s, m = self.avaa()
        self.assertEqual(len(sr.viikkoyhteenveto(s, m, "x", p(1), eur=False).split("\n")), 4)


class MainEurTesti(EurPohja):
    def _aja(self, env, *arg):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            rc = sr.main(["--salkku-db", self.sk, "--markkina", self.mk, "--ei-tg", "--viikko"] + list(arg))
        return rc, out.getvalue()

    def test_ymparistomuuttuja_kytkee_paalle(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20), 1: (1.20, 1.10)})
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0)])
        rc, out = self._aja({"KAUPPA_EUR_MITTARI": "1"}, "--eur-db", self.ek)
        self.assertEqual(rc, 0)
        self.assertIn("euroina 1000,00 %s" % EURO, out)
        self.assertIn("EUR +25,00 %", out)

    def test_oletus_pois_main(self):
        tee_eurkanta(self.ek, {0: (1.25, 1.20), 1: (1.20, 1.10)})
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0)])
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("KAUPPA_EUR_MITTARI", None)
            rc, out = self._aja({}, "--eur-db", self.ek)
        self.assertEqual(rc, 0)
        self.assertNotIn("EUR", out)

    def test_kurssikanta_puuttuu_ei_kaada(self):
        tee_salkku(self.sk, [(p(0), 990.0), (p(1), 1100.0)])
        rc, out = self._aja({"KAUPPA_EUR_MITTARI": "1"}, "--eur-db", os.path.join(self.td.name, "ei_ole.db"))
        self.assertEqual(rc, 0)
        self.assertIn("EUR-kurssi puuttuu", out)


def _zip(teksti):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.csv", teksti)
    return b.getvalue()


class EurLatausTesti(unittest.TestCase):
    def test_eur_tyot_samaan_lahteeseen(self):
        t = hl.eur_tyot(date(2026, 12, 3))
        self.assertEqual({x[0] for x in t}, {"EURUSDT"})
        kk = [x for x in t if x[1] == "spot_kk"]
        self.assertEqual((kk[0][2], kk[-1][2]), ("2021-10", "2026-10"))
        pv = [x[2] for x in t if x[1] == "spot_pv"]
        self.assertEqual((pv[0], pv[-1], len(pv)), ("2026-11-01", "2026-12-02", 32))
        self.assertEqual(kk[-1][3], lahde.url_spot_kk("EURUSDT", 2026, 10))

    def test_kuun_vaihde_ei_merkitse_edellista_kuuta_pysyvasti_puuttuvaksi(self):
        """1.1.2027: joulukuun kuukausitiedostoa ei viela ole -> joulukuu haetaan paivina, joita ei kirjata puuttuviksi."""
        t = hl.eur_tyot(date(2027, 1, 1))
        self.assertNotIn("2026-12", [x[2] for x in t if x[1] == "spot_kk"])
        pv = [x[2] for x in t if x[1] == "spot_pv"]
        self.assertEqual((pv[0], pv[-1]), ("2026-12-01", "2026-12-31"))
        con = db.avaa(":memory:")
        self.addCleanup(con.close)
        hl.aja(con, [x for x in t if x[2] == "2026-12-31"], lambda u: None, tyontekijoita=1, paussi=0, edistyminen=0)
        self.assertIsNone(db.tila(con, "spot_pv", "EURUSDT", "2026-12-31"))   # yritetaan uudelleen ensi ajolla

    def test_eur_ei_historia_kantaan(self):
        self.assertEqual(hl.main(["--eur", "--db", hl.HISTORIA_DB]), 3)

    def test_main_eur_kirjoittaa_omaan_kantaan(self):
        with tempfile.TemporaryDirectory() as td:
            polku = os.path.join(td, "eurkurssi.db")
            rivi = "%d,1.05,1.06,1.04,1.055,10,%d,1000,5,1,1,0" % (ms(date(2022, 1, 1)), ms(date(2022, 1, 2)) - 1)
            urlit = []

            def hae(url):
                urlit.append(url)
                return _zip(rivi) if url == lahde.url_spot_kk("EURUSDT", 2022, 1) else None
            out = io.StringIO()
            with mock.patch.object(lahde, "http_hae", hae), \
                    contextlib.redirect_stdout(out):
                rc = hl.main(["--eur", "--db", polku, "--ohita-testi", "--csv", os.path.join(td, "ei_ole.csv")])
            self.assertEqual(rc, 0)
            self.assertTrue(urlit and all("/EURUSDT/" in u for u in urlit))
            con = db.avaa(polku)
            self.addCleanup(con.close)
            self.assertEqual(con.execute("SELECT symbol, open, close FROM hinnat").fetchall(), [("EURUSDT", 1.05, 1.055)])
            self.assertEqual(mittarit.eur_kurssit(con, date(2022, 1, 1), date(2022, 1, 1)), {date(2022, 1, 1): (1.05, 1.055)})


if __name__ == "__main__":
    unittest.main()
