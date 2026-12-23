# Esirekisteröinti: sääntösalkkukoe 2027 (paperirahaa)

Kirjattu 23.12.2026 ennen yhtään laskentaa. Tämä ei ole sijoitusneuvo eikä tuottolupaus. Kaikki on paperirahaa.
Tavoite on salkku, joka hoitaa itsensä säännöillä, pitää riskin rajoissa ja tuottaa suunnilleen markkinan verran.
Markkinan voittamista ei tavoitella.

**Hyväksyntä:** omistaja vastaa yhdellä sanalla "kyllä" tähän sivuun ja kohdan 7 paikanpitäjiin. Ennen sitä ajoa ei käynnistetä.

## 1. Säännöt (parametrit kiinteät, ei hakua)
Kaikki säännöt: päätös edellisen päivän päätöshinnalla, kauppa päivän avaushintaan, kulut `rajat.KULU` + `rajat.SLIPPAGE`
(0,1 % + 0,1 %), riskivahdin rajat ja hätäjarru kuten muissa paperisalkuissa (`salkku.suorita_paiva`). Ei kielimallia.

- **(a) Trendi:** BTC kun edellisen päivän päätöshinta on yli 200 päivän keskiarvon, muuten käteinen.
- **(b) Kiinteät painot:** tavoitepainot (paikanpitäjä, kohta 7). Tarkistus kerran kuussa (kuun ensimmäinen ajettu päivä).
  Kauppa vain, jos jokin osuus poikkeaa tavoitteesta yli 5 prosenttiyksikköä.
- **(c) b + riskiraja:** kuten b, mutta kolikon tavoite on 0, kun sen päätöshinta on 200 päivän keskiarvossa tai alle.
  Signaali tarkistetaan päivittäin; muu tasapainotus kuten b.

Yhteiset kiinteät arvot: keskiarvo 200 päivää, vähintään 190 havaintoa ikkunassa, kynnys 5 %-yks.
Sääntö myy aina kolikon, jonka tavoite on 0. Uusi positio avataan heti, kun signaali sen sallii.
Signaalin muuttuessa vain muuttunutta kolikkoa kaupataan; muut pysyvät nykyisessä osuudessaan, paitsi jos sama päivä
on kuun tarkistuspäivä ja poikkeama ylittää kynnyksen.
Säännössä c yhden kolikon puuttuva data (signaali tai avaushinta) ei estä toisen kolikon signaalia: kolikko, jonka data
on kunnossa, myydään tai ostetaan signaalinsa mukaan, puuttuva kolikko pidetään ennallaan ja kuukausitarkistus siirtyy
ensimmäiseen päivään, jona kaikkien kolikoiden data on saatavilla. Kun sääntö ei ole voinut toimia kolmeen peräkkäiseen
päivään, raportti alkaa hälytyksellä.

## 2. Valintaperuste (kirjattu etukäteen; EI suurin takautuva tuotto)
1. Hylkäysrajat (yksikin riittää): signaalin vaatima kauppa myöhästyy yli yhden päivän useammin kuin kerran;
   toteutuneet kulut ovat yli kaksinkertaiset laskettuun nähden; ajo tekee kaupan puuttuvalla hinnalla tai kaksoisajolla.
2. Läpäisseistä valitaan pienin suurin pudotus. Alle 5 %-yksikön ero lasketaan tasapeliksi.
3. Tasapelissä: vähemmän kauppoja ja kuluja, sitten yksinkertaisempi sääntö (a, b, c), sitten parempi toipuminen puuttuvasta päivästä.

## 3. Vertailut (sama alkupäivä ja alkupääoma)
BTC osta ja pidä (koko pääoma), kuukausiosto (12 erää) ja pelkkä käteinen. Mittarit: tehtiinkö kaupat ajallaan,
kulut, suurin pudotus ja ero vertailuun. Ero vertailuun raportoidaan, mutta sillä ei valita sääntöä.

## 4. Jakso ja lukittu loppujakso
Eteenpäin ajettava paperikoe, alku kohdan 7 mukaan, loppu 31.12.2027. BTC- ja ETH-sääntöjen osalta lukittu
loppujakso (15.4.2026 alkaen) on jo käytetty aiemmassa vertailussa. Siksi koe ei nojaa takautuvaan laskentaan.
Koe voi todistaa, että sääntö toimii automaattisesti ja kulut vastaavat laskettua. Se ei voi todistaa, että
sääntö tuottaa enemmän kuin osta ja pidä: yksi vuosi on liian lyhyt.

## 5. Hätäjarru ja paluu
Jarru (`rajat.MAX_DRAWDOWN`, 25 % huipusta) myy kaiken seuraavan päivän avauksessa ja lukitsee salkun käteiseen.
Lukko pysyy kuukausia, koska käteisen arvo ei nouse: pudotus huipusta pysyy yli rajan, ja pelkkä nollaus
(`salkku.nollaa_jarru`) lukitsee salkun uudelleen jo seuraavana päivänä. Ehdotettu paluusääntö (vaatii omistajan
päätöksen ja muutoksen lukittuun koodiin): paluu aikaisintaan 30 päivän kuluttua, vain kirjallisella hyväksynnällä
ja kun säännön oma signaali on päällä; huippu lasketaan uudelleen paluupäivästä.

## 6. Kehitysrytmi
- Päivittäin: säännön ajo ja valvonta (puuttuva päivä, kaksoisajo, hälytykset).
- Kuukausittain: lyhyt raportti (kaupat, kulut, pudotus, ero vertailuihin, viivästyneet kaupat).
- Kaksi kertaa vuodessa: arvio, ansaitseeko uusi sääntöversio paikkansa. Uusi versio pyörii ensin paperilla vanhan
  rinnalla ja vaihtuu vain etukäteen kirjatuin ehdoin ja omistajan hyväksymänä.
- Virheet korjataan heti. Sääntöä ei muuteta tuloksen perusteella kesken jakson.

## 7. Omistajan päätettävät (paikanpitäjät)
- **PAIKANPITÄJÄ painot (b, c):** BTC 15 %, ETH 15 %, käteinen 70 %. Mitkä painot?
- **Rajat:** riskivahti sallii enintään 15 % per kolikko ja 90 % yhteensä. Säännön (a) BTC-osuus on siksi enintään 15 %,
  eikä "markkinan verran" ole mahdollista nykyisillä rajoilla. Kauppapäivinä riskivahti leikkaa myös yli 15 %:iin
  kasvaneet osuudet. Pidetäänkö rajat vai päätetäänkö sääntösalkulle omat?
- **Alkupäivä:** paikanpitäjä 1.1.2027.
- **Paluusääntö** hätäjarrun jälkeen (kohta 5): hyväksytäänkö ehdotus?
- **Muut salkut:** pysäytetäänkö flash-, pro- ja claude-salkut hallitusti, kun sääntösalkku käynnistyy (data säilyy)?
