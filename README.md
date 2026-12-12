# Interaktívna simulácia mestskej dopravy – riadenie svetelnej križovatky

Simulácia pešej a automobilovej premávky na svetelnej križovatke v SUMO, riadená z Pythonu cez TraCI.
Simulátor ponúka tri automatické spôsoby riadenia a ručný fázový plán z editora:

| Algoritmus | Súbor | Princíp |
|---|---|---|
| Pevný časový cyklus | `sim/controllers/fixed.py` | dĺžky zelených podľa Webstera, počas simulácie sa nemenia |
| Reaktívny (detektory prítomnosti) | `sim/controllers/actuated.py` | min/max zelená, predlžovanie podľa medzier na slučke E1, preskakovanie fáz, tlačidlo pre chodcov |
| Adaptívny (dĺžka kolóny) | `sim/controllers/adaptive.py` | zelená podľa kolóny z E2, výber fázy podľa skóre, ochrana proti vyhladovaniu |
| Vlastný pevný plán | `sim/controllers/manual.py` | používa dĺžky zelených fáz nastavené v pláne semafora na mape |

Metriky: priemerný čas čakania (vozidlá, chodci), priepustnosť [voz/h], maximálna dĺžka kolóny [voz, m].

## Inštalácia

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt   # obsahuje aj SUMO (balík eclipse-sumo)
```

Ak máte SUMO nainštalované z inštalátora (sumo.dlr.de), stačí mať nastavenú premennú `SUMO_HOME`.

## Spustenie

```bash
# 1. sieť (testovacia križovatka) + detektory
python network/build_network.py synthetic

#    alebo reálna križovatka z OpenStreetMap (openstreetmap.org -> Export -> map.osm)
python network/build_network.py osm --osm data/map.osm
#    a v config/settings.yaml prepnúť net_file a detektory na network/osm/...

# 2. jeden beh (výpis metrík), --gui otvorí sumo-gui
python run_sim.py --controller adaptive --level vysoka
python run_sim.py --controller fixed --level stredna --gui
python run_sim.py --controller manual --level stredna  # fázy a dĺžky z plánu mapy

# 3. experimenty: 3 algoritmy x 4 úrovne x 5 seedov -> results/*.csv
python experiments/run_experiments.py
python experiments/plot_results.py         # grafy results/*.png + results/tabulka.md

# 4. webová vizualizácia -> http://localhost:8000
python web/server.py

# testy
python -m pytest -q
```

## Webová simulácia

- Kamerou sa pohybuješ klávesmi **W** hore, **S** dole, **A** doľava a **D** doprava (alebo šípkami). Pri písaní do polí sa kamera nehýbe.
- Základné profily ciest sú **Jednosmerná · 1**, **1 + 1** a **2 + 2**. V poliach **V smere kreslenia** a **V protismere** môžeš napísať vlastný počet 0–8 pruhov pre každý smer; celkovo musí zostať aspoň jeden pruh.

- V editore vyber **Kruhový objazd**, nastav polomer a jeden alebo dva pruhy a klikni na mapu. Na voľnej ploche vznikne samotný kruh bez príjazdov (polomer 8–200 m); kliknutie do stredu existujúcej križovatky ju nahradí kruhom a pripojí pôvodné cesty. Ďalšie príjazdy môžeš dokresliť nástrojom **Cesta**.
- Vozidlá jazdia po kruhu proti smeru hodín, vjazdy dávajú prednosť a označené priechody majú prednosť pre chodcov. Zmena sa dá vrátiť tlačidlom **Späť**. Samostatná mapa s kruhom funguje aj bez semaforov.

- Pole **Semeno simulácie** nechaj prázdne pre nový náhodný beh. Zobrazené číslo semena môžeš zadať neskôr a zopakovať tak rovnaký dopyt.
- **Stiahnuť priebeh CSV** uloží posledných 10 minút grafu spolu s číslom semena, algoritmom a intenzitami; súbor otvoríš v Exceli alebo LibreOffice.
- Metrika **Premiestnené vozidlá** ukazuje počet prípadov, keď SUMO muselo presunúť zablokované vozidlo. Nenulový počet zvyčajne znamená, že sa v sieti tvorí vážny kolaps.
- Ak sa v súbore intenzít objaví záporná, nekonečná alebo nečíselná hodnota, simulácia vypíše príslušný stĺpec a riadok namiesto neskoršej chyby pri generovaní premávky.

## Dáta

`data/intenzity.csv` – hodinové intenzity pre každé rameno (vozidlá/h, chodci/h, podiel odbočení a ťažkých vozidiel).
Ukážkové hodnoty treba nahradiť dátami mesta: `data/prepare_counts.py` prevedie surový export zo sčítania
(záznam = čas, rameno, kategória, počet) do tohto formátu.

## Štruktúra

```
config/settings.yaml        všetky parametre (úrovne dopravy, časy signálov, parametre algoritmov)
network/                    tvorba siete (syntetická / OSM), detektory, typy vozidiel
data/                       intenzity dopravy a ich príprava
sim/intersection.py         popis križovatky zo siete (ramená, smery, priechody)
sim/demand.py               generátor vozidiel a chodcov (Poissonov proces)
sim/controllers/            base + 3 automatické algoritmy a vlastný plán
sim/metrics.py              metriky
sim/simulation.py           jeden beh simulácie
experiments/                dávkové experimenty a grafy
web/                        FastAPI server + HTML/JS vizualizácia
results/                    výsledky experimentov
docs/diagramy.drawio        diagramy (architektúra, algoritmy) pre draw.io
```

## Tím

| Člen | Časť |
|---|---|
| Človek 1 | sieť križovatky z OSM, detektory, konfigurácia SUMO, integrácia |
| Človek 2 | dáta mesta, generátor dopytu (vozidlá + chodci), úrovne dopravy |
| Človek 3 | spoločné jadro riadenia, pevný cyklus (Webster), metriky a experimenty |
| Človek 4 | reaktívny semafor s detektormi prítomnosti |
| Človek 5 | adaptívny algoritmus podľa dĺžky kolóny |
| Človek 6 | webová vizualizácia (server, canvas, ovládanie) |
