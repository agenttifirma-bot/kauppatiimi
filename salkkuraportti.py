"""Salkun paivaraportti (enintaan 6 rivia) ja viikkoyhteenveto. VAIN LUKU: avaa salkku- ja markkinakannan read-only,
ei kirjoita mihinkaan, ei kutsu mallia. Tehty Tonyn asetelmaa agentti_1000 varten (4.11.2026), mutta toimii mille
tahansa salkku.py:n kannalle (flash, pro). Luvut ja tapahtumat, ei suosituksia.

Kaytto (repon juuresta):
  python3 salkkuraportti.py --salkku-db /srv/kauppa/data/salkku_agentti_1000.db --nimi agentti_1000 [--viikko] [--ei-tg]
Vertailu = sama alkupaoma passiivisena kuukausiostona (mittarit.passiiviset: 3 tasaeraa 30 pv valein, samat kulut).
Kauppamaararaja luetaan rajat.MAX_KAUPPOJA_PAIVA:sta (ei muuteta taalla).

EUR-mittari (A1369 kohta 6, oletus pois): KAUPPA_EUR_MITTARI=1 lisaa salkun arvon ja tuoton euroina. Kurssi on
EURUSDT-paivakynttila kannasta --eur-db (ladataan: python3 historia_lataus.py --eur). Paattymisarvo muunnetaan
saman paivan sulkukurssilla, alkupaoma aloituspaivan avauskurssilla. Puuttuva kurssi -> "EUR-kurssi puuttuu", ei nollaa.
Kun mittari on paalla, USDT-maaraiset luvut merkitaan USDT:ksi (oletuksena niissa on vanha euromerkki)."""
import argparse
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone

import mittarit
import rajat

RAJA_MERKKI = "kauppoja rajattu"   # salkku.py:n huomautus, kun kauppamaararaja leikkaa
EUR_PUUTTUU = "EUR-kurssi puuttuu"
MAX_LAUSE = 200


class Raporttivirhe(Exception):
    pass


def avaa_ro(polku, immutable=False):
    """Read-only-yhteys. immutable=True vain kopioille, joihin kukaan ei kirjoita (esim. /var/lib/claude-jono/kauppa)."""
    if not os.path.exists(polku):
        raise Raporttivirhe("kantaa ei ole: %s" % os.path.basename(polku))
    return sqlite3.connect("file:%s?%s" % (polku, "immutable=1" if immutable else "mode=ro"), uri=True, timeout=30)


def fi(x, des=2):
    """Suomalainen desimaalipilkku."""
    return ("%.*f" % (des, x)).replace(".", ",")


def fi_etumerkki(x, des=2):
    return ("%+.*f" % (des, x)).replace(".", ",")


def _tila(sal, avain):
    r = sal.execute("SELECT arvo FROM tila WHERE avain=?", (avain,)).fetchone()
    return r[0] if r else None


def _ms(p):
    return int(datetime(p.year, p.month, p.day, tzinfo=timezone.utc).timestamp() * 1000)


def suurin_pudotus(arvot):
    """arvot: arvosarja (alkupaoma ensin). Suurin lasku edellisesta huipusta, osuutena 0..1."""
    huippu, dd = None, 0.0
    for v in arvot:
        huippu = v if huippu is None or v > huippu else huippu
        if huippu > 0:
            dd = max(dd, 1.0 - v / huippu)
    return dd


def kuukausiosto(markkina, alku, paiva, alkupaoma):
    """Passiivinen kuukausiosto (BTC) samalla alkupaomalla. Palauttaa (arvo, tuotto) tai None."""
    luku = {}
    for sarake in ("open", "close"):
        luku[sarake] = {datetime.fromtimestamp(ts / 1000, timezone.utc).date(): v for ts, v in markkina.execute(
            "SELECT ts, %s FROM hinnat WHERE symbol='BTCUSDT' AND ts>=? AND ts<=?" % sarake, (_ms(alku), _ms(paiva))).fetchall()}
    p = mittarit.passiiviset(luku["open"], luku["close"], alku, paiva, alkupaoma)
    return None if p is None else p["dca"]


def _arvot(sal, asti):
    return sal.execute("SELECT paiva, arvo FROM arvot WHERE paiva<=? ORDER BY paiva", (asti,)).fetchall()


def _paatos(sal, paiva):
    r = sal.execute("SELECT rajaukset, hylatty FROM paatokset WHERE paiva=?", (paiva,)).fetchone()
    if r is None:
        return [], None
    try:
        huom = json.loads(r[0]) if r[0] else []
    except ValueError:
        huom = []
    return (huom if isinstance(huom, list) else []), r[1]


def _kriitikko(sal, paiva):
    try:
        r = sal.execute("SELECT paatos FROM kriitikko_loki WHERE paiva=?", (paiva,)).fetchone()
    except sqlite3.Error:
        return None   # vanha kanta ilman taulua
    return r[0] if r else None


def lause(kaupat, huom, hylatty, kriitikko):
    """Yksi lause: mita agentti teki ja miksi (tapahtumat kannasta, ei tulkintaa)."""
    ostot = sorted({s.replace("USDT", "") for s, puoli in kaupat if puoli == "BUY"})
    myynnit = sorted({s.replace("USDT", "") for s, puoli in kaupat if puoli == "SELL"})
    if kaupat:
        osat = []
        if ostot:
            osat.append("osti " + ", ".join(ostot))
        if myynnit:
            osat.append("myi " + ", ".join(myynnit))
        teksti = "Agentti " + " ja ".join(osat)
        syy = "kriitikko: %s" % kriitikko if kriitikko else "ehdotus toteutettiin"
        if huom:
            syy += "; huom: %s" % huom[0]
    else:
        teksti = "Agentti ei tehnyt kauppoja"
        if hylatty and huom:
            syy = huom[0]
        elif hylatty:
            syy = "ehdotus hyl\u00e4ttiin (%s)" % hylatty
        elif huom:
            syy = huom[0]
        else:
            syy = "ehdotus ei muuttanut painoja yli kauppakynnyksen"
        if kriitikko:
            syy += "; kriitikko: %s" % kriitikko
    s = "%s (%s)." % (teksti, syy)
    return s if len(s) <= MAX_LAUSE else s[:MAX_LAUSE - 3] + "..."


def _eur_kurssit(eurkanta, a0, loppu):
    """EURUSDT {date: (open, close)}; kanta puuttuu tai taulua ei ole -> {} (raportti kertoo puutteen)."""
    if eurkanta is None:
        return {}
    try:
        return mittarit.eur_kurssit(eurkanta, a0, loppu)
    except sqlite3.Error:
        return {}


def _eur_arvo(kurssit, paiva, arvo, avaus=False):
    """(arvo euroina, kurssi) tai (None, None). avaus=True: paivan avauskurssi (alkupaoma), muuten sulkukurssi."""
    r = kurssit.get(date.fromisoformat(paiva))
    kurssi = None if r is None else r[0 if avaus else 1]
    e = mittarit.usdt_eur(arvo, kurssi)
    return (None, None) if e is None else (e, kurssi)


def eur_tuotto(kurssit, alku, loppu):
    """alku/loppu = (paiva_iso, usdt_arvo, avaus_bool). Palauttaa (tuotto, None) tai (None, puuttuvat paivat)."""
    a, ka = _eur_arvo(kurssit, alku[0], alku[1], alku[2])
    b, kb = _eur_arvo(kurssit, loppu[0], loppu[1], loppu[2])
    puuttuu = sorted({p for p, e in ((alku[0], a), (loppu[0], b)) if e is None})
    tuotto = None if puuttuu else mittarit.tuotto_eur(alku[1], ka, loppu[1], kb)
    return (None, puuttuu) if tuotto is None else (tuotto, None)


def _usdt_merkki(L):
    return "USDT" if L.get("eur") is not None else "\u20ac"


def luvut(sal, markkina, paiva=None, eurkanta=None, eur=None):
    """Raportin luvut paivalle paiva (ISO); oletus viimeisin ajettu paiva.
    eur=None -> mittarit.eur_paalla(). Pois: L["eur"] = None. Paalla: L["eur"] = EURUSDT-kurssit {date: (open, close)}."""
    alku = _tila(sal, "alkupaoma")
    aloitus = _tila(sal, "aloituspaiva")
    if alku is None:
        raise Raporttivirhe("salkussa ei ole alkupaomaa")
    alku = float(alku)
    paiva = paiva or _tila(sal, "viimeisin_paiva")
    rivit = _arvot(sal, paiva) if paiva else []
    if not rivit or rivit[-1][0] != paiva:
        raise Raporttivirhe("paivalle ei ole arvoa")
    sarja = [alku] + [float(v) for _, v in rivit]
    kaupat = sal.execute("SELECT symbol, puoli, kulu + slippage_kulu FROM kaupat WHERE paiva=?", (paiva,)).fetchall()
    kaikki = sal.execute("SELECT COUNT(*), COALESCE(SUM(kulu + slippage_kulu), 0) FROM kaupat WHERE paiva<=?", (paiva,)).fetchone()
    huom, hylatty = _paatos(sal, paiva)
    a0 = date.fromisoformat(aloitus or rivit[0][0])
    try:
        dca = kuukausiosto(markkina, a0, date.fromisoformat(paiva), alku)
    except (sqlite3.Error, ValueError, TypeError):
        dca = None
    if eur is None:
        eur = mittarit.eur_paalla()
    return {
        "paiva": paiva, "aloitus": a0.isoformat(), "paivia": len(rivit), "alku": alku,
        "arvo": sarja[-1], "edellinen": sarja[-2],
        "kauppoja": len(kaupat), "kulut": sum(k[2] for k in kaupat),
        "kauppoja_yht": kaikki[0], "kulut_yht": kaikki[1],
        "pudotus": suurin_pudotus(sarja), "dca": dca,
        "lause": lause([(k[0], k[1]) for k in kaupat], huom, hylatty, _kriitikko(sal, paiva)),
        "rajattu": any(RAJA_MERKKI in str(h) for h in huom),
        "eur": _eur_kurssit(eurkanta, a0, date.fromisoformat(paiva)) if eur else None,
    }


def eur_teksti(L):
    """Paivaraportin EUR-osa: arvo ja tuotto alusta euroina (rinnalla USDT) tai selva puutemerkinta."""
    k = L["eur"]
    arvo_eur, kurssi = _eur_arvo(k, L["paiva"], L["arvo"])
    tuotto, puuttuu = eur_tuotto(k, (L["aloitus"], L["alku"], True), (L["paiva"], L["arvo"], False))
    if tuotto is None:
        return "%s (%s)" % (EUR_PUUTTUU, ", ".join(puuttuu))
    return "euroina %s \u20ac, alusta EUR %s %% / USDT %s %% (EURUSDT %s)" % (
        fi(arvo_eur), fi_etumerkki(100 * tuotto), fi_etumerkki(100 * (L["arvo"] / L["alku"] - 1)), fi(kurssi, 4))


def paivaraportti(nimi, L, raja=None):
    """Enintaan 6 rivia. L = luvut(). EUR-mittari paalla: EUR-osa pudotusrivin peraan, USDT-luvut merkilla USDT."""
    raja = rajat.MAX_KAUPPOJA_PAIVA if raja is None else raja
    alku, arvo, ed = L["alku"], L["arvo"], L["edellinen"]
    v = _usdt_merkki(L)
    rivit = [
        "%s %s (paperi, p\u00e4iv\u00e4 %d, kauppam\u00e4\u00e4r\u00e4raja %d/pv)" % (nimi, L["paiva"], L["paivia"], raja),
        "Arvo %s %s | p\u00e4iv\u00e4 %s %s (%s %%) | alusta %s %s (%s %%)" % (
            fi(arvo), v, fi_etumerkki(arvo - ed), v, fi_etumerkki(100 * (arvo / ed - 1)),
            fi_etumerkki(arvo - alku), v, fi_etumerkki(100 * (arvo / alku - 1))),
        "Kauppoja %d (kulut %s %s)%s | alusta %d kpl, kulut %s %s" % (
            L["kauppoja"], fi(L["kulut"]), v, ", raja tuli vastaan" if L["rajattu"] else "", L["kauppoja_yht"],
            fi(L["kulut_yht"]), v),
        "Suurin pudotus huipusta t\u00e4h\u00e4n menness\u00e4: %s %%" % fi(100 * L["pudotus"]),
    ]
    if L.get("eur") is not None:
        rivit[-1] += " | " + eur_teksti(L)
    if L["dca"] is None:
        rivit.append("Vertailu, kuukausiosto %s %s: ei saatavilla" % (fi(alku, 0), v))
    else:
        d_arvo, d_tuotto = L["dca"]
        rivit.append("Vertailu, kuukausiosto %s %s samalta ajalta: %s %s (%s %%), ero %s %%-yks." % (
            fi(alku, 0), v, fi(d_arvo), v, fi_etumerkki(100 * d_tuotto), fi_etumerkki(100 * (arvo / alku - 1 - d_tuotto))))
    rivit.append(L["lause"])
    return "\n".join(rivit)


def tuottorivi(L, sarja, alku_vk):
    """Viikko- ja kumulatiivinen tuotto seka USDT:na etta EUR:na. sarja = [(paiva tai None, arvo)], alkupaoma ensin.
    Viikon lahtoarvo = viikkoa edeltavan paivan paatosarvo (sulkukurssi) tai alkupaoma (aloituspaivan avauskurssi)."""
    ennen = [(p, v) for p, v in sarja[1:] if p < alku_vk]
    lahto = (ennen[-1][0], ennen[-1][1], False) if ennen else (L["aloitus"], L["alku"], True)
    loppu = (L["paiva"], L["arvo"], False)
    usdt_vk, usdt_alusta = L["arvo"] / lahto[1] - 1, L["arvo"] / L["alku"] - 1
    e_vk, p1 = eur_tuotto(L["eur"], lahto, loppu)
    e_alusta, p2 = eur_tuotto(L["eur"], (L["aloitus"], L["alku"], True), loppu)
    if e_vk is None or e_alusta is None:
        puuttuu = sorted(set((p1 or []) + (p2 or [])))
        return "Tuotto viikko: USDT %s %% | alusta: USDT %s %% | %s (%s)" % (
            fi_etumerkki(100 * usdt_vk), fi_etumerkki(100 * usdt_alusta), EUR_PUUTTUU, ", ".join(puuttuu))
    return "Tuotto viikko: USDT %s %%, EUR %s %% | alusta: USDT %s %%, EUR %s %%" % (
        fi_etumerkki(100 * usdt_vk), fi_etumerkki(100 * e_vk), fi_etumerkki(100 * usdt_alusta), fi_etumerkki(100 * e_alusta))


def viikkoyhteenveto(sal, markkina, nimi, loppu=None, paivia=7, eurkanta=None, eur=None):
    """Viikon yhteenveto: kumpi voittaa (alusta), pahin paiva viikolla, kauppamaararajan osumat. Enintaan 4 rivia;
    EUR-mittari paalla: viides rivi, jossa viikko- ja kumulatiivinen tuotto USDT:na ja EUR:na."""
    loppu = loppu or _tila(sal, "viimeisin_paiva")
    L = luvut(sal, markkina, loppu, eurkanta, eur)
    v = _usdt_merkki(L)
    alku_vk = (date.fromisoformat(loppu) - timedelta(days=paivia - 1)).isoformat()
    sarja = [(None, L["alku"])] + [(p, float(v)) for p, v in _arvot(sal, loppu)]
    pahin = None
    for (_, v0), (p, v1) in zip(sarja, sarja[1:]):
        if p >= alku_vk and (pahin is None or v1 / v0 - 1 < pahin[1]):
            pahin = (p, v1 / v0 - 1, v1 - v0)
    osumat_vk = osumat = 0
    for p, r in sal.execute("SELECT paiva, rajaukset FROM paatokset WHERE paiva<=?", (loppu,)):
        if r and RAJA_MERKKI in r:
            osumat += 1
            osumat_vk += p >= alku_vk
    tuotto = L["arvo"] / L["alku"] - 1
    rivit = ["%s viikko %s..%s" % (nimi, max(alku_vk, L["aloitus"]), loppu)]
    if L["dca"] is None:
        rivit.append("Alusta: salkku %s %%, kuukausiosto ei saatavilla" % fi_etumerkki(100 * tuotto))
    else:
        d = L["dca"][1]
        voittaja = "salkku" if tuotto > d else ("kuukausiosto" if d > tuotto else "tasan")
        rivit.append("Alusta: salkku %s %%, kuukausiosto %s %% -> edell\u00e4: %s" % (
            fi_etumerkki(100 * tuotto), fi_etumerkki(100 * d), voittaja))
    if pahin is None:
        rivit.append("Pahin p\u00e4iv\u00e4: ei p\u00e4ivi\u00e4 viikolla")
    else:
        rivit.append("Pahin p\u00e4iv\u00e4: %s %s %% (%s %s)" % (pahin[0], fi_etumerkki(100 * pahin[1]), fi_etumerkki(pahin[2]), v))
    rivit.append("Kauppam\u00e4\u00e4r\u00e4raja (%d/pv) tuli vastaan: %d kertaa viikolla, %d alusta" % (
        rajat.MAX_KAUPPOJA_PAIVA, osumat_vk, osumat))
    if L["eur"] is not None:
        rivit.append(tuottorivi(L, sarja, alku_vk))
    return "\n".join(rivit)


def main(argv=None, laheta=None):
    ap = argparse.ArgumentParser(description="Salkun paivaraportti (vain luku)")
    ap.add_argument("--salkku-db", required=True)
    ap.add_argument("--nimi", default=None, help="oletus: kannan nimi ilman salkku_-etuliitetta")
    ap.add_argument("--markkina", default=None, help="oletus config.DB_POLKU")
    ap.add_argument("--paiva", default=None, help="YYYY-MM-DD, oletus viimeisin ajettu paiva")
    ap.add_argument("--viikko", action="store_true", help="lisaa viikkoyhteenveto")
    ap.add_argument("--immutable", action="store_true", help="vain luku -kopio (esim. /var/lib/claude-jono/kauppa)")
    ap.add_argument("--poikkeamat", action="store_true", help="lisaa saantopohjan poikkeamien 3 pv tulos (saantopohja.py)")
    ap.add_argument("--eur-db", default=None, help="EURUSDT-kurssikanta (oletus historia_lataus.EUR_DB); vain kun %s=1"
                    % mittarit.EUR_YMPARISTO)
    ap.add_argument("--tg-env", default="/srv/kauppa/.env")
    ap.add_argument("--ei-tg", action="store_true")
    a = ap.parse_args(argv)
    nimi = a.nimi or os.path.splitext(os.path.basename(a.salkku_db))[0].replace("salkku_", "")
    if a.markkina is None:
        import config
        a.markkina = config.DB_POLKU
    try:
        sal = avaa_ro(a.salkku_db, a.immutable)
        markkina = avaa_ro(a.markkina, a.immutable)
        eur = mittarit.eur_paalla()
        eurkanta = None
        if eur:
            if a.eur_db is None:
                import historia_lataus
                a.eur_db = historia_lataus.EUR_DB
            try:
                eurkanta = avaa_ro(a.eur_db, a.immutable)
            except (Raporttivirhe, sqlite3.Error):
                eurkanta = None    # raportti kertoo: EUR-kurssi puuttuu
        teksti = paivaraportti(nimi, luvut(sal, markkina, a.paiva, eurkanta, eur))
        if a.viikko:
            teksti += "\n\n" + viikkoyhteenveto(sal, markkina, nimi, a.paiva, eurkanta=eurkanta, eur=eur)
        if a.poikkeamat:
            import saantopohja
            teksti += "\n\n" + saantopohja.raportti(sal, markkina)
    except (Raporttivirhe, sqlite3.Error, ValueError) as e:
        print("Salkkuraportti (%s): VIRHE %s" % (nimi, type(e).__name__))
        return 2
    print(teksti)
    if not a.ei_tg:
        if laheta is None:
            import llm
            import notify
            try:
                env = llm.lue_env(a.tg_env)
            except llm.LLMVirhe as e:
                print("Telegram: ei lahetetty (%s)" % type(e).__name__)
                return 1
            laheta = lambda t: notify.laheta(t, env)
        if not laheta(teksti):
            print("Telegram: lahetys epaonnistui")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
