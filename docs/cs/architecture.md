# Architektura: jedna integrace, více vodáren

[English](../architecture.md)

Stav: odsouhlaseno, ve vývoji. Nahrazuje rozsah omezený na Beroun
v [zadání](../../zadani-ha-vak-beroun.md); jeho ostatní požadavky platí dál.

## Co je společné

Zákaznický portál `InternetUSYS` používá několik českých vodáren. Přihlašovací formulář mají
stejný, zdroj dat chytrých vodoměrů se ale může lišit:

| Vodárna | Portál | Data vodoměru |
|---|---|---|
| VAK Beroun | `https://zakaznik.vakberoun.cz` | Stránka portálu `ProfileData.aspx`, viz [api.md](api.md) |
| VAK Pardubice | `https://zakaznik.vakpce.cz` | Stránka portálu `ProfileData.aspx` (podle vak-pardubice-vodomer) |
| BVK Brno | `https://zis.bvk.cz` | SUEZ eMIS (podle bvk_water_monitor) |
| OVAK Ostrava | `https://zis.ovak.cz` | SUEZ eMIS (podle ovak-water) |

## Návrh

- **Doména:** `usys_water`, uživatelům se zobrazí „České vodárenské portály (USYS)“. Samotná
  doména se neváže na Česko, protože portál má v sobě připravené i další jazyky.
- **Jazyky:** angličtina a čeština, v uživatelském rozhraní i v dokumentaci.
- **Nastavení:** vybrat známou vodárnu, nebo „Jiná“ a zadat základní adresu portálu, potom
  e-mail a heslo.
- **Klient portálu:** dostane základní adresu; řeší přihlášení, relaci a navigaci.
- **Zdroj dat:** malé rozhraní, které vrací vodoměry a odečty s časem. Každý zdroj (stránka
  portálu, SUEZ, ...) je jedna implementace. Nejdřív vznikne jen ta pro Beroun.
- **Vše ostatní** (entity, statistiky, hlídání úniku) pracuje jen s odečty a o konkrétní
  vodárně nic neví.
- **Identita:** záznamy integrace, zařízení a statistiky se rozlišují i podle adresy portálu,
  nejen podle účtu nebo vodoměru, protože čísla vodoměrů se mezi vodárnami mohou opakovat.

## Stahování

- Interval si uživatel nastaví v možnostech integrace a může ho kdykoli změnit bez restartu:
  výchozí 6 hodin (4× denně), nejméně 1 hodina, nejvíce 24 hodin.
- Ke každému čekání se přidá náhodně až 10 minut, aby se všechny neptaly portálu ve stejnou chvíli.
  Podmínky užití jsme nenašli; nízká četnost je projev ohleduplnosti.
- Každé stažení vrátí všechny hodinové odečty za zvolené období, takže delší interval
  neubírá na podrobnosti. Vynechaná stažení doplní nejbližší úspěšné.
- Běžné stažení používá výchozí období portálu (v našem testu jeden měsíc), které nevyžaduje
  další požadavek. Delší období se načítá jen při prvním importu nebo po delší mezeře.
- Po chybě počkat 30 minut a pokaždé dvakrát déle, nejvýše však běžný interval. Při startu
  to vyžaduje Home Assistant **2026.12**, což je minimální verze: starší verze požadovanou
  prodlevu ignorují a zkoušejí to znovu během sekund.
- Relaci používat, dokud platí; při chybách interval prodlužovat.
- Odmítnuté přihlášení se zopakuje jednou, po 2 hodinách, protože potíže portálu mohou
  vypadat stejně jako špatné heslo. Po druhém odmítnutí se integrace zeptá uživatele
  a sama to přestane zkoušet. Každé ruční opětovné načtení integrace zkusí přihlášení hned
  jednou znovu. Uložení změněných možností dvouhodinové čekání nezkrátí, a pokud to integrace
  už přestala zkoušet, jen znovu požádá o heslo. Je-li portál při ručním opětovném načtení
  nedostupný, platí obvyklé opakování po chybě a uložení změněných možností to pak zkusí hned.
  Čekání nezkrátí ani to, že Home Assistant hned po svém startu sám opakuje nezdařené
  nastavení. Po úspěšném načtení, po přihlášení přijatém ve formuláři pro heslo nebo
  Překonfigurovat a po restartu Home Assistantu se začíná znovu od začátku.

## Verze smlouvy

Portál může jedno odběrné místo uvést vícekrát: účetní systém vytvoří novou verzi smlouvy po
změně, na kterou je navázána fakturace (pevná složka ceny, kód ceny, ...). Řádky seznamu proto
**nejsou** samostatná odběrná místa. Zařízení určovat podle vodoměru, řádky vedoucí ke stejnému
vodoměru sloučit a jejich odečty nikdy nesčítat. Který řádek obsahuje aktuální data, je nutné
ověřit, ne odvozovat z pořadí.

## Když některá místa selžou

První import určí počáteční stav statistiky vodoměru, proto se vodoměr importuje, až když je jeho
starší historie úplná. Když při ročním načtení některé místo selže:

- Čekají vodoměry, které tento řádek dodal v běžném načtení těsně předtím, i když se jejich
  ostatní řádky přečetly. Zbylé se importují.
- Čekají všechny vodoměry, pokud není jisté, které k řádku patří: v tom načtení se nečetl, některé
  jeho měřicí místo nic nedodalo nebo se změnil počet řádků.
- Po každé chybě se znovu otevře seznam míst. Když to selže, relace skončila nebo se seznam
  změnil, selže celé načtení. Další přihlášení se neprovádí.
- Vodoměr čeká i tehdy, když řádek, který právě dodal jeho nové odečty, nedodá žádné starší.
- Každé takové načtení se počítá jako jedna chyba pro zprávu v Opravách.

Známé omezení: pokud řádek, který selhal, nyní dodává jen jiné vodoměry, ale obsahuje i starší
odečty tohoto (vodoměr přesunutý mezi místy), nepozná se to.

## Pravidla pro vlastní adresu

- Pouze HTTPS, zkráceno na schéma, server a případnou cestu. Bez přihlašovacích údajů v adrese.
- Než se integrace zeptá na heslo, ověří, že stránka je přihlašovací formulář InternetUSYS.
- Heslo nikdy neposílat na jiný server, ani po přesměrování.
- Pokud přihlášení projde, ale není nalezen známý zdroj dat, jasně to oznámit. Nic nehádat.
- Vodárnu označit za podporovanou, až když ji někdo ověří se skutečným účtem.
