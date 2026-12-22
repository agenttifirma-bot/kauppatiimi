"""Paperisalkku "claude": tavoitejakauman paattaa pilvi-Claude kerran viikossa (A1387, Tony 21.12.2026).

Paivaajo EI kutsu mallia. Se lukee jakaumatiedoston (JSON), tarkistaa sen ja tasapainottaa salkun tavoitteeseen
samalla simulaattorilla kuin flash- ja pro-salkut (salkku.suorita_paiva: samat riskirajat, kulut, slippage,
hatajarru ja kauppamaararaja). Aloitus kuten flash/pro: rajat.ALKUPAOMA (10 000 USDT, paperi), forward-only.

Jakaumatiedosto (jakauma/claude.json, ks. jakauma/README.md):
  {"versio": 1, "salkku": "claude", "paatetty": "YYYY-MM-DD", "painot": {"BTCUSDT": 0.15, ...},
   "paattaja": "pilvi-Claude", "perustelu": "..."}
  painot 0..1, summa <= 1, loput kateista. Kolikon pitaa olla config.SYMBOLIT-listassa.
  Riskivahti rajaa toteutuksessa silti: enintaan rajat.MAX_POSITIO per kolikko ja kateista vahintaan
  rajat.KATEISPUSKURI_MIN (eli kolikoita yhteensa enintaan 0,90).

Saannot (fail closed):
  - virheellinen tai puuttuva tiedosto (myos jos valimuisti tai paikallinen kopio on virheellinen), tuntematon kolikko, paino tai summa rajojen ulkopuolella -> ei kauppoja
    (positiot pidetaan), halytys
  - jakauma on voimassa paatospaivaa SEURAAVASTA paivasta (ei tietoa tulevasta); sita ennen positiot pidetaan
  - vanhentunut jakauma (paiva - paatetty > MAX_IKA_PV) -> nykyiset positiot pidetaan, ei uusia ostoja, halytys
  - kulusuodatin: kauppa vain, jos jonkin kolikon (tai kateisen) poikkeama riskivahdin rajaamasta tavoitteesta
    on yli KYNNYS (5 %-yks); muuten nykyiset painot pidetaan
  - kolikko, joka on SYMBOLIT-listassa mutta ei paivan universumissa (sama 20 kolikon universumi kuin flash/pro),
    jatetaan pois tavoitteesta (myydaan, kuten flash/pro-salkuissa) ja siita tulee huomautus

Lahde: paikallinen tiedosto (oletus koodihakemiston jakauma/claude.json) ja valinnaisesti --hae-main, joka hakee
saman tiedoston julkisen repon main-haarasta (raw.githubusercontent.com, ei tunnusta) ja tallentaa kelvollisen
kopion valimuistiin. Onnistunut haku on maaraava; jos haku epaonnistuu, kaytetaan valimuistin ja paikallisen
tiedoston uudempaa (paatetty-paivan mukaan, tasapelissa paikallinen). Jos jompikumpi olemassa oleva on virheellinen,
ei kauppoja (fail closed).

Kaytto (koodihakemistosta): python3 claude_salkku.py [--salkku-db P] [--jakauma P] [--hae-main] [--ei-tg]
         python3 claude_salkku.py --tarkista P      (vain tiedoston tarkistus, ei kauppoja eika kantaa)
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

import config
import rajat
import riskivahti
import salkku

NIMI = "claude"
SALKKU_DB = os.environ.get("KAUPPA_CLAUDE_DB", "/srv/kauppa/data/salkku_claude.db")
JAKAUMA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jakauma", "claude.json")
VALIMUISTI = os.environ.get("KAUPPA_CLAUDE_JAKAUMA_VALIMUISTI", "/srv/kauppa/data/claude_jakauma.json")
JAKAUMA_URL = "https://raw.githubusercontent.com/tonyweckstrom1987/kauppatiimi/main/jakauma/claude.json"
VERSIO = 1
KYNNYS = 0.05            # kulusuodatin: kauppa vain, jos poikkeama tavoitteesta > 5 %-yks
MAX_IKA_PV = 9           # yli 9 pv vanha jakauma -> pidetaan positiot, ei ostoja, halytys
MAX_KOKO = 20000         # tavua; isompi tiedosto hylataan
MAX_PERUSTELU = 2000
SALLITUT_AVAIMET = {"versio", "salkku", "paatetty", "painot", "paattaja", "perustelu"}
PAKOLLISET = {"versio", "salkku", "paatetty", "painot"}
SYMBOLI_RE = re.compile(r"^[A-Z0-9]{2,20}USDT\Z")
HALYTYS_AVAIN = "claude_halytys_pvm"
PV = 86400000


class Jakaumavirhe(Exception):
    pass


# ---------- jakauma ----------

def _ei_vakioita(nimi):
    raise ValueError("NaN/Infinity ei kelpaa")


def _ei_toistoja(parit):
    d = {}
    for k, v in parit:
        if k in d:
            raise ValueError("toistuva avain")
        d[k] = v
    return d


def jasenna(teksti, tunnetut=None, tanaan=None):
    """Jakaumatiedoston teksti -> {"paatetty": date, "painot": {symbol: float}, "sha": str}.
    Nostaa Jakaumavirhe, jos jokin ehto ei tayty (fail closed). tunnetut: sallitut symbolit (oletus config.SYMBOLIT).
    tanaan: paatetty saa olla enintaan tanaan + 1 pv (aikavyohykevara)."""
    if isinstance(teksti, bytes):
        if len(teksti) > MAX_KOKO:
            raise Jakaumavirhe("tiedosto liian suuri")
        try:
            teksti = teksti.decode("utf-8")
        except UnicodeDecodeError:
            raise Jakaumavirhe("ei UTF-8")
    if len(teksti.encode("utf-8")) > MAX_KOKO:
        raise Jakaumavirhe("tiedosto liian suuri")
    try:
        d = json.loads(teksti, parse_constant=_ei_vakioita, object_pairs_hook=_ei_toistoja)
    except ValueError:
        raise Jakaumavirhe("ei kelvollista JSONia")
    if not isinstance(d, dict):
        raise Jakaumavirhe("juuri ei ole olio")
    puuttuu = PAKOLLISET - set(d)
    if puuttuu:
        raise Jakaumavirhe("puuttuva kentta: %s" % ", ".join(sorted(puuttuu)))
    ylim = set(d) - SALLITUT_AVAIMET
    if ylim:
        raise Jakaumavirhe("tuntematon kentta: %s" % ", ".join(sorted(ylim))[:80])
    if d["versio"] != VERSIO or isinstance(d["versio"], bool):
        raise Jakaumavirhe("versio ei ole %d" % VERSIO)
    if d["salkku"] != NIMI:
        raise Jakaumavirhe("salkku ei ole %s" % NIMI)
    if not isinstance(d["paatetty"], str) or not re.match(r"^\d{4}-\d{2}-\d{2}\Z", d["paatetty"]):
        raise Jakaumavirhe("paatetty ei ole muotoa YYYY-MM-DD")
    try:
        paatetty = date.fromisoformat(d["paatetty"])
    except ValueError:
        raise Jakaumavirhe("paatetty ei ole paivamaara")
    tanaan = tanaan or datetime.now(timezone.utc).date()
    if paatetty > tanaan + timedelta(days=1):
        raise Jakaumavirhe("paatetty on tulevaisuudessa")
    for k in ("paattaja", "perustelu"):
        if k in d and (not isinstance(d[k], str) or len(d[k]) > MAX_PERUSTELU):
            raise Jakaumavirhe("%s ei ole merkkijono (enintaan %d merkkia)" % (k, MAX_PERUSTELU))
    p = d["painot"]
    if not isinstance(p, dict):
        raise Jakaumavirhe("painot ei ole olio")
    tunnetut = set(config.SYMBOLIT) if tunnetut is None else set(tunnetut)
    painot = {}
    for s, w in p.items():
        if not isinstance(s, str) or not SYMBOLI_RE.match(s) or s not in tunnetut:
            raise Jakaumavirhe("tuntematon kolikko: %s" % (str(s)[:24],))
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w) or not (0.0 <= w <= 1.0):
            raise Jakaumavirhe("paino ei ole 0..1: %s" % s)
        painot[s] = float(w)
    if sum(painot.values()) > 1.0 + 1e-9:
        raise Jakaumavirhe("painojen summa yli 1")
    return {"paatetty": paatetty, "painot": painot, "sha": hashlib.sha256(teksti.encode("utf-8")).hexdigest()[:12]}


def lue_tiedosto(polku, tanaan=None):
    """(jakauma, None) tai (None, virheteksti). Puuttuva tiedosto on virhe."""
    try:
        with open(polku, "rb") as f:
            raaka = f.read(MAX_KOKO + 1)
    except OSError as e:
        return None, "tiedostoa ei voi lukea (%s)" % type(e).__name__
    try:
        return jasenna(raaka, tanaan=tanaan), None
    except Jakaumavirhe as e:
        return None, str(e)


def hae_main(url=JAKAUMA_URL, hae=None):
    """Hakee jakauman julkisesta main-haarasta. hae(url) -> bytes (testeissa korvataan). Virhe nousee."""
    if hae is None:
        def hae(u):
            pyynto = urllib.request.Request(u, headers={"User-Agent": "kauppatiimi-claude/1", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(pyynto, timeout=20) as r:
                return r.read(MAX_KOKO + 1)
    return hae(url)


def _kirjoita_atomisesti(polku, data):
    tmp = polku + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, polku)


def valitse_jakauma(paikallinen, valimuisti=None, hae=False, hakija=None, tanaan=None):
    """Palauttaa (jakauma tai None, lahde, huomautukset). Ks. moduulin ohje: onnistunut haku on maaraava."""
    huom = []
    if hae:
        try:
            raaka = hae_main(hae=hakija)
        except Exception as e:   # verkko: jatketaan valimuistilla/paikallisella, vain tyyppi
            huom.append("haku mainista epaonnistui (%s)" % type(e).__name__)
        else:
            try:
                j = jasenna(raaka, tanaan=tanaan)
            except Jakaumavirhe as e:
                return None, "main", huom + ["main: %s" % e]
            if valimuisti:
                try:
                    _kirjoita_atomisesti(valimuisti, raaka)
                except OSError as e:
                    huom.append("valimuistia ei voitu kirjoittaa (%s)" % type(e).__name__)
            return j, "main", huom
    ehdokkaat, virheet = [], []
    for lahde, polku in (("valimuisti", valimuisti), ("repo", paikallinen)):
        if not polku or not os.path.exists(polku):
            continue
        j, v = lue_tiedosto(polku, tanaan)
        if j:
            ehdokkaat.append((j["paatetty"], lahde, j))
        else:
            virheet.append("%s: %s" % (lahde, v))
    if virheet or not ehdokkaat:   # fail closed: mikaan olemassa oleva lahde ei saa olla virheellinen
        return None, "-", huom + (virheet or ["jakaumaa ei ole"])
    ehdokkaat.sort(key=lambda x: (x[0], x[1] == "repo"))   # tasapelissa koodihakemiston (Tonyn kayttoonottama) tiedosto
    _p, lahde, j = ehdokkaat[-1]
    return j, lahde, huom + virheet


# ---------- paivan tavoite ----------

def _avaushinnat(markkina, paiva, symbolit):
    d_ms = int(datetime(paiva.year, paiva.month, paiva.day, tzinfo=timezone.utc).timestamp() * 1000)
    ulos = {}
    for s in symbolit:
        h = salkku._hinnat(markkina, s, d_ms)
        if h is None:
            return None
        ulos[s] = h[0]
    return ulos


def nykypainot(con, markkina, paiva):
    """Nykyiset painot paivan avaushinnoilla (sama arvostus kuin salkku.suorita_paiva). None, jos hinta puuttuu."""
    omat = salkku.positiot(con)
    hinnat = _avaushinnat(markkina, paiva, omat)
    if hinnat is None:
        return None
    v = salkku.kateinen(con) + sum(omat[s] * hinnat[s] for s in omat)
    if v <= 0:
        return None
    return {s: omat[s] * hinnat[s] / v for s in omat}


def poikkeama(nyky, tavoite):
    """Suurin itseisarvoinen ero kolikoittain ja kateisessa (osuuksina)."""
    kaikki = set(nyky) | set(tavoite)
    ero = max([abs(nyky.get(s, 0.0) - tavoite.get(s, 0.0)) for s in kaikki] or [0.0])
    kat = abs((1 - sum(nyky.values())) - (1 - sum(tavoite.values())))
    return max(ero, kat)


def paivan_ehdotus(con, markkina, paiva, jakauma, universumi):
    """Palauttaa (ehdotus, tila, huomautukset). tila: ok | kynnys | ei_voimassa | vanha | virhe.
    ehdotus on aina joko tavoite tai nykyiset painot (= ei kauppoja); None vain kun nykypainoja ei voi laskea."""
    huom = []
    nyky = nykypainot(con, markkina, paiva)
    if jakauma is None:
        return (nyky if nyky is not None else None), "virhe", huom
    if paiva <= jakauma["paatetty"]:
        huom.append("jakauma paatetty %s, voimassa vasta seuraavasta paivasta: positiot pidetaan" % jakauma["paatetty"])
        return nyky, "ei_voimassa", huom
    ika = (paiva - jakauma["paatetty"]).days
    if ika > MAX_IKA_PV:
        huom.append("jakauma vanhentunut (%d pv > %d): positiot pidetaan, ei uusia ostoja" % (ika, MAX_IKA_PV))
        return nyky, "vanha", huom
    tavoite = {}
    for s, w in sorted(jakauma["painot"].items()):
        if s not in universumi:
            huom.append("%s ei ole paivan universumissa: jatetaan pois tavoitteesta" % s)
            continue
        if w > 0:
            tavoite[s] = w
    try:
        rajattu, h = riskivahti.siisti_ehdotus(tavoite, universumi)
    except riskivahti.Ehdotusvirhe as e:   # ei pitaisi tapahtua (tarkistettu yllä); fail closed
        huom.append("tavoite hylatty: %s" % e)
        return nyky, "virhe", huom
    huom += h
    if nyky is None:
        return tavoite, "ok", huom
    pk = poikkeama(nyky, rajattu)
    ulkona = sorted(s for s, w in nyky.items() if w > 0 and s not in universumi)
    if ulkona:   # universumista pudonnut omistus myydaan kuten flash/pro-salkuissa (kynnys ei pida sita)
        huom.append("universumin ulkopuolinen omistus %s: tasapainotus" % ", ".join(ulkona))
        return tavoite, "ok", huom
    if pk <= KYNNYS:
        huom.append("poikkeama %.1f %%-yks <= kynnys %.0f: ei kauppoja" % (pk * 100, KYNNYS * 100))
        return nyky, "kynnys", huom
    huom.append("poikkeama %.1f %%-yks > kynnys %.0f: tasapainotus" % (pk * 100, KYNNYS * 100))
    return tavoite, "ok", huom


def aja_paiva(con, markkina, paiva, jakauma, universumi):
    """Yksi simulaatiopaiva. Palauttaa (sim, tila, huomautukset). Salkku sallii myos nykyiset omistukset
    (pito toimii), mutta tavoitteessa on vain universumin kolikoita (muut myydaan kuten flash/pro-salkuissa)."""
    ehdotus, tila, huom = paivan_ehdotus(con, markkina, paiva, jakauma, universumi)
    sallitut = set(universumi) | set(salkku.positiot(con))
    sim = salkku.suorita_paiva(con, markkina, paiva, ehdotus, sallitut)
    if jakauma is not None:
        salkku._aseta(con, "claude_jakauma", "%s %s" % (jakauma["paatetty"].isoformat(), jakauma["sha"]))
    return sim, tila, huom


def halyta(con, teksti, env_tg, tanaan, laheta=None):
    """Enintaan yksi halytys vuorokaudessa (UTC). Merkinta vain onnistuneen lahetyksen jalkeen. Ei kaada ajoa."""
    try:
        if salkku._hae(con, HALYTYS_AVAIN) == tanaan.isoformat():
            return False
        if laheta is None:
            import notify
            laheta = notify.laheta
        if not laheta(teksti, env_tg):
            return False
        salkku._aseta(con, HALYTYS_AVAIN, tanaan.isoformat())
        return True
    except Exception as e:
        print("halytys epaonnistui: %s" % type(e).__name__)
        return False


def jakaumarivi(jakauma, lahde, tila, paiva):
    if jakauma is None:
        return "Jakauma: PUUTTUU TAI VIRHEELLINEN -> ei kauppoja (tila %s)" % tila
    return "Jakauma: paatetty %s (ika %d pv, lahde %s, %s) | tila %s | kynnys %.0f %%-yks" % (
        jakauma["paatetty"], (paiva - jakauma["paatetty"]).days, lahde, jakauma["sha"], tila, KYNNYS * 100)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Paperisalkku claude: viikoittainen tavoitejakauma, paivittainen tasapainotus")
    ap.add_argument("--salkku-db", default=SALKKU_DB)
    ap.add_argument("--jakauma", default=JAKAUMA, help="paikallinen jakaumatiedosto (oletus koodihakemiston jakauma/claude.json)")
    ap.add_argument("--hae-main", action="store_true", help="hae jakauma julkisen repon main-haarasta (ei tunnusta)")
    ap.add_argument("--valimuisti", default=VALIMUISTI)
    ap.add_argument("--tarkista", metavar="POLKU", help="tarkista vain jakaumatiedosto ja tulosta tulos")
    ap.add_argument("--tg-env", default="/srv/kauppa/.env")
    ap.add_argument("--ei-tg", action="store_true")
    a = ap.parse_args(argv)
    if a.tarkista:
        j, v = lue_tiedosto(a.tarkista)
        if j is None:
            print("Jakauma VIRHEELLINEN: %s" % v)
            return 2
        print("Jakauma OK: paatetty %s, kolikot %s, kateista %.2f" % (
            j["paatetty"], ", ".join("%s %.3f" % kv for kv in sorted(j["painot"].items())) or "-", 1 - sum(j["painot"].values())))
        return 0
    if os.path.exists(rajat.PYSAYTYS):
        print("Kauppatiimi (claude): PYSAYTETTY (kill switch), ei ajoa")
        return 0
    import db
    import llm
    import notify
    import paiva as paivamoduuli
    import universumi as uni
    try:
        env_tg = {} if a.ei_tg else llm.lue_env(a.tg_env)
    except llm.LLMVirhe:
        env_tg = {}
    jakauma, lahde, jhuom = valitse_jakauma(a.jakauma, a.valimuisti, a.hae_main)
    markkina = db.avaa(config.DB_POLKU)
    sal = salkku.avaa(a.salkku_db)
    viim = paivamoduuli.viimeisin_paiva(markkina)
    if viim is None:
        print("ei markkinadataa")
        return 2
    edellinen = salkku._hae(sal, "viimeisin_paiva")
    if edellinen is None:
        paivat = [viim]
        salkku._aseta(sal, "aloituspaiva", viim.isoformat())
    else:
        paivat, p = [], date.fromisoformat(edellinen) + timedelta(days=1)
        while p <= viim:
            paivat.append(p)
            p += timedelta(days=1)
    if not paivat:
        print("ei uutta paivaa")
        return 0
    tanaan = datetime.now(timezone.utc).date()
    virheita = 0
    for p in paivat:
        universumi = {s for s, _ in uni.universumi(markkina, paivamoduuli._ms(p))}
        try:
            sim, tila, huom = aja_paiva(sal, markkina, p, jakauma, universumi)
        except salkku.Datavirhe as e:
            msg = "Kauppatiimi (claude) %s: DATAVIRHE, keskeytetty (%s)" % (p, type(e).__name__)
            print(msg)
            if not a.ei_tg:
                notify.laheta(msg, env_tg)
            return 2
        t = {"paiva": p.isoformat(), "malli": NIMI, "analyytikko": None, "kriitikko": None,
             "virhe": ("jakauma: " + "; ".join(jhuom)[:300]) if jakauma is None else None, "sim": sim,
             "toteutuneet": paivamoduuli._kirjaa_toteutuneet(sal)}
        msg = paivamoduuli.raportti(t, sal, markkina).split("\n")
        lisa = [jakaumarivi(jakauma, lahde, tila, p)] + ["Huom: " + h for h in (jhuom if jakauma else []) + huom][:4]
        msg = "\n".join(msg[:1] + lisa + msg[1:])
        print(msg)
        if not a.ei_tg:
            notify.laheta(msg, env_tg)
        if tila in ("virhe", "vanha"):
            virheita += tila == "virhe"
            syy = ("jakauma puuttuu tai on virheellinen: " + "; ".join(jhuom)[:300]) if tila == "virhe" else huom[0]
            h = "Kauppatiimi HALYTYS (claude) %s: %s. Pilvi-Claude: kirjoita uusi jakauma/claude.json." % (p, syy)
            print(h)
            if not a.ei_tg:
                halyta(sal, h, env_tg, tanaan)
    return 1 if virheita else 0


if __name__ == "__main__":
    sys.exit(main())
