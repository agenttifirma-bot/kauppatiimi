"""Saantopohja (KAUPPA_SAANTO_POHJA): trendisaanto pohjana, mallin poikkeama vain perusteltuna, poikkeamaloki ja 3 pv tulos."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import agentit
import config
import paiva
import rajat
import saantopohja as sp
import saantosalkku
import salkku
import salkkuraportti
import tapahtumat
from test_k2 import luo_kanta, D, D_MS, PV
from test_k3 import ALKU, markkina, ms
from test_k4 import ENV, SYM, valemalli

PERUSTELU = "BTC trend is weak in the table, cutting exposure is safer today"
HYVAKSY = '{"paatos": "hyvaksy", "ongelmat": []}'


def analyysi(paino, luottamus="korkea", poikkeama=PERUSTELU):
    o = {"paino": paino, "perustelu": "testi", "luottamus": luottamus}
    if poikkeama is not None:
        o["poikkeama_perustelu"] = poikkeama
    return json.dumps(o)


def ehdotus_kannasta(sal, p):
    return json.loads(sal.execute("SELECT ehdotus FROM paatokset WHERE paiva=?", (p.isoformat(),)).fetchone()[0])


def poikkeamat(sal):
    try:
        return sal.execute("SELECT paiva, symbol, saanto, malli, hyvaksytty, syy, perustelu, luottamus "
                           "FROM saanto_poikkeamat ORDER BY symbol").fetchall()
    except sqlite3.OperationalError:
        return None


class PaataTesti(unittest.TestCase):
    S = {"BTCUSDT": 0.15, "ETHUSDT": 0.15}

    def a(self, **k):
        o = {"paino": {}, "perustelu": "x", "luottamus": "korkea", "poikkeama_perustelu": PERUSTELU}
        o.update(k)
        return o

    def test_ilman_mallia_saanto(self):
        e, t = sp.paata(self.S, None, None, "")
        self.assertEqual(e, self.S)
        self.assertFalse(t["poikkeama"])

    def test_sama_kuin_saanto_ei_poikkeamaa(self):
        e, t = sp.paata(self.S, {"BTCUSDT": 0.152, "ETHUSDT": 0.15}, self.a(), "")   # ero alle toleranssin
        self.assertEqual(e, self.S)
        self.assertFalse(t["poikkeama"])

    def test_perustelu_puuttuu_saanto_voittaa(self):
        for pp in (None, "", "  ok  ", 5):
            e, t = sp.paata(self.S, {"BTCUSDT": 0.05}, self.a(poikkeama_perustelu=pp), "")
            self.assertEqual(e, self.S, pp)
            self.assertTrue(t["poikkeama"])
            self.assertFalse(t["hyvaksytty"])
            self.assertIn("perustelu puuttuu", t["syy"])

    def test_luottamus_alle_rajan_saanto_voittaa(self):
        e, t = sp.paata(self.S, {"BTCUSDT": 0.05}, self.a(luottamus="keskitaso"), "", "korkea")
        self.assertEqual(e, self.S)
        self.assertIn("luottamus", t["syy"])
        e, t = sp.paata(self.S, {"BTCUSDT": 0.05}, self.a(luottamus="keskitaso"), "", "keskitaso")
        self.assertEqual(e, {"BTCUSDT": 0.05})
        self.assertTrue(t["hyvaksytty"])

    def test_keksitty_luku_perustelussa_hylataan(self):
        taulukko = "symbol | close\nBTCUSDT | 100.0"
        e, t = sp.paata(self.S, {"BTCUSDT": 0.05}, self.a(poikkeama_perustelu="BTC r30 was 47.3 %, so I sell most of it"), taulukko)
        self.assertEqual(e, self.S)
        self.assertIn("taulukossa ei ole", t["syy"])

    def test_hyvaksytty_poikkeama_antaa_mallin_ehdotuksen(self):
        e, t = sp.paata(self.S, {"BTCUSDT": 0.05}, self.a(), "")
        self.assertEqual(e, {"BTCUSDT": 0.05})
        self.assertTrue(t["hyvaksytty"])
        self.assertEqual(t["erot"], {"BTCUSDT": (0.15, 0.05), "ETHUSDT": (0.15, 0.0)})

    def test_luottamusraja_ymparistosta(self):
        self.assertEqual(sp.luottamusraja({}), "korkea")
        self.assertEqual(sp.luottamusraja({"KAUPPA_SAANTO_LUOTTAMUS": "keskitaso"}), "keskitaso")
        self.assertEqual(sp.luottamusraja({"KAUPPA_SAANTO_LUOTTAMUS": "matala"}), "korkea")   # ei loysempaa kuin keskitaso

    def test_kaytossa_vain_arvolla_1(self):
        self.assertFalse(sp.kaytossa({}))
        self.assertFalse(sp.kaytossa({"KAUPPA_SAANTO_POHJA": "true"}))
        self.assertTrue(sp.kaytossa({"KAUPPA_SAANTO_POHJA": "1"}))

    def test_agentit_valittaa_poikkeama_perustelun(self):
        a = agentit.jasenna_analyytikko(analyysi({"BTCUSDT": 0.1}))
        self.assertEqual(a["poikkeama_perustelu"], PERUSTELU)
        self.assertNotIn("poikkeama_perustelu", agentit.jasenna_analyytikko(analyysi({"BTCUSDT": 0.1}, poikkeama=None)))


class PaivaajoTesti(unittest.TestCase):
    """aja_paiva: D on maanantai, joten saanto laskee uudet painot."""

    def setUp(self):
        self.mk = luo_kanta(SYM, paivia=140, loppu_ms=D_MS + PV)
        self.sal = salkku.avaa(":memory:")
        self._s = config.SYMBOLIT
        config.SYMBOLIT = SYM
        self.assertEqual(D.weekday(), sp.TASAPAINOTUSPAIVA)
        self.saanto = saantosalkku.trendi_painot(sp.MarkkinaSulut(self.mk), D_MS, set(SYM), sp.IKKUNA, sp.OSUUS)
        self.assertTrue(self.saanto, "testidatassa pitaa olla trendissa olevia kolikoita")

    def tearDown(self):
        config.SYMBOLIT = self._s

    def aja(self, vastaukset, env):
        hae = valemalli(vastaukset)
        with mock.patch.dict(os.environ, env, clear=False):
            for k in ("KAUPPA_SAANTO_POHJA", "KAUPPA_SAANTO_LUOTTAMUS", "KAUPPA_KONSENSUS"):
                if k not in env:
                    os.environ.pop(k, None)
            t = paiva.aja_paiva(D, "m", self.mk, self.sal, ENV, hae)
        return t, hae

    def test_1_ilman_poikkeamaa_ehdotus_on_saanto(self):
        for vastaukset in (['{"en_tieda": true, "syy": "epaselva"}'],
                           [analyysi(self.saanto, poikkeama=None), HYVAKSY]):
            self.sal = salkku.avaa(":memory:")
            t, hae = self.aja(vastaukset, {"KAUPPA_SAANTO_POHJA": "1"})
            self.assertEqual(ehdotus_kannasta(self.sal, D), self.saanto, vastaukset)
            self.assertFalse(t["saantopohja"]["poikkeama"])
            self.assertTrue(t["sim"]["kaupat"])
            self.assertIn("BASELINE RULE", hae.kutsut[0]["messages"][0]["content"])
            self.assertIsNone(poikkeamat(self.sal))   # ei poikkeamaa -> ei kirjausta

    def test_1b_llm_virhe_saanto_silti_pohjana(self):
        import llm
        t, _ = self.aja([llm.LLMVirhe("URLError")], {"KAUPPA_SAANTO_POHJA": "1"})
        self.assertEqual(ehdotus_kannasta(self.sal, D), self.saanto)
        self.assertEqual(t["syy"], "LLM-virhe")   # halytys toimii kuten ennen
        r = paiva.raportti(t, self.sal, self.mk)
        self.assertIn("VIRHE: LLMVirhe: URLError -> trendisaanto ilman mallia", r)
        self.assertNotIn("ei kauppoja", r)
        viestit = []
        self.assertTrue(paiva.halyta_llm(self.sal, "m", t, {}, D, lambda m, e: viestit.append(m) or True))
        self.assertIn("trendisaanto ilman mallia", viestit[0])
        self.assertNotIn("ei kauppoja", viestit[0])

    def test_1c_kriitikko_jarruttaa_saantoa(self):
        t, _ = self.aja([analyysi(self.saanto, poikkeama=None), '{"paatos": "hylkaa", "ongelmat": []}'], {"KAUPPA_SAANTO_POHJA": "1"})
        self.assertIsNone(ehdotus_kannasta(self.sal, D))   # hylkaa -> ei kauppoja
        self.assertEqual(t["sim"]["kaupat"], [])
        self.assertFalse(t["saantopohja"]["poikkeama"])   # analyytikko oli samaa mielta -> ei vaaraa poikkeamaa
        self.sal = salkku.avaa(":memory:")
        t, _ = self.aja([analyysi(self.saanto, poikkeama=None), '{"paatos": "pienenna", "kerroin": 0.5, "ongelmat": []}'],
                        {"KAUPPA_SAANTO_POHJA": "1"})
        e = ehdotus_kannasta(self.sal, D)
        self.assertEqual(set(e), set(self.saanto))
        for s in e:
            self.assertAlmostEqual(e[s], self.saanto[s] * 0.5)
        self.assertIsNone(poikkeamat(self.sal))

    def test_2_poikkeama_hyvaksytaan_vain_perusteltuna(self):
        malli = {"BTCUSDT": 0.03}
        t, _ = self.aja([analyysi(malli), HYVAKSY], {"KAUPPA_SAANTO_POHJA": "1"})
        self.assertEqual(ehdotus_kannasta(self.sal, D), malli)
        self.assertTrue(t["saantopohja"]["hyvaksytty"])
        self.assertIn("Saantopohja: poikkeama HYVAKSYTTY", paiva.raportti(t, self.sal, self.mk))
        for vastaus, env in ((analyysi(malli, poikkeama=None), {}),
                             (analyysi(malli, luottamus="keskitaso"), {}),
                             (analyysi(malli, luottamus="matala"), {"KAUPPA_SAANTO_LUOTTAMUS": "keskitaso"})):
            self.sal = salkku.avaa(":memory:")
            env["KAUPPA_SAANTO_POHJA"] = "1"
            t, _ = self.aja([vastaus, HYVAKSY], env)
            self.assertEqual(ehdotus_kannasta(self.sal, D), self.saanto, vastaus)
            self.assertFalse(t["saantopohja"]["hyvaksytty"])

    def test_3_poikkeama_kirjataan(self):
        malli = {"BTCUSDT": 0.03}
        self.aja([analyysi(malli, luottamus="keskitaso"), HYVAKSY], {"KAUPPA_SAANTO_POHJA": "1"})
        rivit = poikkeamat(self.sal)
        odotettu = sp.erot(self.saanto, malli)
        self.assertEqual([r[1] for r in rivit], sorted(odotettu))
        for p, s, ws, wm, hyv, syy, perustelu, luottamus in rivit:
            self.assertEqual(p, D.isoformat())
            self.assertEqual((ws, wm), odotettu[s])
            self.assertEqual(hyv, 0)
            self.assertIn("luottamus", syy)
            self.assertEqual(perustelu, PERUSTELU)
            self.assertEqual(luottamus, "keskitaso")

    def test_4_ymparistomuuttuja_pois_kaytos_ennallaan(self):
        malli = {"BTCUSDT": 0.03}
        t, hae = self.aja([analyysi(malli, poikkeama=None), HYVAKSY], {})
        self.assertEqual(ehdotus_kannasta(self.sal, D), malli)   # mallin ehdotus suoraan, kuten ennen
        self.assertNotIn("saantopohja", t)
        self.assertNotIn("BASELINE RULE", hae.kutsut[0]["messages"][0]["content"])
        self.assertIsNone(poikkeamat(self.sal))
        self.assertNotIn("Saantopohja", paiva.raportti(t, self.sal, self.mk))

    def test_muu_kuin_maanantai_kayttaa_maanantain_saantoa(self):
        tyhja = salkku.avaa(":memory:")   # ei riipu salkun tilasta (aiempi poikkeama ei jaa "saannoksi")
        for k in range(0, 7):
            self.assertEqual(sp.saannon_ehdotus(self.mk, tyhja, D + timedelta(days=k), set(SYM)), self.saanto, k)
        yksi = sorted(self.saanto)[0]
        self.assertEqual(sp.saannon_ehdotus(self.mk, tyhja, D + timedelta(days=2), {yksi}), {yksi: self.saanto[yksi]})   # universumista pudonnut pois


class TulosTesti(unittest.TestCase):
    """3 pv tulos tunnetuilla hinnoilla: avaus D = 100, sulku D+2 = 110 -> r = +10 %."""

    def setUp(self):
        hinnat = [(100.0, 100.0)] * 5 + [(100.0, 104.0), (104.0, 106.0), (106.0, 110.0)]
        self.mk = markkina({"BTCUSDT": hinnat, "ETHUSDT": [(10.0, 10.0)] * 8})
        self.sal = salkku.avaa(":memory:")
        self.p = ALKU + timedelta(days=5)
        hyv = {"poikkeama": True, "hyvaksytty": True, "syy": "ehdot tayttyivat", "erot": {"BTCUSDT": (0.15, 0.05)}}
        hyl = {"poikkeama": True, "hyvaksytty": False, "syy": "luottamus", "erot": {"ETHUSDT": (0.0, 0.10)}}
        self.assertEqual(sp.kirjaa(self.sal, self.p, hyv, {"poikkeama_perustelu": PERUSTELU, "luottamus": "korkea"}), 1)
        self.assertEqual(sp.kirjaa(self.sal, self.p + timedelta(days=1), hyl, {"luottamus": "matala"}), 1)

    def test_vaikutus_kulujen_jalkeen(self):
        r = {x["symbol"]: x for x in sp.tulokset(self.sal, self.mk)}
        kulu = 2 * (rajat.KULU + rajat.SLIPPAGE)
        self.assertAlmostEqual(r["BTCUSDT"]["tuotto"], 0.10)
        self.assertAlmostEqual(r["BTCUSDT"]["vaikutus"], -0.10 * 0.10 - 0.10 * kulu)   # alipaino nousevassa: tappio
        self.assertIsNone(r["ETHUSDT"]["tuotto"])   # ikkuna D+1..D+3 ei ole viela taynna
        y = sp.yhteenveto(list(r.values()))
        self.assertEqual((y["hyvaksytyt"]["n"], y["hyvaksytyt"]["valmiit"], y["hyvaksytyt"]["osumat"]), (1, 1, 0))
        self.assertEqual((y["hylatyt"]["n"], y["hylatyt"]["valmiit"]), (1, 0))

    def test_uusinta_korvaa_paivan_rivit(self):
        kaksi = {"poikkeama": True, "hyvaksytty": False, "syy": "x", "erot": {"BTCUSDT": (0.1, 0.0), "ETHUSDT": (0.1, 0.0)}}
        sp.kirjaa(self.sal, self.p, kaksi, {})
        sp.kirjaa(self.sal, self.p, {"poikkeama": True, "hyvaksytty": False, "syy": "x", "erot": {"ETHUSDT": (0.1, 0.0)}}, {})
        self.assertEqual(self.sal.execute("SELECT symbol FROM saanto_poikkeamat WHERE paiva=?", (self.p.isoformat(),)).fetchall(), [("ETHUSDT",)])

    def test_kirjaus_ei_kaada(self):
        self.assertEqual(sp.kirjaa(self.sal, self.p, {"poikkeama": False}, None), 0)
        rikki = mock.Mock()
        rikki.execute.side_effect = sqlite3.OperationalError("lukittu")
        self.assertEqual(sp.kirjaa(rikki, self.p, {"poikkeama": True, "hyvaksytty": False, "syy": "x", "erot": {"A": (0, 1)}}, {}), "OperationalError")

    def test_raportti_ja_tyhja(self):
        t = sp.raportti(self.sal, self.mk)
        self.assertIn("Hyvaksytyt (toteutuivat): 1 kolikkorivia 1 paivalta, valmiita 1", t)
        self.assertIn("Hylatyt (mita olisi kaynyt): 1 kolikkorivia 1 paivalta, valmiita 0", t)
        self.assertIn("ei kirjattuja", sp.raportti(salkku.avaa(":memory:"), self.mk))


class MainTesti(unittest.TestCase):
    """Kulkee paiva.main():n ja salkkuraportti.main():n kautta tiedostokannoilla."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        mk = luo_kanta(SYM, paivia=140, loppu_ms=D_MS + 3 * PV)
        self.mk_polku = os.path.join(self.d.name, "markkina.db")
        kohde = sqlite3.connect(self.mk_polku)
        mk.backup(kohde)
        kohde.close()
        self.saanto = saantosalkku.trendi_painot(sp.MarkkinaSulut(mk), D_MS, set(SYM), sp.IKKUNA, sp.OSUUS)
        self.sal_polku = os.path.join(self.d.name, "salkku_testi.db")
        sal = salkku.avaa(self.sal_polku)
        salkku._aseta(sal, "viimeisin_paiva", (D - timedelta(days=1)).isoformat())
        salkku._aseta(sal, "aloituspaiva", (D - timedelta(days=1)).isoformat())
        sal.close()
        self.env = os.path.join(self.d.name, "llm.env")
        with open(self.env, "w") as f:
            f.write("LLM_BASE_URL=http://testi.invalid/v1\nLLM_API_KEY=testiarvo\n")

    def tearDown(self):
        self.d.cleanup()

    def test_main_saanto_pohjana_ja_poikkeamaraportti(self):
        # D (ma): malli poikkeaa perustellusti -> hyvaksytaan; D+1..D+2 (data loppuu): malli poikkeaa ilman perustelua -> saanto
        vastaukset = iter([analyysi({"BTCUSDT": 0.03}), HYVAKSY] + [analyysi({"BTCUSDT": 0.10}, poikkeama=None), HYVAKSY] * 2)
        http = mock.Mock(side_effect=lambda url, avain, payload: {"choices": [{"message": {"content": next(vastaukset)}}], "usage": {}})
        argv = ["paiva.py", "--malli", "flash", "--salkku-db", self.sal_polku, "--llm-env", self.env, "--ei-tg"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(config, "DB_POLKU", self.mk_polku), \
                mock.patch.object(config, "SYMBOLIT", SYM), mock.patch("llm._http_post", http), \
                mock.patch.object(tapahtumat, "POLKU", os.path.join(self.d.name, "t.jsonl")), \
                mock.patch.dict(os.environ, {"KAUPPA_SAANTO_POHJA": "1"}), mock.patch("builtins.print"):
            os.environ.pop("KAUPPA_KONSENSUS", None)
            self.assertEqual(paiva.main(), 0)
        sal = salkku.avaa(self.sal_polku)
        self.assertEqual(ehdotus_kannasta(sal, D), {"BTCUSDT": 0.03})
        rivit = sal.execute("SELECT paiva, hyvaksytty FROM saanto_poikkeamat ORDER BY paiva, symbol").fetchall()
        n_hyv = len(sp.erot(self.saanto, {"BTCUSDT": 0.03}))
        n_hyl = len(sp.erot(self.saanto, {"BTCUSDT": 0.10}))
        self.assertEqual([p for p, h in rivit if h], [D.isoformat()] * n_hyv)
        self.assertEqual(len([p for p, h in rivit if not h]), 2 * n_hyl)
        for k in range(1, 3):   # tiistaista eteenpain: perustelematon poikkeama hylataan -> maanantain saanto palaa voimaan
            p = D + timedelta(days=k)
            self.assertEqual(ehdotus_kannasta(sal, p), self.saanto)
        self.assertGreater(sal.execute("SELECT COUNT(*) FROM kaupat WHERE paiva=?", ((D + timedelta(days=1)).isoformat(),)).fetchone()[0], 0)
        sal.close()
        tulos = []
        with mock.patch("builtins.print", side_effect=lambda *a: tulos.append(" ".join(map(str, a)))):
            rc = salkkuraportti.main(["--salkku-db", self.sal_polku, "--markkina", self.mk_polku, "--poikkeamat", "--ei-tg",
                                      "--paiva", (D + timedelta(days=2)).isoformat()])
        self.assertEqual(rc, 0, tulos)
        teksti = "\n".join(tulos)
        self.assertIn("Hyvaksytyt (toteutuivat): %d kolikkorivia 1 paivalta, valmiita %d," % (n_hyv, n_hyv), teksti)   # D..D+2 taynna
        self.assertIn("Hylatyt (mita olisi kaynyt): %d kolikkorivia 2 paivalta, valmiita 0," % (2 * n_hyl), teksti)   # ikkuna kesken
        with mock.patch("builtins.print", side_effect=lambda *a: tulos.append(" ".join(map(str, a)))):
            tulos.clear()
            self.assertEqual(sp.main(["--salkku-db", self.sal_polku, "--markkina", self.mk_polku]), 0)
        self.assertTrue(tulos[0].startswith("Saantopohjan poikkeamat (3 pv"), tulos)


if __name__ == "__main__":
    unittest.main()
