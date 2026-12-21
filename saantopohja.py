"""Trendisaanto paivaajon pohjaksi, kielimalli vain perusteltuihin poikkeamiin (A1369 kohta 4).

OLETUS POIS: toimii vain, jos KAUPPA_SAANTO_POHJA=1. Pois paalta paivaajo toimii kuten ennen (mallin ehdotus).
Paalla:
  1. Pohja on trendisaanto (saantosalkku.trendi_painot: kolikko mukaan, jos eilinen sulku > 100 pv keskiarvo,
     tasapainot, yhteensa osuus() = KAUPPA_SAANTO_OSUUS (oletus 0,3, sallittu 0 < x <= 0,8; muu arvo -> oletus),
     yksittainen enintaan rajat.MAX_POSITIO). Tavoitepainot lasketaan maanantain datasta ja
     pysyvat samoina koko viikon (backtestin trendi(reb=7) laskee 7 pv valein aloituspaivasta, ei maanantaista).
  2. Mallille kerrotaan saannon ehdotus. Jos analyytikon ehdotus poikkeaa saannosta, poikkeama
     hyvaksytaan vain, jos KAIKKI ehdot tayttyvat: vastauksessa on poikkeama_perustelu (vahintaan MIN_PERUSTELU
     merkkia), luottamus >= raja (oletus korkea, KAUPPA_SAANTO_LUOTTAMUS=keskitaso loysentaa) ja perustelussa ei ole
     taulukosta puuttuvia lukuja tai symboleja (tarkistus.tarkista_perustelu). Muuten saanto voittaa.
     Kriitikko sailyttaa jarruvallan: sen pienennys tai hylkays koskee voittajaa (saantoa tai poikkeamaa).
     Huom: tarkista_perustelu ohittaa kokonaisluvut 0-100 ilman %-merkkia, joten lukutarkistus on osittainen.
  Fail closed (paiva.aja_paiva): mika tahansa tulos['virhe'] (tyhja universumi, LLM-kutsukatto, ristiriitaiset
     valitsimet) -> ei kauppoja, ei saantoakaan. Ainoa poikkeus on mallivirhe datan ollessa kunnossa (LLMVirhe tai
     Vastausvirhe): silloin saanto saa kayda kauppaa vain, jos KAUPPA_SAANTO_MALLIVIRHE=1 (oletus pois).
     KAUPPA_KONSENSUS=1 yhdessa taman kanssa estetaan (paiva.main palauttaa 3, aja_paiva fail closed).
  3. Jokainen poikkeama (hyvaksytty tai hylatty) kirjataan salkkukannan tauluun saanto_poikkeamat: paiva, kolikko,
     saannon ja mallin paino, perustelu, luottamus, hyvaksytty, syy. Kirjaus ei koskaan kaada ajoa eika kommitoi:
     rivit tallentuvat paivaajon omassa commitissa (salkku), ja keskeneraiset rivit perutaan savepointilla.
  4. tulokset()/raportti() laskevat jalkikateen poikkeaman 3 paivan vaikutuksen (vain luku).
Ei koske salkku.py:hyn, riskivahti.py:hyn eika rajoihin: salkku siivoaa lopullisen ehdotuksen omilla rajoillaan.
Paperiraha. Puhdasta koodia, ei omia LLM-kutsuja."""
import argparse
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone

import konsensus
import rajat
import saantosalkku
import tarkistus

PV = 86400000
TOLERANSSI = 0.005        # alle 0,5 %-yks. ero saannon painoon ei ole poikkeama (sama kuin rajat.MIN_KAUPPA_OSUUS)
MIN_PERUSTELU = 20        # poikkeama_perustelu vahintaan nain monta merkkia (tyhja tai "ok" ei kelpaa)
LUOTTAMUS = {"matala": 0, "keskitaso": 1, "korkea": 2}
OLETUSRAJA = "korkea"
IKKUNA = 100              # samat kiinteat parametrit kuin saantosalkku.strategiat()["trendi100"]
OSUUS_OLETUS = 0.3       # sijoitusaste; 0,8 tuotti paperijaksolla -25 % ja hatajarrun (vertailu 2026-12-20)
OSUUS_MAX = 0.8
TASAPAINOTUSPAIVA = 0     # maanantai
TULOS_PV = 3              # poikkeaman seurantaikkuna (paivaa, kauppapaiva mukaan lukien)


def kaytossa(env=None):
    return (os.environ if env is None else env).get("KAUPPA_SAANTO_POHJA") == "1"


def mallivirhe_sallittu(env=None):
    """KAUPPA_SAANTO_MALLIVIRHE=1: saanto saa kayda kauppaa, kun mallikutsu epaonnistui mutta data on kunnossa. Oletus pois."""
    return (os.environ if env is None else env).get("KAUPPA_SAANTO_MALLIVIRHE") == "1"


def osuus(env=None):
    """Saannon sijoitusaste KAUPPA_SAANTO_OSUUS. Tyhja, ei-luku tai alueen 0 < x <= OSUUS_MAX ulkopuolella -> OSUUS_OLETUS."""
    r = (os.environ if env is None else env).get("KAUPPA_SAANTO_OSUUS")
    try:
        x = float(r)
    except (TypeError, ValueError):
        return OSUUS_OLETUS
    return x if 0 < x <= OSUUS_MAX else OSUUS_OLETUS


def luottamusraja(env=None):
    """keskitaso tai korkea. Tuntematon tai matala -> korkea (tiukempi)."""
    r = (os.environ if env is None else env).get("KAUPPA_SAANTO_LUOTTAMUS", OLETUSRAJA)
    return r if r in ("keskitaso", "korkea") else OLETUSRAJA


def _ms(p):
    return int(datetime(p.year, p.month, p.day, tzinfo=timezone.utc).timestamp() * 1000)


class MarkkinaSulut:
    """sulut(symbol, d_ms, n) markkinakannasta samalla semantiikalla kuin backtest.Data: n perakkaista sulkua ennen d_ms, aukko -> None."""

    def __init__(self, markkina):
        self.m = markkina

    def sulut(self, symbol, d_ms, n):
        rivit = dict(self.m.execute("SELECT ts, close FROM hinnat WHERE symbol=? AND ts>=? AND ts<?",
                                    (symbol, d_ms - n * PV, d_ms)).fetchall())
        ulos = []
        for k in range(n, 0, -1):
            v = rivit.get(d_ms - k * PV)
            if v is None:
                return None
            ulos.append(v)
        return ulos


def saannon_ehdotus(markkina, sal, paiva, sallitut, osuus_=None):
    """Saannon tavoitepainot paivalle D: viimeisimman maanantain (D mukaan lukien) trendisaanto, vain paivan universumin kolikot.
    Kiinteat tavoitepainot koko viikon (kuten backtestin trendi(reb=7)): simulaattori tasapainottaa ajautuman, ja
    hyvaksytty poikkeama on voimassa vain sen paivan. sal-parametri sailyy rajapinnassa, saanto ei riipu salkun tilasta."""
    maanantai = paiva - timedelta(days=(paiva.weekday() - TASAPAINOTUSPAIVA) % 7)
    w = saantosalkku.trendi_painot(MarkkinaSulut(markkina), _ms(maanantai), set(sallitut), IKKUNA,
                                    osuus() if osuus_ is None else osuus_)
    return {s: x for s, x in w.items() if s in sallitut}


def ohje(saanto):
    """Lisays analyytikon system-promptiin: saannon ehdotus ja poikkeaman ehdot."""
    return ("\nBASELINE RULE: a fixed trend rule decides by default. Rule target weights for today: %s "
            "(unlisted symbols mean 0). If you agree, return the rule weights. You may deviate only with a specific reason "
            "from the <data> block; then add the field \"poikkeama_perustelu\" (max 300 chars, why the rule is wrong today, "
            "only numbers that appear in the table) and set luottamus honestly. A deviation without poikkeama_perustelu or "
            "without high enough luottamus is ignored and the rule is used." % json.dumps(saanto or {}, sort_keys=True))


def erot(saanto, malli, tol=TOLERANSSI):
    """{symbol: (saannon paino, mallin paino)} kolikoille, joissa ero > tol."""
    saanto, malli = saanto or {}, malli or {}
    ulos = {}
    for s in sorted(set(saanto) | set(malli)):
        a, b = float(saanto.get(s, 0.0)), float(malli.get(s, 0.0))
        if abs(a - b) > tol:
            ulos[s] = (a, b)
    return ulos


def paata(saanto, malli, analyytikko, taulukko_teksti, raja=OLETUSRAJA):
    """Palauttaa (lopullinen ehdotus, tieto). tieto = {'poikkeama': bool, 'hyvaksytty': bool, 'syy': str, 'erot': {...}}.
    malli = analyytikon ehdotus ennen kriitikkoa (None: virhe tai en tieda -> ei poikkeamaa, saanto)."""
    if malli is None:
        return saanto, {"poikkeama": False, "hyvaksytty": False, "syy": "ei mallin ehdotusta", "erot": {}}
    e = erot(saanto, malli)
    if not e:
        return saanto, {"poikkeama": False, "hyvaksytty": False, "syy": "sama kuin saanto", "erot": {}}
    a = analyytikko or {}
    perustelu = a.get("poikkeama_perustelu")
    syy = None
    if not isinstance(perustelu, str) or len(perustelu.strip()) < MIN_PERUSTELU:
        syy = "poikkeama_perustelu puuttuu"
    elif LUOTTAMUS.get(a.get("luottamus"), -1) < LUOTTAMUS[raja]:
        syy = "luottamus %s < %s" % (a.get("luottamus"), raja)
    else:
        keksitty = tarkistus.tarkista_perustelu(perustelu, taulukko_teksti)
        if keksitty:
            syy = "perustelussa lukuja/symboleja, joita taulukossa ei ole (%d)" % len(keksitty)
    if syy:
        return saanto, {"poikkeama": True, "hyvaksytty": False, "syy": syy, "erot": e}
    return malli, {"poikkeama": True, "hyvaksytty": True, "syy": "ehdot tayttyivat", "erot": e}


TAULU = ("CREATE TABLE IF NOT EXISTS saanto_poikkeamat (paiva TEXT NOT NULL, symbol TEXT NOT NULL, saanto REAL NOT NULL, "
         "malli REAL NOT NULL, hyvaksytty INTEGER NOT NULL, syy TEXT, perustelu TEXT, luottamus TEXT, PRIMARY KEY (paiva, symbol))")


def lopullinen(ehdotus, kritiikki):
    """Kriitikon paatos voittajaan (saanto tai hyvaksytty poikkeama). Ei kriitikkoa -> ennallaan; hylkaa -> None (ei kauppoja)."""
    if ehdotus is None or not kritiikki:
        return ehdotus
    if kritiikki["paatos"] == "hylkaa":
        return None
    k = kritiikki["kerroin"] if kritiikki["paatos"] == "pienenna" else 1.0
    return {s: w * k for s, w in ehdotus.items()}


def kirjaa(sal, paiva, tieto, analyytikko):
    """Kirjaa poikkeaman jokaisen kolikon omana rivinaan. Palauttaa rivien maaran tai virheen tyypin nimen (ei koskaan nosta).
    Ei kommitoi: rivit jaavat avoimeen transaktioon ja tallentuvat paivaajon commitissa (salkku.suorita_paiva). Jos
    paivaajo kaatuu ennen sita, rivit eivat jaa kantaan. Kirjausvirhe perutaan savepointiin, joten osittainen kirjaus
    (esim. DELETE ilman INSERTia) ei paady paivaajon commitiin."""
    if not tieto.get("poikkeama"):
        return 0
    a = analyytikko or {}
    savepoint = False
    try:
        if not sal.in_transaction:
            sal.execute("BEGIN")   # muuten uloin RELEASE kommitoisi
        sal.execute("SAVEPOINT saantopohja_kirjaus")
        savepoint = True
        sal.execute(TAULU)
        sal.execute("DELETE FROM saanto_poikkeamat WHERE paiva=?", (paiva.isoformat(),))   # uusinta-ajo korvaa paivan rivit
        for s, (ws, wm) in tieto["erot"].items():
            sal.execute("INSERT OR REPLACE INTO saanto_poikkeamat VALUES (?,?,?,?,?,?,?,?)",
                        (paiva.isoformat(), s, ws, wm, 1 if tieto["hyvaksytty"] else 0, tieto["syy"],
                         str(a.get("poikkeama_perustelu") or "")[:300], a.get("luottamus")))
        sal.execute("RELEASE saantopohja_kirjaus")
        return len(tieto["erot"])
    except Exception as e:   # kirjaus ei saa kaataa ajoa
        if savepoint:
            try:
                sal.execute("ROLLBACK TO saantopohja_kirjaus")
                sal.execute("RELEASE saantopohja_kirjaus")
            except Exception:
                pass
        return type(e).__name__


# ---------- seuranta: 3 pv tulos jalkikateen (vain luku) ----------

def _hinta(markkina, symbol, ts, sarake):
    r = markkina.execute("SELECT %s FROM hinnat WHERE symbol=? AND ts=?" % sarake, (symbol, ts)).fetchone()
    return r[0] if r else None


def tulokset(sal, markkina, pv=TULOS_PV):
    """Poikkeamarivit 3 pv tuloksineen. Tuotto r = sulku(D+pv-1) / avaus(D) - 1 (kauppa avaushintaan kuten salkussa).
    vaikutus = (malli - saanto) * r - 2 * |malli - saanto| * (KULU + SLIPPAGE): poikkeaman osuus salkun tuotosta
    (%-yks. salkun arvosta), kun poikkeama avataan ja suljetaan kerran. Hylatylle rivillekin lasketaan, mita olisi kaynyt.
    Data puuttuu (ikkuna kesken) -> r ja vaikutus None."""
    try:
        rivit = sal.execute("SELECT paiva, symbol, saanto, malli, hyvaksytty, syy FROM saanto_poikkeamat ORDER BY paiva, symbol").fetchall()
    except sqlite3.OperationalError:
        return []
    kulu = 2 * (rajat.KULU + rajat.SLIPPAGE)
    ulos = []
    for p, s, ws, wm, hyv, syy in rivit:
        d = date.fromisoformat(p)
        o = _hinta(markkina, s, _ms(d), "open")
        c = _hinta(markkina, s, _ms(d + timedelta(days=pv - 1)), "close")
        r = (c / o - 1) if (o and c) else None
        vaik = None if r is None else (wm - ws) * r - abs(wm - ws) * kulu
        ulos.append({"paiva": p, "symbol": s, "saanto": ws, "malli": wm, "hyvaksytty": bool(hyv), "syy": syy,
                     "tuotto": r, "vaikutus": vaik})
    return ulos


def yhteenveto(rivit):
    """{'hyvaksytyt': {...}, 'hylatyt': {...}}: n, valmiit (3 pv taynna), summa (vaikutus), osumat (vaikutus > 0)."""
    ulos = {}
    for avain, hyv in (("hyvaksytyt", True), ("hylatyt", False)):
        r = [x for x in rivit if x["hyvaksytty"] is hyv]
        v = [x["vaikutus"] for x in r if x["vaikutus"] is not None]
        ulos[avain] = {"n": len(r), "valmiit": len(v), "summa": sum(v), "osumat": sum(1 for x in v if x > 0),
                       "paivia": len({x["paiva"] for x in r})}
    return ulos


def raportti(sal, markkina, pv=TULOS_PV):
    """Tekstiraportti: hyvaksyttyjen ja hylattyjen poikkeamien 3 pv vaikutus kulujen jalkeen."""
    rivit = tulokset(sal, markkina, pv)
    if not rivit:
        return "Saantopohjan poikkeamat: ei kirjattuja poikkeamia"
    y = yhteenveto(rivit)
    ulos = ["Saantopohjan poikkeamat (%d pv tulos kulujen jalkeen, %%-yks. salkun arvosta):" % pv]
    for avain, otsikko in (("hyvaksytyt", "Hyvaksytyt (toteutuivat)"), ("hylatyt", "Hylatyt (mita olisi kaynyt)")):
        t = y[avain]
        ulos.append("%s: %d kolikkorivia %d paivalta, valmiita %d, summa %+.3f, osumia %d/%d" % (
            otsikko, t["n"], t["paivia"], t["valmiit"], 100 * t["summa"], t["osumat"], t["valmiit"]))
    return "\n".join(ulos)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Saantopohjan poikkeamien 3 pv tulosraportti (vain luku)")
    ap.add_argument("--salkku-db", required=True)
    ap.add_argument("--markkina", default=None, help="oletus config.DB_POLKU")
    ap.add_argument("--immutable", action="store_true", help="vain luku -kopio, johon kukaan ei kirjoita")
    ap.add_argument("--pv", type=int, default=TULOS_PV)
    a = ap.parse_args(argv)
    if a.markkina is None:
        import config
        a.markkina = config.DB_POLKU
    tila = "immutable=1" if a.immutable else "mode=ro"
    try:
        for p in (a.salkku_db, a.markkina):
            if not os.path.exists(p):
                print("kantaa ei ole: %s" % os.path.basename(p))
                return 2
        sal = sqlite3.connect("file:%s?%s" % (a.salkku_db, tila), uri=True, timeout=30)
        markkina = sqlite3.connect("file:%s?%s" % (a.markkina, tila), uri=True, timeout=30)
        print(raportti(sal, markkina, a.pv))
    except sqlite3.Error as e:
        print("VIRHE %s" % type(e).__name__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
