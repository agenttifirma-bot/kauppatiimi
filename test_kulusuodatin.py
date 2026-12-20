"""Kulusuodatin (kynnys.kulusuodata, A1369 kohta 3): hyotyehto, viikkokatto, syykoodit, oletus pois."""
import os
import unittest
from datetime import timedelta

import kynnys
import salkku
from test_k3 import ALKU, S, markkina

N = 50
D0 = ALKU + timedelta(days=32)   # 2026-02-02 maanantai, 32 paivaa historiaa takana
assert D0.weekday() == 0


def _sarja(liike):
    """Vuorotteleva sarja: joka toinen paiva +liike, joka toinen takaisin. open = close."""
    return [(100.0 * (1 + liike if i % 2 else 1.0),) * 2 for i in range(N)]


def mk():
    # BTC ja SOL heiluvat 5 %/pv (hyoty selvasti yli kulujen), ETH 0,1 %/pv (alle 2 x 0,4 %)
    return markkina({"BTCUSDT": _sarja(0.05), "ETHUSDT": _sarja(0.001), "SOLUSDT": _sarja(0.05)})


class Ajo:
    def __init__(self):
        self.mk = mk()
        self.con = salkku.avaa(":memory:", alkupaoma=10000.0)

    def paiva(self, p, e, kerroin=0.0, katto=0, sallitut=S):
        syyt = []
        e2 = kynnys.suodata(self.con, self.mk, p, e, sallitut, 0.0, kerroin, katto, syyt)
        sim = salkku.suorita_paiva(self.con, self.mk, p, e2, sallitut)
        return sorted((k[1], k[2]) for k in sim["kaupat"]), syyt


class KulusuodatinTesti(unittest.TestCase):
    def test_oletus_pois(self):
        vanhat = {k: os.environ.pop(k) for k in ("KAUPPA_HYOTY_KERROIN", "KAUPPA_VIIKKOKATTO") if k in os.environ}
        try:
            e = {"BTCUSDT": 0.108}
            self.assertIs(kynnys.suodata(None, None, ALKU, e, S), e)   # ei edes lueta salkkua
            self.assertIs(kynnys.kulusuodata(None, None, ALKU, e, S), e)
        finally:
            os.environ.update(vanhat)

    def test_ymparisto_lukeminen(self):
        for arvo, odotus in (("2", 2.0), ("1.5", 1.5), ("0", 0.0), ("-1", 0.0), ("abc", 0.0), ("21", 0.0), ("nan", 0.0), ("inf", 0.0)):
            self.assertEqual(kynnys.lue_kerroin({"KAUPPA_HYOTY_KERROIN": arvo}), odotus, arvo)
        for arvo, odotus in (("5", 5), (" 3 ", 3), ("0", 0), ("-2", 0), ("2.5", 0), ("x", 0), ("101", 0)):
            self.assertEqual(kynnys.lue_viikkokatto({"KAUPPA_VIIKKOKATTO": arvo}), odotus, arvo)
        self.assertEqual(kynnys.lue_kerroin({}), 0.0)
        self.assertEqual(kynnys.lue_viikkokatto({}), 0)

    def test_syykoodit_k7_muoto(self):
        self.assertEqual(kynnys.syykoodit(["viikkokatto", "hyoty_alle_kulujen", "viikkokatto"]), "viikkokatto:2,hyoty_alle_kulujen:1")
        self.assertEqual(kynnys.syykoodit([]), "")

    def test_tyypillinen_liike_vain_menneisyys(self):
        m = mk()
        d_ms = int(salkku.datetime(D0.year, D0.month, D0.day, tzinfo=salkku.timezone.utc).timestamp() * 1000)
        self.assertAlmostEqual(kynnys.tyypillinen_liike(m, "ETHUSDT", d_ms), (0.001 + 0.001 / 1.001) / 2, places=6)
        self.assertGreater(kynnys.tyypillinen_liike(m, "BTCUSDT", d_ms), 0.04)
        self.assertIsNone(kynnys.tyypillinen_liike(m, "ETHUSDT", d_ms - 10 * kynnys.PV))   # liian vahan historiaa
        self.assertIsNone(kynnys.tyypillinen_liike(m, "XRPUSDT", d_ms))

    def test_hyoty_alle_kulujen_suodatetaan(self):
        a = Ajo()
        kaupat, syyt = a.paiva(D0, {"BTCUSDT": 0.10, "ETHUSDT": 0.10}, kerroin=2.0)
        self.assertEqual(kaupat, [("BTCUSDT", "BUY")])
        self.assertEqual(syyt, ["hyoty_alle_kulujen"])

    def test_vertailu_ilman_suodatinta(self):
        kaupat, syyt = Ajo().paiva(D0, {"BTCUSDT": 0.10, "ETHUSDT": 0.10}, kerroin=0.0)
        self.assertEqual(kaupat, [("BTCUSDT", "BUY"), ("ETHUSDT", "BUY")])
        self.assertEqual(syyt, [])

    def test_iso_kerroin_suodattaa_myos_heiluvan(self):
        kaupat, syyt = Ajo().paiva(D0, {"BTCUSDT": 0.10}, kerroin=20.0)   # 5 % < 20 x 0,4 %
        self.assertEqual((kaupat, syyt), ([], ["hyoty_alle_kulujen"]))

    def test_poistuminen_ei_esty(self):
        a = Ajo()
        a.paiva(D0, {"ETHUSDT": 0.10})
        kaupat, syyt = a.paiva(D0 + timedelta(days=1), {"ETHUSDT": 0.14}, kerroin=2.0)
        self.assertEqual((kaupat, syyt), ([], ["hyoty_alle_kulujen"]))
        kaupat, syyt = a.paiva(D0 + timedelta(days=2), {}, kerroin=2.0)
        self.assertEqual((kaupat, syyt), ([("ETHUSDT", "SELL")], []))

    def test_ei_historiaa_ennallaan(self):
        a = Ajo()
        kaupat, syyt = a.paiva(ALKU + timedelta(days=5), {"ETHUSDT": 0.10}, kerroin=2.0)
        self.assertEqual((kaupat, syyt), ([("ETHUSDT", "BUY")], []))

    def test_viikkokatto(self):
        a = Ajo()
        e = {"BTCUSDT": 0.10, "ETHUSDT": 0.10, "SOLUSDT": 0.10}
        kaupat, syyt = a.paiva(D0, e, katto=2)
        self.assertEqual(kaupat, [("BTCUSDT", "BUY"), ("ETHUSDT", "BUY")])
        self.assertEqual(syyt, ["viikkokatto"])
        kaupat, syyt = a.paiva(D0 + timedelta(days=1), e, katto=2)   # sama ISO-viikko: kiintio kaytetty
        self.assertEqual((kaupat, syyt), ([], ["viikkokatto"]))
        kaupat, syyt = a.paiva(D0 + timedelta(days=7), e, katto=2)   # uusi viikko
        self.assertEqual((kaupat, syyt), ([("SOLUSDT", "BUY")], []))

    def test_viikkokatto_poistuminen_ensin(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.10})
        kaupat, syyt = a.paiva(D0 + timedelta(days=7), {"ETHUSDT": 0.10}, katto=1)
        self.assertEqual((kaupat, syyt), ([("BTCUSDT", "SELL")], ["viikkokatto"]))

    def test_universumista_pudonnut_myydaan_aina(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.10, "SOLUSDT": 0.10})   # 2 kauppaa talla viikolla
        kaupat, syyt = a.paiva(D0 + timedelta(days=1), {"BTCUSDT": 0.10, "ETHUSDT": 0.10}, katto=2,
                               sallitut={"BTCUSDT", "ETHUSDT"})
        self.assertEqual((kaupat, syyt), ([("SOLUSDT", "SELL")], ["viikkokatto"]))

    def test_tyypillinen_liike_ei_nae_paivan_d_sulkua(self):
        # 40 tasaista paivaa, sitten paivan D sulku +50 %: jos D:n sulku vuotaisi mukaan, L > 0
        hinnat = [(100.0, 100.0)] * 40 + [(100.0, 150.0)] * 3
        m = markkina({"BTCUSDT": hinnat})
        d = ALKU + timedelta(days=40)
        d_ms = int(salkku.datetime(d.year, d.month, d.day, tzinfo=salkku.timezone.utc).timestamp() * 1000)
        self.assertEqual(kynnys.tyypillinen_liike(m, "BTCUSDT", d_ms), 0.0)
        self.assertGreater(kynnys.tyypillinen_liike(m, "BTCUSDT", d_ms + 2 * kynnys.PV), 0.0)

    def test_viikkokatto_myynti_ennen_ostoa(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.15})
        kaupat, syyt = a.paiva(D0 + timedelta(days=7), {"BTCUSDT": 0.05, "SOLUSDT": 0.15}, katto=1)
        self.assertEqual((kaupat, syyt), ([("BTCUSDT", "SELL")], ["viikkokatto"]))

    def test_viikkokatto_estetyt_ostot_eivat_vie_kiintiota(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.15})
        a.paiva(D0 + timedelta(days=1), {"BTCUSDT": 0.15})
        a.con.execute("UPDATE arvot SET arvo=arvo*1.2 WHERE paiva=?", (D0.isoformat(),))   # viim. paiva yli 5 % tappiolla
        self.assertTrue(kynnys.riskivahti.tila(salkku._arvohistoria(a.con), False)[1])
        kaupat, syyt = a.paiva(D0 + timedelta(days=7), {"BTCUSDT": 0.05, "ETHUSDT": 0.15}, katto=1)
        self.assertEqual(kaupat, [("BTCUSDT", "SELL")])
        self.assertEqual(syyt, [])

    def test_hatajarru_ei_syykoodeja(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.10})
        salkku._aseta(a.con, "jarru", "1")
        e = {"BTCUSDT": 0.10, "ETHUSDT": 0.10, "SOLUSDT": 0.10}
        syyt = []
        self.assertIs(kynnys.kulusuodata(a.con, a.mk, D0 + timedelta(days=1), e, S, 0.0, 1, syyt), e)
        self.assertEqual(syyt, [])

    def test_viikkokatto_pakkokauppaa_ei_kirjata_estetyksi(self):
        a = Ajo()
        a.paiva(D0, {"BTCUSDT": 0.15})        # BTC 100 -> paivan 33 avaus 105: paino yli MAX_POSITIO
        a.con.execute("DELETE FROM kaupat")   # tyhja viikkokiintio testia varten
        d = D0 + timedelta(days=1)
        kaupat, syyt = a.paiva(d, {"BTCUSDT": 0.15, "ETHUSDT": 0.15}, katto=1)
        # BTC:n MAX_POSITIO-leikkaus on salkun pakkokauppa ja vie kiintion; ETH-osto jaa pois ja vain se kirjataan
        self.assertIn(("BTCUSDT", "SELL"), kaupat)
        self.assertNotIn(("ETHUSDT", "BUY"), kaupat)
        self.assertLessEqual(len(syyt), 1)
        self.assertEqual(len(kaupat) + len(syyt), 2)

    def test_ymparisto_ohjaa(self):
        a = Ajo()
        vanhat = {k: os.environ.get(k) for k in ("KAUPPA_HYOTY_KERROIN", "KAUPPA_VIIKKOKATTO")}
        try:
            os.environ["KAUPPA_HYOTY_KERROIN"] = "2"
            os.environ.pop("KAUPPA_VIIKKOKATTO", None)
            syyt = []
            e = {"ETHUSDT": 0.10}
            self.assertEqual(kynnys.suodata(a.con, a.mk, D0, e, S, syyt=syyt), {})
            self.assertEqual(syyt, ["hyoty_alle_kulujen"])
        finally:
            for k, v in vanhat.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
