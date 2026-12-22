# Claude-salkun tavoitejakauma (A1387)

Pilvi-Claude päättää paperisalkun `claude` tavoitejakauman kerran viikossa. Päiväajo (`claude_salkku.py`, CT119)
ei kutsu mitään mallia: se vain lukee tämän hakemiston tiedoston `claude.json` ja tasapainottaa salkun.

## Tiedosto ja muoto

Polku repossa: `jakauma/claude.json` (main-haara). Muoto (UTF-8 JSON, enintään 20 000 tavua):

```json
{
  "versio": 1,
  "salkku": "claude",
  "paatetty": "2026-12-21",
  "paattaja": "pilvi-Claude",
  "painot": {"BTCUSDT": 0.15, "ETHUSDT": 0.10, "SOLUSDT": 0.05},
  "perustelu": "Lyhyt perustelu, enintään 2000 merkkiä. Ei vaikuta kauppoihin."
}
```

- `versio` = 1, `salkku` = "claude", `paatetty` = päätöspäivä muodossa YYYY-MM-DD (UTC). Pakollisia.
- `painot`: kolikko -> osuus salkun arvosta, 0–1. Summa enintään 1; loput on käteistä. Tyhjä `{}` = kaikki käteiseksi.
- Kolikon pitää olla `config.SYMBOLIT`-listassa (esim. BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT …).
- Muita kenttiä ei sallita. NaN, Infinity ja toistuvat avaimet hylätään.
- Tarkista ennen PR:ää: `python3 claude_salkku.py --tarkista jakauma/claude.json`.
  Malli tiedostosta on `jakauma/esimerkki.json`; päiväajo ei lue sitä.

## Mitä päiväajo tekee

Toteutus kulkee saman simulaattorin läpi kuin flash- ja pro-salkuilla (`salkku.suorita_paiva`). Siksi samat
riskirajat pätevät, vaikka jakauma pyytäisi muuta:

- enintään 15 % salkusta yhteen kolikkoon (`rajat.MAX_POSITIO`); isompi paino rajataan
- käteistä vähintään 10 % (`rajat.KATEISPUSKURI_MIN`); kolikoiden yhteispaino skaalataan enintään 0,90:een
- hätäjarru 25 %:n pudotuksessa, kauppamääräraja, kulut 0,1 % ja slippage 0,1 % per kauppa
- vain päivän universumin kolikot (sama 20 kolikon volyymiuniversumi kuin flash- ja pro-salkuilla). Muut jätetään
  pois tavoitteesta, ja niistä tulee huomautus raporttiin. Universumista pudonnut omistus myydään kynnyksestä
  riippumatta, kuten flash- ja pro-salkuissa.

Säännöt:

1. Jakauma on voimassa **päätöspäivää seuraavasta päivästä** alkaen (ei tietoa tulevasta).
2. **Kulusuodatin:** kauppa tehdään vain, jos jonkin kolikon tai käteisen osuus poikkeaa rajatusta tavoitteesta
   yli 5 prosenttiyksikköä. Muuten nykyiset painot pidetään.
3. **Vanhentunut jakauma** (päivä − `paatetty` > 9 pv): nykyiset positiot pidetään, uusia ostoja ei tehdä,
   ja Telegramiin lähtee hälytys (enintään kerran vuorokaudessa).
4. **Virheellinen tai puuttuva tiedosto** (fail closed): ei kauppoja, positiot pidetään, hälytys.

## Miten jakauma päätyy CT119:n päiväajoon

Päiväajo lukee jakauman kahdesta lähteestä:

- `--hae-main`: julkisen repon main-haara osoitteesta
  `https://raw.githubusercontent.com/tonyweckstrom1987/kauppatiimi/main/jakauma/claude.json`
  (ei tunnusta). Onnistunut haku on määräävä, ja kelvollinen kopio tallennetaan välimuistiin
  `/srv/kauppa/data/claude_jakauma.json`. Jos haettu tiedosto on virheellinen, kauppoja ei tehdä.
- Jos haku epäonnistuu (esim. verkko), käytetään välimuistin ja koodihakemiston
  (`/srv/kauppa/k1/jakauma/claude.json`) tiedostoista sitä, jonka `paatetty` on uudempi (tasapelissä
  koodihakemiston tiedostoa). Jos kumpi tahansa olemassa olevista on virheellinen, kauppoja ei tehdä.

Edellytys: Tony on lisännyt `kauppa-ajo.service`-yksikköön rivin, joka ajaa `claude_salkku.py --hae-main`
(lukittu tiedosto, patch erikseen). Ennen sitä salkkua ei ajeta lainkaan.

Viikkokierto: pilvi-Claude avaa PR:n, joka muuttaa vain tiedostoa `jakauma/claude.json`. Kun PR on yhdistetty
mainiin, seuraava päiväajo (kauppa-ajo.timer klo 9.10 Suomen aikaa; talvella 7.10 UTC, kesällä 6.10 UTC) hakee sen. Jakauma tulee voimaan päätöspäivää
seuraavana päivänä. Kun PR yhdistetään yli 9 päivän välein, salkku jäätyy ja Telegramiin tulee hälytys.

## Raportit

- Päiväraportti (Telegram/loki): `claude_salkku.py` tulostaa saman raportin kuin flash ja pro sekä jakaumarivin.
- `python3 salkkuraportti.py --salkku-db /srv/kauppa/data/salkku_claude.db [--viikko]`: arvo, kulut,
  suurin pudotus, EUR-mittari (kun `KAUPPA_EUR_MITTARI=1`).
- Viikkoseuranta `python3 -m analyysi.seuranta.seuranta`: osio "Claude-salkku", jossa ovat claude, flash, pro ja
  BTC samalta jaksolta (USDT, EUR, viikko, suurin pudotus). Vaatii, että `salkku_claude.db` on viety
  vientihakemistoon.
- Viikkoretro (`retro.py`): claude-rivi näytetään, mutta sitä ei käytetä flash/pro-vertailuun eikä havaintoihin.
