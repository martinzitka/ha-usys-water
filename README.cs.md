# České vodárenské portály (USYS) pro Home Assistant

[English](README.md)

Čte údaje chytrých vodoměrů ze zákaznických portálů českých vodáren, které běží na systému
USYS (InternetUSYS). Prvním podporovaným portálem je **VAK Beroun**.

Neoficiální projekt, který nemá žádnou vazbu na vodárny ani na společnost USYS.
**Stav: raná verze, vyzkoušená s jedním účtem VAK Beroun.**

- [Architektura](docs/cs/architecture.md)
- [Chování portálu](docs/cs/api.md)
- [Původní zadání](zadani-ha-vak-beroun.md)

Data přicházejí se zpožděním několika hodin. Před prasklým potrubím vás neochrání; na to
použijte místní čidlo zaplavení nebo uzávěr vody.

## Instalace

Vyžaduje Home Assistant **2026.12** nebo novější.

### Pomocí HACS

1. V HACS otevřete nabídku se třemi tečkami, zvolte **Vlastní repozitáře**, zadejte
   `https://github.com/martinzitka/ha-usys-water` a jako typ vyberte **Integrace**.
2. Najděte v HACS **Czech water portals (USYS)**, stáhněte ji a restartujte Home Assistant.

Nové verze pak HACS nabídne jako aktualizace. Pokud jste integraci dříve zkopírovali ručně,
nainstalujte ji stejným způsobem; nastavení i historie zůstanou.

### Ručně

1. Zkopírujte složku `custom_components/usys_water` do `custom_components` ve složce
   s konfigurací Home Assistantu (tam, kde je `configuration.yaml`).
2. Restartujte Home Assistant.

### Nastavení

1. Otevřete **Nastavení → Zařízení a služby → Přidat integraci** a vyhledejte **USYS**.
2. Vyberte vodárnu a přihlaste se stejně jako na portálu.

Možnosti integrace mají tři stránky:

- **Obecné:** interval načítání (1 až 24 hodin, výchozí 6) a u účtu s více vodoměry také
  výběr těch, které se mají používat.
- **Hlídání úniku:** viz [níže](#hlídání-úniku).
- **Ceny vody:** viz [Náklady](#náklady).

E-mail nebo heslo změníte volbou **Překonfigurovat** v nabídce integrace.

## Panel Energie

V nastavení panelu Energie přidejte v části spotřeby vody nový zdroj a vyberte **Vodoměr**
s číslem vašeho vodoměru. Je to jediný zdroj vody, který je potřeba přidat.

- Při prvním spuštění se načte celá hodinová historie, kterou portál nabízí. Další načtení
  přidávají nové hodiny a opravy a doplní výpadky.
- Když se starší historii opakovaně nepodaří načíst, objeví se zpráva v **Nastavení →
  Opravy**. Dokud se nenačte, nová data daného vodoměru se do panelu Energie neukládají.
- Spotřeba se zobrazí u hodiny, kdy k ní došlo, ale s několikahodinovým zpožděním.
- Hodiny, které na portálu chybí, se neodhadují. Jejich spotřeba se objeví v nejbližší
  známé hodině.
- Nový vodoměr po výměně má vlastní statistiku. Přidejte ji jako další zdroj a původní
  ponechte.
- Odebráním integrace se načtená historie nesmaže.

### Náklady

Home Assistant u importovaných statistik neumožňuje zadat pevnou cenu, proto jsou tyto volby
zašedlé. Náklady počítá sama integrace:

1. Otevřete možnosti integrace, zvolte **Ceny vody** a přidejte cenu za m³ včetně stočného
   a DPH. Den nechte prázdný.
2. V panelu Energie upravte zdroj vody, zvolte možnost se statistikou, která **sleduje
   celkové náklady**, a vyberte **Vodoměr … – náklady**.

- Portál cenu neposkytuje. Najdete ji na faktuře nebo v ceníku vodárny.
- První cena nemá den a platí pro veškerou dřívější spotřebu. Pokud je zadaná aspoň
  jedna cena, musí být bez dne právě jedna.
- Když se cena změní, přidejte další se dnem, od kterého platí, v minulosti i v budoucnosti.
  Platí od začátku tohoto dne do další změny.
- Chcete-li cenu opravit nebo přesunout na jiný den, upravte ji v seznamu. Smažete ji
  odebráním ze seznamu. Bez zadané ceny se náklady nepočítají.
- Dokud stránku neodešlete, nic se neuloží. Potom se náklady přepočítají, i za dosavadní
  spotřebu.
- Ceny zadané s hodinou ve verzi 0.2.1 nebo starší začnou po uložení stránky platit od
  začátku daného dne. Pokud dvě z nich připadají na stejný den, jednu nejdřív odeberte.
- Pevné roční poplatky se nezapočítávají. Cena je společná pro všechny vodoměry účtu.

## Senzory

Každý vodoměr je zařízení s těmito senzory:

| Senzor | Jednotka | Poznámka |
|---|---|---|
| Stav vodoměru | m³ | Poslední známý stav |
| Poslední celý den | L | Místní den od půlnoci do půlnoci; datum je v atributu |
| Tento měsíc | m³ | Měsíc posledního odečtu, mění se tedy několik hodin po půlnoci |
| Poslední odečet | čas | Ukazuje stáří dat |

Když je portál nedostupný, senzory si drží poslední hodnoty. V panelu Energie se záměrně
nenabízejí, protože se mění až hodiny po skutečném odběru. Pro panel použijte
hodinovou statistiku popsanou výše.

## Hlídání úniku

Každý vodoměr má také tato upozornění. Zobrazují stav **Problém** nebo **OK**.

| Upozornění | Problém nastane, když | Možnosti na stránce **Hlídání úniku** |
|---|---|---|
| Podezření na únik | V posledních 24 hodinách odečtů nebyla ani jedna hodina bez odběru | Počet hodin; tolerance v litrech (výchozí 0) |
| Nadměrná denní spotřeba | Spotřeba za poslední celý den, nebo už za následující neúplný den, překročila váš limit | Denní limit; bez něj toto upozornění neexistuje |

- **Před prasklým potrubím včas nevarují**, protože data jsou několik hodin stará. Pomohou
  odhalit protékající záchod nebo kapající kohoutek.
- Vodoměry většinou počítají celé litry, takže únik pod zhruba 1 litr za hodinu může
  zůstat bez povšimnutí.
- Když odečty chybí nebo jsou starší než 24 hodin, stav je **neznámý**, nikdy OK.
  Při intervalu načítání nad zhruba 18 hodin se to může stávat pravidelně.
- Pokud něco odebírá vodu každou hodinu, zvyšte toleranci. S volbou pomůže atribut
  s nejnižší hodinovou spotřebou.

### Upozornění do telefonu

Ukázková automatizace. Entitu a telefon nahraďte svými:

```yaml
alias: Upozornění na únik vody
mode: queued
triggers:
  - trigger: state
    entity_id: binary_sensor.water_meter_suspected_leak
    not_from: unavailable  # Neopakovat zprávu po restartu
    to: "on"
actions:
  - action: notify.mobile_app_my_phone
    data:
      title: Možný únik vody
      message: >-
        Voda se odebírá každou hodinu už nejméně den. Zkontrolujte záchody a kohoutky.
```

## Nahlášení problému

V nabídce integrace stáhněte diagnostiku a přiložte ji k
[hlášení](https://github.com/martinzitka/ha-usys-water/issues). Obsahuje vodárnu, nastavení, počty
a časy odečtů a poslední chybu, ale žádné přihlašovací údaje, číslo vodoměru, adresu ani
spotřebu. Home Assistant k ní přidá svou verzi a seznam vašich vlastních integrací.

Pokud se integrace nespustila, Home Assistant diagnostiku nenabídne. Zkopírujte místo ní
z **Nastavení → Systém → Protokoly** zprávy, které zmiňují `usys_water`. Protokol obsahuje
i zprávy jiných integrací, proto ho do veřejného hlášení nepřikládejte celý.

## Ověření vašeho portálu

Potřebujete [uv](https://docs.astral.sh/uv/). Zkopírujte `.env.example` do `.env`, vyplňte přihlašovací údaje a spusťte kontrolu. Data
pouze čte: jednou se přihlásí a vypíše poslední stav a spotřebu za 7 dní.

    uv run tools/portal_probe.py

## Záznam komunikace s portálem

Soubor HAR obsahuje vaše heslo a osobní údaje. Ukládejte ho do složky `captures/`, kterou
git ignoruje, a sdílejte jen očištěnou kopii, a to až po kontrole.

1. Do `captures/redact.txt` napište své osobní údaje, každý na samostatný řádek.
2. Zaznamenejte HAR se zapnutým filtrem **All** (Vše) a uložte ho jako `captures/portal.har`.
3. Spusťte `python tools/sanitize_har.py captures/portal.har`.
4. V souboru `captures/sanitized/portal.har` vyhledejte své jméno, adresu, datum narození
   a číslo vodoměru.
5. Až původní HAR nebudete potřebovat, smažte ho.

## Testy

Klient portálu a nástroje:

    uv run pytest

Uvnitř Home Assistantu, na Linuxu nebo ve WSL, ve zvláštním prostředí, aby první příkaz zůstal
rychlý:

    UV_PROJECT_ENVIRONMENT="$HOME/.cache/usys-water-ha" uv run --locked --group ha pytest -n 4 tests/ha

Pokud stejnou složku používáte z Windows i z WSL, nastavte pro uv ve WSL vlastní prostředí i pro
ostatní příkazy. Jinak nahradí `.venv` vytvořené ve Windows:

    export UV_PROJECT_ENVIRONMENT="$HOME/.cache/usys-water-dev"

## Licence

[MIT](LICENSE). Části kódu vycházejí z jiných projektů, viz [oznámení třetích stran](THIRD_PARTY_NOTICES.md).
