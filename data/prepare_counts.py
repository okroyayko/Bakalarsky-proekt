"""
Prevod surovych dat zo scitania dopravy (otvorene data mesta) do formatu,
ktory pouziva simulacia (data/intenzity.csv).

Vstup: CSV s jednym riadkom na zaznam, napr.
    datum_cas;rameno;typ;pocet
    2025-05-13 07:15;Z;OA;42
    ...
Skript spocita priemerne hodinove intenzity pre kazde rameno.

  python data/prepare_counts.py surove.csv --sep ";" --time datum_cas --arm rameno \
         --count pocet --type typ --map "Z=zapad,V=vychod,S=sever,J=juh" \
         --peds chodci.csv --out data/intenzity.csv

Smerovanie (vlavo/rovno/vpravo) sa zadava rucne podla krizovatkoveho prieskumu
parametrom --turns, napr. "zapad=0.15/0.70/0.15,sever=0.25/0.45/0.30".
"""
import argparse
from collections import defaultdict

import pandas as pd

HEAVY = {"NA", "NV", "TNA", "TNV", "NAS", "AN", "TRUCK", "NAKLADNE"}
BUS = {"BUS", "A", "AUTOBUS"}


def parse_map(s):
    return dict(p.split("=") for p in s.split(",")) if s else {}


def hourly(df, time_col, arm_col, count_col, arm_map):
    df = df.copy()
    df[time_col] = pd.to_datetime(df[time_col], dayfirst=True)
    df["den"] = df[time_col].dt.date
    df["hodina"] = df[time_col].dt.hour
    df["rameno"] = df[arm_col].astype(str).map(lambda x: arm_map.get(x, x)).str.lower()
    per_day = df.groupby(["den", "hodina", "rameno"])[count_col].sum().reset_index()
    return per_day.groupby(["hodina", "rameno"])[count_col].mean()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("vehicles")
    ap.add_argument("--peds", default=None)
    ap.add_argument("--sep", default=",")
    ap.add_argument("--time", default="datum_cas")
    ap.add_argument("--arm", default="rameno")
    ap.add_argument("--count", default="pocet")
    ap.add_argument("--type", default=None, help="stlpec s kategoriou vozidla (nepovinne)")
    ap.add_argument("--map", default="", help="premapovanie nazvov ramien, napr. Z=zapad,V=vychod")
    ap.add_argument("--turns", default="", help="rameno=vlavo/rovno/vpravo,...")
    ap.add_argument("--out", default="data/intenzity.csv")
    a = ap.parse_args()

    arm_map = parse_map(a.map)
    veh = pd.read_csv(a.vehicles, sep=a.sep, keep_default_na=False)   # "NA" = nakladne auto, nie prazdna hodnota
    total = hourly(veh, a.time, a.arm, a.count, arm_map)

    heavy_share = defaultdict(lambda: (0.05, 0.02))
    if a.type:
        t = veh.copy()
        t["rameno"] = t[a.arm].astype(str).map(lambda x: arm_map.get(x, x)).str.lower()
        t["kat"] = t[a.type].astype(str).str.upper()
        for arm, g in t.groupby("rameno"):
            s = g[a.count].sum() or 1
            heavy_share[arm] = (g[g.kat.isin(HEAVY)][a.count].sum() / s,
                                g[g.kat.isin(BUS)][a.count].sum() / s)

    peds = None
    if a.peds:
        p = pd.read_csv(a.peds, sep=a.sep, keep_default_na=False)
        peds = hourly(p, a.time, a.arm, a.count, arm_map)

    turns = {}
    for item in filter(None, a.turns.split(",")):
        arm, v = item.split("=")
        turns[arm.lower()] = [float(x) for x in v.split("/")]

    rows = []
    for (h, arm), q in total.items():
        lt, st, rt = turns.get(arm, [0.2, 0.6, 0.2])
        hv, bus = heavy_share[arm]
        pq = float(peds.get((h, arm), 0.0)) if peds is not None else 0.0
        rows.append([h, arm, round(q), round(pq), lt, st, rt, round(hv, 3), round(bus, 3)])
    out = pd.DataFrame(rows, columns=["hodina", "rameno", "vozidla_h", "chodci_h",
                                      "vlavo", "rovno", "vpravo", "nakladne", "autobusy"])
    out.sort_values(["hodina", "rameno"]).to_csv(a.out, index=False)
    print(f"ulozene: {a.out} ({len(out)} riadkov)")


if __name__ == "__main__":
    main()
