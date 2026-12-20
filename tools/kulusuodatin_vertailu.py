"""Kulusuodattimen (kynnys.kulusuodata) backtest-vertailu: sama historia, sama strategia, suodatin pois / paalla.
Ajaa backtest.aja():n (sama simulaattori kuin paperikaupassa, kulut ja slippage mukana). Ei kirjoita kokeilurekisteriin
(rek=None): tama on suodattimen mittaus, ei strategiahaku. Holdout-jaksoon ei kosketa (backtest.aja kieltaytyy).
Jakso ajetaan perakkaisina 90 paivan ikkunoina (tuore salkku joka ikkunassa, tuotot ketjutetaan kuten walk-forwardin
testijaksot): yhtajaksoisessa ajossa hatajarru lukitsee salkun kateiseksi ensimmaisen ison laskun jalkeen, jolloin
suodattimella ei ole enaa kauppoja suodatettavana.

Kaytto: python3 tools/kulusuodatin_vertailu.py [--historia POLKU] [--alku 2022-02-01] [--loppu 2026-04-14]
Tulostaa Markdown-taulukon."""
import argparse
import os
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backtest as bt   # noqa: E402
import kynnys           # noqa: E402
import laaja            # noqa: E402
import mittarit as mit  # noqa: E402

STRATEGIAT = (
    ("momentum k5 reb7", lambda: bt.momentum(ikkuna=90, k=5, osuus=0.8, reb=7)),
    ("momentum k5 reb1", lambda: bt.momentum(ikkuna=30, k=5, osuus=0.8, reb=1)),
    ("tasapaino 20", lambda: bt.tasapaino(osuus=0.8)),
)
ASETUKSET = (
    ("pois", 0.0, 0),
    ("kerroin 2", 2.0, 0),
    ("kerroin 5", 5.0, 0),
    ("katto 5/vko", 0.0, 5),
    ("kerroin 2 + katto 5/vko", 2.0, 5),
)


def _pct(x):
    return "n/a" if x is None else "%+.1f %%" % (100 * x)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--historia", default=laaja.HISTORIA_DB)
    ap.add_argument("--alku", default="2022-02-01")
    ap.add_argument("--loppu", default=(bt.holdout_alku() - timedelta(days=1)).isoformat())
    ap.add_argument("--ikkuna", type=int, default=90)
    a = ap.parse_args(argv)
    data = laaja.rehellinen_data(a.historia)
    alku, loppu = date.fromisoformat(a.alku), date.fromisoformat(a.loppu)
    ikkunat = []
    a0 = alku
    while a0 + timedelta(days=a.ikkuna - 1) <= loppu:
        ikkunat.append((a0, a0 + timedelta(days=a.ikkuna - 1)))
        a0 += timedelta(days=a.ikkuna)
    if not ikkunat:
        print("Jakso on lyhyempi kuin yksi ikkuna (%d pv)" % a.ikkuna, file=sys.stderr)
        return 2
    print("Jakso %s .. %s (%d ikkunaa a %d pv, tuore salkku joka ikkunassa), historia point-in-time top 20 (laaja.rehellinen_data), kulu+slippage %.1f %% edestakaisin, L = %d pv"
          % (alku, ikkunat[-1][1], len(ikkunat), a.ikkuna, 100 * kynnys.KULU_EDESTAKAINEN, kynnys.LIIKE_PV))
    print()
    print("| Strategia | Suodatin | Kauppoja | Tuotto kulujen jälkeen | Sharpe | Max DD | Hylätyt |")
    print("|---|---|---:|---:|---:|---:|---|")
    for nimi, tehdas in STRATEGIAT:
        for an, k, katto in ASETUKSET:
            t0 = time.monotonic()
            syyt, osat, kauppoja = [], [], 0
            for ia, il in ikkunat:
                r = bt.aja(tehdas(), data, ia, il, rek=None, kynnys_pp=0.0, hyoty_kerroin=k, viikkokatto=katto, syyt_ulos=syyt)
                osat.append(r["arvot"])
                kauppoja += r["kauppoja"]
            m = mit.mittarit(bt._ketju(osat)) or {}
            print("| %s | %s | %d | %s | %s | %s | %s |" % (
                nimi, an, kauppoja, _pct(m.get("tuotto")),
                "n/a" if m.get("sharpe_pa") is None else "%.2f" % m["sharpe_pa"], _pct(m.get("max_dd")),
                kynnys.syykoodit(syyt) or "-"), flush=True)
            print("ajo %.0f s" % (time.monotonic() - t0), file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
