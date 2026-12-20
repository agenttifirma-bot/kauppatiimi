"""No-trade band: kauppaa ei tehda, jos tavoitepainon muutos on alle kynnyksen (kulujen saasto).
Kulusuodatin (A1369 kohta 3): kauppa vain, jos odotettu hyoty ylittaa kerroin x edestakaiset kulut, ja enintaan
viikkokaton verran kauppoja / salkku / ISO-viikko. Molemmat oletuksena pois (ymparistomuuttujat, vain Tony asettaa).
Suodatus tehdaan ENNEN salkkua: salkku.py, riskivahti.py ja rajat.py ovat koskemattomia. Salkku siivoaa tuloksen silti omilla rajoillaan.
Vain lukeminen: salkkuun ei kirjoiteta. Jos suodatus ei onnistu, ehdotus palautetaan sellaisenaan."""
import math
import os
from datetime import datetime, timedelta, timezone

import rajat
import riskivahti
import salkku

# Kovakoodattu oletus. 0.0 = pois paalta (kayttaytyminen ennallaan). Kayttoonoton paattaa Tony.
KYNNYS_PP = 0.0
KYNNYS_MAX_PP = 5.0   # ylaraja: isompi arvo tulkitaan virheeksi (kauppa ei saa kuolla kynnykseen)

# Kulusuodatin. 0 = pois. Ylarajat: isompi arvo tulkitaan virheeksi (= pois), ettei kaupankaynti kuole asetukseen.
HYOTY_KERROIN_MAX = 20.0
VIIKKOKATTO_MAX = 100
LIIKE_PV = 30                                            # tyypillinen liike: 30 paivan keskimaarainen |paivatuotto|
KULU_EDESTAKAINEN = 2 * (rajat.KULU + rajat.SLIPPAGE)    # osto + myynti, osuutena kaupan arvosta (0,4 %)
PV = 86400000


def lue_ymparisto(env=None):
    """Kynnys ymparistomuuttujasta KAUPPA_KYNNYS_PP (pp). Puuttuva, virheellinen, negatiivinen tai yli ylarajan -> 0.0 (pois).
    Vain Tony asettaa muuttujan (systemd-ymparisto); koodi ei muuta rajoja."""
    env = os.environ if env is None else env
    try:
        v = float(env.get("KAUPPA_KYNNYS_PP", "0"))
    except (TypeError, ValueError):
        return 0.0
    return v if 0.0 < v <= KYNNYS_MAX_PP else 0.0


def lue_kerroin(env=None):
    """KAUPPA_HYOTY_KERROIN (esim. 2 = hyodyn pitaa olla yli 2 x edestakaiset kulut). Puuttuva/virheellinen/<=0/yli ylarajan -> 0.0 (pois)."""
    env = os.environ if env is None else env
    try:
        v = float(env.get("KAUPPA_HYOTY_KERROIN", "0"))
    except (TypeError, ValueError):
        return 0.0
    return v if 0.0 < v <= HYOTY_KERROIN_MAX else 0.0


def lue_viikkokatto(env=None):
    """KAUPPA_VIIKKOKATTO (kauppoja / salkku / ISO-viikko, 1..100). Puuttuva/virheellinen -> 0 (pois)."""
    env = os.environ if env is None else env
    try:
        n = int(str(env.get("KAUPPA_VIIKKOKATTO", "")).strip())
    except (TypeError, ValueError):
        return 0
    return n if 1 <= n <= VIIKKOKATTO_MAX else 0


def syykoodit(syyt):
    """Hylkaykset muodossa 'koodi:lkm,koodi:lkm' (suurin ensin), sama muoto kuin k7.hylkaykset_koodeina."""
    lask = {}
    for k in syyt or ():
        lask[k] = lask.get(k, 0) + 1
    return ",".join("%s:%d" % kv for kv in sorted(lask.items(), key=lambda kv: (-kv[1], kv[0])))


def tyypillinen_liike(markkina, symbol, d_ms, n=LIIKE_PV):
    """Keskimaarainen |paivatuotto| n paivalta ENNEN paivaa d (sulut ts < d_ms). Aukko tai puuttuva historia -> None."""
    rivit = markkina.execute("SELECT ts, close FROM hinnat WHERE symbol=? AND ts>=? AND ts<? ORDER BY ts",
                             (symbol, d_ms - (n + 1) * PV, d_ms)).fetchall()
    if len(rivit) != n + 1 or any(c is None or c <= 0 for _, c in rivit):
        return None
    m = sum(abs(rivit[i][1] / rivit[i - 1][1] - 1) for i in range(1, n + 1)) / n
    return m if math.isfinite(m) else None


def kauppoja_viikolla(con, paiva):
    """Salkun kaupat taman ISO-viikon aiemmilta paivilta (maanantaista paivaa D edeltavaan paivaan)."""
    ma = paiva - timedelta(days=paiva.weekday())
    return con.execute("SELECT COUNT(*) FROM kaupat WHERE paiva>=? AND paiva<?", (ma.isoformat(), paiva.isoformat())).fetchone()[0]


def _arvioidut_kaupat(nyky, painot, ostot=True):
    """Kaupat, jotka salkku.suorita_paiva tekisi siistityille painoille (sama MIN_KAUPPA_OSUUS-saanto ja sama jarjestys:
    myynnit ensin, sitten suurin painomuutos, sitten symboli). ostot=False: paivatappioraja estaa ostot, joten niita ei lasketa."""
    ulos = []
    for s in set(nyky) | set(painot):
        n, t = nyky.get(s, 0.0), painot.get(s, 0.0)
        d = t - n
        if (t == 0.0 and n > 0) or d <= -rajat.MIN_KAUPPA_OSUUS:
            ulos.append((0, -abs(d), s))
        elif d >= rajat.MIN_KAUPPA_OSUUS and ostot:
            ulos.append((1, -abs(d), s))
    return [s for _, _, s in sorted(ulos)][:rajat.MAX_KAUPPOJA_PAIVA]


def _palauta(uusi, nyky, s):
    """Ei kauppaa kolikolle s: pidetaan nykypaino (tai ei avata uutta positiota)."""
    if nyky.get(s, 0.0) > 0:
        uusi[s] = nyky[s]
    else:
        uusi.pop(s, None)


def _mahtuu(painot):
    return sum(painot.values()) <= 1.0 - rajat.KATEISPUSKURI_MIN + 1e-12


def _nykypainot(con, markkina, paiva, painot):
    omat = salkku.positiot(con)
    hinnat = _avaushinnat(markkina, paiva, set(omat) | set(painot))
    if hinnat is None:
        return None
    v = salkku.kateinen(con) + sum(omat[s] * hinnat[s] for s in omat)
    if v <= 0:
        return None
    return {s: omat.get(s, 0.0) * hinnat[s] / v for s in set(omat) | set(painot)}


def kulusuodata(con, markkina, paiva, ehdotus, sallitut, kerroin=None, viikkokatto=None, syyt=None):
    """(1) Hyotyehto: painomuutos tehdaan vain, jos kolikon tyypillinen paivaliike > kerroin x edestakaiset kulut.
    Kaava: hyoty = |dw| x V x L, kulut = |dw| x V x KULU_EDESTAKAINEN -> ehto L > kerroin x KULU_EDESTAKAINEN
    (L = 30 pv keskimaarainen |paivatuotto| ennen paivaa D; yhden paivan horisontti, koska paatos tehdaan uudelleen joka paiva).
    Taysi poistuminen (tavoite 0 tai puuttuu ehdotuksesta) ja MAX_POSITIO-ylitys eivat jaa hyotyehtoon; osittainen
    vahennys kylla (sama kaava). Ei historiaa (aukko tai alle 31 sulkua) -> ennallaan.
    (2) Viikkokatto: jos arvioituja kauppoja on enemman kuin viikolla jaljella, tehdaan salkun jarjestyksessa ensimmaiset
    (myynnit ensin, sitten suurin muutos) ja loput pidetaan ennallaan. Myos myynnit kuuluvat kattoon, paitsi universumista
    pudonneet. Salkun omat pakkokaupat (riskirajat, hatajarru) tehdaan aina; ne kuluttavat silti viikon kiintiota.
    Hatajarru paalla -> ehdotus sellaisenaan (salkku ohittaa sen).
    syyt (lista): hylatyt kaupat syykoodeina (hyoty_alle_kulujen, viikkokatto). Molemmat pois -> ehdotus sellaisenaan."""
    k = lue_kerroin() if kerroin is None else kerroin
    katto = lue_viikkokatto() if viikkokatto is None else viikkokatto
    if (k <= 0 and katto <= 0) or not isinstance(ehdotus, dict):
        return ehdotus
    try:
        painot, _ = riskivahti.siisti_ehdotus(ehdotus, sallitut)
    except riskivahti.Ehdotusvirhe:
        return ehdotus
    nyky = _nykypainot(con, markkina, paiva, painot)
    if nyky is None:
        return ehdotus
    jarru, ostot_estetty, _ = riskivahti.tila(salkku._arvohistoria(con), salkku._hae(con, "jarru") == "1")
    if jarru:   # hatajarru: salkku ohittaa ehdotuksen kokonaan, ei suodatettavaa
        return ehdotus
    uusi, hylatyt, muutettu = dict(painot), [], False
    if k > 0:
        d_ms = int(datetime(paiva.year, paiva.month, paiva.day, tzinfo=timezone.utc).timestamp() * 1000)
        for s in sorted(painot):
            w, n = painot[s], nyky.get(s, 0.0)
            if w <= 0 or abs(w - n) < rajat.MIN_KAUPPA_OSUUS or n > rajat.MAX_POSITIO:
                continue
            liike = tyypillinen_liike(markkina, s, d_ms)
            if liike is not None and liike <= k * KULU_EDESTAKAINEN:
                _palauta(uusi, nyky, s)
                hylatyt.append("hyoty_alle_kulujen")
        if not _mahtuu(uusi):   # nykypainot eivat mahdu kateispuskuriin: hyotyehto ei muuta mitaan
            uusi, hylatyt = dict(painot), []
    if katto > 0:
        jaljella = max(0, katto - kauppoja_viikolla(con, paiva))
        ennen = _arvioidut_kaupat(nyky, uusi, not ostot_estetty)
        # Universumista pudonnutta kolikkoa ei voi pitaa (salkku hylkaisi koko ehdotuksen): sen myynti tehdaan aina.
        pakko = [s for s in ennen if s not in sallitut]
        vapaa = [s for s in ennen if s in sallitut]
        jaljella = max(0, jaljella - len(pakko))
        if len(vapaa) > jaljella:
            muutettu = True
            for s in vapaa[jaljella:]:
                _palauta(uusi, nyky, s)
            if not _mahtuu(uusi):   # osittainen jaadytys ei mahdu: ei harkinnanvaraisia kauppoja lainkaan
                uusi = {s: w for s, w in nyky.items() if w > 0 and s in sallitut}
            # Hylatyiksi lasketaan vain kaupat, jotka oikeasti jaavat pois. Salkun pakkokaupat (MAX_POSITIO-leikkaus,
            # kateispuskuri) tapahtuvat silti eivatka ole katon piirissa.
            jalkeen = _arvioidut_kaupat(nyky, riskivahti.siisti_ehdotus(uusi, sallitut)[0], not ostot_estetty)
            hylatyt += ["viikkokatto"] * max(0, len(ennen) - len(jalkeen))
    if syyt is not None:
        syyt.extend(hylatyt)
    return uusi if (hylatyt or muutettu) else ehdotus


def _avaushinnat(markkina, paiva, symbolit):
    d_ms = int(datetime(paiva.year, paiva.month, paiva.day, tzinfo=timezone.utc).timestamp() * 1000)
    ulos = {}
    for s in symbolit:
        h = salkku._hinnat(markkina, s, d_ms)
        if h is None:
            return None
        ulos[s] = h[0]
    return ulos


def suodata(con, markkina, paiva, ehdotus, sallitut, kynnys_pp=None, kerroin=None, viikkokatto=None, syyt=None):
    """No-trade band ja sen jalkeen kulusuodatin (kulusuodata). Kaikki oletuksena pois -> ehdotus sellaisenaan.
    kerroin/viikkokatto None -> ymparistomuuttujat. syyt: lista, johon kulusuodattimen hylkaykset lisataan."""
    e = _kaista(con, markkina, paiva, ehdotus, sallitut, kynnys_pp)
    return kulusuodata(con, markkina, paiva, e, sallitut, kerroin, viikkokatto, syyt)


def _kaista(con, markkina, paiva, ehdotus, sallitut, kynnys_pp=None):
    """Palauttaa ehdotuksen, jossa pienet painomuutokset on korvattu nykypainolla (ei kauppaa).
    Tavoite 0 (poistuminen) ja ehdotuksesta puuttuva kolikko (= myy pois) eivat jaa kynnyksen taakse."""
    kp = (KYNNYS_PP or lue_ymparisto()) if kynnys_pp is None else kynnys_pp
    if kp <= 0 or not isinstance(ehdotus, dict):
        return ehdotus
    try:
        painot, _ = riskivahti.siisti_ehdotus(ehdotus, sallitut)
    except riskivahti.Ehdotusvirhe:
        return ehdotus
    omat = salkku.positiot(con)
    hinnat = _avaushinnat(markkina, paiva, set(omat) | set(painot))
    if hinnat is None:
        return ehdotus
    v = salkku.kateinen(con) + sum(omat[s] * hinnat[s] for s in omat)
    if v <= 0:
        return ehdotus
    nyky = {s: omat.get(s, 0.0) * hinnat[s] / v for s in set(omat) | set(painot)}
    uusi = dict(painot)
    for s, w in painot.items():
        if w > 0 and abs(w - nyky[s]) * 100.0 < kp and nyky[s] <= rajat.MAX_POSITIO:
            if nyky[s] > 0:
                uusi[s] = nyky[s]
            else:
                del uusi[s]   # pienta uutta positiota ei avata
    if sum(uusi.values()) > 1.0 - rajat.KATEISPUSKURI_MIN:
        return ehdotus   # nykypainot eivat mahdu kateispuskuriin: ala muuta mitaan
    return uusi
