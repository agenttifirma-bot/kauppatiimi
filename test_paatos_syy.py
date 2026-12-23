"""Paatoksen syy: nelja tapausta, jotka taulu paatokset tallentaa samalla tavalla, erottuvat taulussa paatos_syy."""
import io
import unittest
from datetime import timedelta
from unittest import mock

import config
import llm
import paiva
import salkku
from test_k2 import luo_kanta, D, D_MS, PV
from test_k4 import ENV, SYM, valemalli

PAINOT = '{"paino": {"BTCUSDT": 0.1}, "perustelu": "x", "luottamus": "matala"}'


class PaatosSyyTesti(unittest.TestCase):
    def setUp(self):
        # mock.patch palauttaa alkuperaisen config.SYMBOLIT-arvon itse, eika vuoda muihin testeihin.
        p = mock.patch.object(config, "SYMBOLIT", SYM)
        p.start()
        self.addCleanup(p.stop)
        self._uusi_kanta()

    def _uusi_kanta(self):
        self.mk = luo_kanta(SYM, paivia=140, loppu_ms=D_MS + PV)
        self.sal = salkku.avaa(":memory:")

    def aja(self, vastaukset):
        t = paiva.aja_paiva(D, "m", self.mk, self.sal, ENV, valemalli(vastaukset))
        syy = self.sal.execute("SELECT syy FROM paatos_syy WHERE paiva=?", (D.isoformat(),)).fetchone()[0]
        self.assertEqual(syy, t["paatos_syy"])
        vanha = self.sal.execute("SELECT ehdotus, hylatty FROM paatokset WHERE paiva=?", (D.isoformat(),)).fetchone()
        return syy, vanha, t

    def test_nelja_tapausta_nayttavat_samalta_vanhassa_taulussa_mutta_erottuvat_uudessa(self):
        tapaukset = {
            paiva.SYY_EN_TIEDA: ['{"en_tieda": true, "syy": "epaselva"}'],
            paiva.SYY_KRIITIKKO_HYLKASI: [PAINOT, '{"paatos": "hylkaa", "ongelmat": ["liikaa riskia"]}'],
            paiva.SYY_LLM_VIRHE: [llm.LLMVirhe("URLError")],
            paiva.SYY_VASTAUSVIRHE: [PAINOT, '{"paatos": "ehka"}'],
        }
        vanhat = set()
        for odotettu, vastaukset in tapaukset.items():
            self._uusi_kanta()
            syy, vanha, t = self.aja(vastaukset)
            self.assertEqual(syy, odotettu)
            self.assertEqual(t["sim"]["kaupat"], [])
            vanhat.add(vanha)
        self.assertEqual(vanhat, {("null", "ehdotus ei ole sanakirja")})

    def test_hyvaksytyt_painot(self):
        syy, vanha, t = self.aja([PAINOT, '{"paatos": "hyvaksy", "ongelmat": []}'])
        self.assertEqual(syy, paiva.SYY_PAINOT)
        self.assertEqual([k[2] for k in t["sim"]["kaupat"]], ["BUY"])

    def test_tyhjat_painot_on_tarkoituksellinen_kateinen_eika_sama_kuin_hylkays(self):
        # Paiva 1: ostetaan BTC. Paiva 2: {} myy kaiken; kriitikon hylkays olisi jattanyt omistuksen.
        self.aja([PAINOT, '{"paatos": "hyvaksy", "ongelmat": []}'])
        self.mk = luo_kanta(SYM, paivia=141, loppu_ms=D_MS + 2 * PV)
        p2 = D + timedelta(days=1)
        t = paiva.aja_paiva(p2, "m", self.mk, self.sal, ENV, valemalli(
            ['{"paino": {}, "perustelu": "kateinen", "luottamus": "korkea"}', '{"paatos": "hyvaksy", "ongelmat": []}']))
        self.assertEqual(t["paatos_syy"], paiva.SYY_KATEINEN)
        self.assertEqual([k[2] for k in t["sim"]["kaupat"]], ["SELL"])
        self.assertEqual(self.sal.execute("SELECT ehdotus, hylatty FROM paatokset WHERE paiva=?", (p2.isoformat(),)).fetchone(), ("{}", None))

    def test_kutsukatto_on_estetty(self):
        self.sal.execute("CREATE TABLE IF NOT EXISTS llm_kutsut (paiva TEXT, rooli TEXT, malli TEXT, tokens_in INTEGER, tokens_out INTEGER)")
        for _ in range(6):
            self.sal.execute("INSERT INTO llm_kutsut VALUES (?,?,?,?,?)", (D.isoformat(), "analyytikko", "m", 1, 1))
        syy, vanha, t = self.aja([])
        self.assertEqual(syy, paiva.SYY_ESTETTY)

    def test_kirjausvirhe_ei_kaada_ajoa(self):
        self.sal.execute("CREATE TABLE paatos_syy (vaara_sarake TEXT)")
        t = paiva.aja_paiva(D, "m", self.mk, self.sal, ENV, valemalli(['{"en_tieda": true, "syy": "x"}']))
        self.assertEqual(t["paatos_syy"], paiva.SYY_EN_TIEDA)

    def test_puhdas_funktio(self):
        self.assertEqual(paiva.paatoksen_syy({"virhe": None, "analyytikko": {"paino": {}}, "kriitikko": {"paatos": "pienenna"}}, {"BTCUSDT": 0.0}), paiva.SYY_KATEINEN)
        self.assertEqual(paiva.paatoksen_syy({"virhe": "tyhja universumi"}, None), paiva.SYY_ESTETTY)
        self.assertEqual(paiva.paatoksen_syy({"virhe": "paivan LLM-kutsukatto"}, None), paiva.SYY_ESTETTY)

    def test_tunnistamaton_virhe_ei_ole_estetty(self):
        # Tarkastajan loydos: muu kuin kutsukatto tai tyhja universumi ei saa piiloutua estoksi terveystarkistukselta.
        for virhe in ("ZeroDivisionError: division by zero", "URLError: timeout", "LLMVirhe-alkuinen mutta syy puuttuu"):
            self.assertEqual(paiva.paatoksen_syy({"virhe": virhe, "syy": None}, None), paiva.SYY_TUNTEMATON, virhe)
        self.assertEqual(paiva.paatoksen_syy({"virhe": None, "analyytikko": {"x": 1}, "kriitikko": None}, None), paiva.SYY_TUNTEMATON)

    def test_luokittelu_perustuu_poikkeustyyppiin_eika_virhetekstiin(self):
        # Syy tulee LLM_SYYT-kartoituksesta (type(e).__name__); virheteksti voi olla mita tahansa.
        self.assertEqual(paiva.paatoksen_syy({"virhe": "jotain muuta", "syy": paiva.LLM_SYYT["LLMVirhe"]}, None), paiva.SYY_LLM_VIRHE)
        self.assertEqual(paiva.paatoksen_syy({"virhe": "jotain muuta", "syy": paiva.LLM_SYYT["Vastausvirhe"]}, None), paiva.SYY_VASTAUSVIRHE)


class SymbolitPalautuuTesti(unittest.TestCase):
    """Tarkastajan loydos: aiempi setUp silmukassa jatti config.SYMBOLIT-arvoksi SYM:n."""

    def test_symbolit_palautuu_testiluokan_jalkeen(self):
        alkup = config.SYMBOLIT
        tulos = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(PaatosSyyTesti))
        self.assertTrue(tulos.wasSuccessful())
        self.assertIs(config.SYMBOLIT, alkup)


if __name__ == "__main__":
    unittest.main()
