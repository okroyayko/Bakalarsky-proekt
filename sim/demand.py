"""
Generator dopytu - vozidla aj chodci sa vkladaju do simulacie cez TraCI.

Prichody su nahodne (Poissonov proces) s intenzitou podla dat mesta
(data/intenzity.csv) vynasobenou urovnou dopravy. Uroven sa da menit
pocas behu (posuvnik vo webovej aplikacii).
"""
import csv
import warnings

import numpy as np

from .sumo_api import traci

FIELDS = ("vozidla_h", "chodci_h", "vlavo", "rovno", "vpravo", "nakladne", "autobusy")


def load_counts(file, hour):
    rows = {}
    with open(file, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if int(r["hodina"]) != int(hour):
                continue
            rows[r["rameno"].strip().lower()] = {k: float(r[k]) for k in FIELDS}
    if not rows:
        raise ValueError(f"v {file} nie su data pre hodinu {hour}")
    return rows


def hourly_profile(file):
    """sucet vozidiel a chodcov za vsetky ramena po hodinach (na graf denneho profilu)"""
    prof = {}
    with open(file, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            h = int(r["hodina"])
            v, p = prof.get(h, (0.0, 0.0))
            prof[h] = (v + float(r["vozidla_h"]), p + float(r["chodci_h"]))
    return dict(sorted(prof.items()))


class TrafficDemand:
    def __init__(self, inter, counts_file, hour=10, ped_offset=40.0, seed=1,
                 veh_level=1.0, ped_level=None):
        self.inter = inter
        self.rng = np.random.default_rng(seed)
        self.veh_level = veh_level
        self.ped_level = veh_level if ped_level is None else ped_level
        self.ped_offset = ped_offset
        counts = load_counts(counts_file, hour)
        mean = {k: sum(r[k] for r in counts.values()) / len(counts) for k in FIELDS}

        def row_for(name):
            if name in counts:
                return counts[name]
            base = name.rstrip("0123456789")
            if base in counts:
                return counts[base]
            warnings.warn(f"rameno '{name}' nie je v datach, pouzivam priemer")
            return mean

        # --- vozidla
        self.arms = []
        for a in inter.approaches:
            r = row_for(a.name)
            moves = [m for m in inter.movements if m.approach == a.name]
            if not moves:
                continue
            w = np.array([r[m.dir] for m in moves], dtype=float)
            w = w / w.sum() if w.sum() > 0 else np.ones(len(moves)) / len(moves)
            truck, bus = r["nakladne"], r["autobusy"]
            self.arms.append({
                "name": a.name,
                "rate": r["vozidla_h"] / 3600.0,
                "moves": moves,
                "p_move": w,
                "p_type": np.array([1.0 - truck - bus, truck, bus]),
            })

        # --- chodci
        self.ped_arms = inter.ped_arms()
        self.ped_rates = {name: row_for(name)["chodci_h"] / 3600.0 for name in self.ped_arms}
        self.ped_routes = {}

        self.vehicle_info = {}      # vid -> (cas vlozenia, rameno)
        self._n_veh = 0
        self._n_ped = 0

    # ------------------------------------------------------------------
    def _ped_place(self, name, as_start):
        kind, edge, length = self.ped_arms[name]
        off = min(self.ped_offset, length * 0.5)
        pos = length - off if kind == "in" else off
        return edge, pos

    def setup(self):
        """trasy vozidiel + predpocitane trasy chodcov (po spusteni SUMO)"""
        for m in self.inter.movements:
            traci.route.add(m.id, m.edges)
        names = list(self.ped_arms)
        for o in names:
            for d in names:
                if o == d:
                    continue
                fe, fp = self._ped_place(o, True)
                te, tp = self._ped_place(d, False)
                try:
                    stages = traci.simulation.findIntermodalRoute(fe, te, departPos=fp, arrivalPos=tp,
                                                                  pType="chodec")
                except traci.TraCIException:
                    continue
                edges = []
                for s in stages:
                    for e in s.edges:
                        if not edges or edges[-1] != e:
                            edges.append(e)
                if edges:
                    self.ped_routes[(o, d)] = (fe, fp, edges, tp)

    def set_level(self, veh_level=None, ped_level=None):
        if veh_level is not None:
            self.veh_level = max(0.0, float(veh_level))
        if ped_level is not None:
            self.ped_level = max(0.0, float(ped_level))

    def expected_flows(self, level=None):
        """ocakavana intenzita jednotlivych smerov [voz/h] - pouziva Websterov vypocet"""
        lv = self.veh_level if level is None else level
        out = {}
        for arm in self.arms:
            for m, p in zip(arm["moves"], arm["p_move"]):
                out[m.id] = arm["rate"] * 3600.0 * p * lv
        return out

    # ------------------------------------------------------------------
    def step(self, t, dt):
        added = []
        for arm in self.arms:
            n = self.rng.poisson(arm["rate"] * self.veh_level * dt)
            for _ in range(n):
                m = arm["moves"][self.rng.choice(len(arm["moves"]), p=arm["p_move"])]
                vtype = ("osobne", "nakladne", "autobus")[self.rng.choice(3, p=arm["p_type"])]
                vid = f"v{self._n_veh}_{arm['name']}"
                self._n_veh += 1
                traci.vehicle.add(vid, m.id, typeID=vtype, departLane="best", departSpeed="max")
                self.vehicle_info[vid] = (t, arm["name"])
                added.append(vid)

        if self.ped_routes:
            for o, rate in self.ped_rates.items():
                n = self.rng.poisson(rate * self.ped_level * dt)
                for _ in range(n):
                    dests = [d for (oo, d) in self.ped_routes if oo == o]
                    if not dests:
                        break
                    d = dests[self.rng.integers(len(dests))]
                    fe, fp, edges, tp = self.ped_routes[(o, d)]
                    pid = f"p{self._n_ped}_{o}"
                    self._n_ped += 1
                    traci.person.add(pid, fe, fp, typeID="chodec")
                    traci.person.appendWalkingStage(pid, edges, tp)
        return added
