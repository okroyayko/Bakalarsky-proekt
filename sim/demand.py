"""
Generator dopytu - vozidla aj chodci sa vkladaju do simulacie cez TraCI.

Prichody su nahodne (Poissonov proces) s intenzitou podla dat mesta
(data/intenzity.csv) vynasobenou urovnou dopravy. Uroven sa da menit
pocas behu (posuvnik vo webovej aplikacii).
"""
import csv
import math
import warnings
from types import SimpleNamespace

import numpy as np

from roads.constants import EDITOR_EDGE_PREFIX
from .sumo_api import traci

FIELDS = ("vozidla_h", "chodci_h", "vlavo", "rovno", "vpravo", "nakladne", "autobusy")
TURN_RANDOMNESS = 0.4


def turn_probabilities(weights, randomness=TURN_RANDOMNESS):
    """Normalize observed turn weights while retaining a random-turn share."""
    weights = np.asarray(weights, dtype=float)
    if not len(weights):
        return weights
    # Malformed survey rows should never leak negative/NaN probabilities into
    # Generator.choice (which otherwise fails much later during a live run).
    weights = np.nan_to_num(weights, nan=0.0, posinf=0.0, neginf=0.0)
    weights = np.maximum(weights, 0.0)
    scale = weights.max(initial=0.0)
    if scale > 0:
        weights = weights / scale
        base = weights / weights.sum()
    else:
        base = np.full(len(weights), 1.0 / len(weights))
    if len(weights) > 1:
        randomness = float(randomness)
        if not math.isfinite(randomness):
            randomness = TURN_RANDOMNESS
        randomness = min(1.0, max(0.0, randomness))
        base = (1.0 - randomness) * base + randomness / len(weights)
    return base


def vehicle_type_probabilities(truck_share, bus_share):
    """Return a valid passenger/truck/bus distribution for imperfect count data."""
    shares = np.nan_to_num(np.asarray([truck_share, bus_share], dtype=float),
                           nan=0.0, posinf=0.0, neginf=0.0)
    truck, bus = np.clip(shares, 0.0, 1.0)
    weights = np.asarray([max(0.0, 1.0 - truck - bus), truck, bus])
    total = weights.sum()
    return weights / total if total > 0 else np.asarray([1.0, 0.0, 0.0])


def load_counts(file, hour):
    rows = {}
    with open(file, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"hodina", "rameno", *FIELDS}
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{file}: chýbajú stĺpce {', '.join(sorted(missing))}")
        for line, r in enumerate(reader, start=2):
            try:
                row_hour = int(r["hodina"])
            except (TypeError, ValueError) as error:
                raise ValueError(f"{file}: neplatná hodina na riadku {line}") from error
            if row_hour != int(hour):
                continue
            arm = (r["rameno"] or "").strip().lower()
            if not arm:
                raise ValueError(f"{file}: chýba rameno na riadku {line}")
            if arm in rows:
                raise ValueError(f"{file}: duplicitný záznam pre rameno '{arm}', hodina {hour}")
            values = {}
            for key in FIELDS:
                try:
                    value = float(r[key])
                except (TypeError, ValueError) as error:
                    raise ValueError(f"{file}: neplatná hodnota '{key}' na riadku {line}") from error
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"{file}: '{key}' musí byť konečné nezáporné číslo (riadok {line})")
                values[key] = value
            rows[arm] = values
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
            # Keep the measured left/straight/right proportions, but reserve
            # part of each approach's flow for every legal turn. This makes
            # side streets and less common turns visibly active in the live
            # simulation instead of allowing the dominant through-flow to
            # hide them for a long time.
            w = turn_probabilities(w)
            truck, bus = r["nakladne"], r["autobusy"]
            self.arms.append({
                "name": a.name,
                "rate": r["vozidla_h"] / 3600.0,
                "moves": moves,
                "p_move": w,
                "p_type": vehicle_type_probabilities(truck, bus),
            })

        # --- chodci
        self.ped_arms = inter.ped_arms()
        self.ped_rates = {name: row_for(name)["chodci_h"] / 3600.0 for name in self.ped_arms}
        self.ped_routes = {}
        self.network_ped_routes = {}
        # Alternate routes may visit another street before/after the chosen
        # controlled turn, while keeping the signal model's movement intact.
        self.route_variants = {}
        self._route_type_cache = {}

        self.vehicle_info = {}      # vid -> (cas vlozenia, rameno)
        self._n_veh = 0
        self._n_ped = 0
        self._mean_counts = mean

    def _add_editor_routes(self, mean):
        """Add traffic routes for dead-end branches drawn outside the main TLS arms."""
        net = self.inter.net
        edges = [e for e in net.getEdges()
                 if e.getFunction() == "" and any(e.allows(c) for c in ("passenger", "bus", "truck"))]
        adjacent = {}
        for edge in edges:
            a, b = edge.getFromNode().getID(), edge.getToNode().getID()
            adjacent.setdefault(a, set()).add(b)
            adjacent.setdefault(b, set()).add(a)
        used_routes = [traci.route.getEdges(route_id) for variants in self.route_variants.values()
                       for route_id in variants]
        known_sources = {route[0] for route in used_routes if route}
        sources = [e for e in edges if len(adjacent[e.getFromNode().getID()]) == 1
                   and e.getID() not in known_sources]
        sinks = [e for e in edges if len(adjacent[e.getToNode().getID()]) == 1]
        rate = mean["vozidla_h"] / 3600.0
        p_type = vehicle_type_probabilities(mean["nakladne"], mean["autobusy"])
        for source_index, source in enumerate(sources):
            moves = []
            for dest_index, dest in enumerate(sinks):
                if source.getToNode() == dest.getFromNode():
                    continue
                route_edges = self._route_between(source.getID(), dest.getID())
                if len(route_edges) < 2 or not route_edges[0] == source.getID() or route_edges[-1] != dest.getID():
                    continue
                moves.append(SimpleNamespace(
                    id=f"editor_{source_index}_{dest_index}", edges=route_edges,
                    approach=f"editor_{source_index}", exit=f"editor_{dest_index}",
                    dir="rovno", lanes=[]))
            if moves:
                self.arms.append({"name": moves[0].approach, "rate": rate, "moves": moves,
                                  "p_move": np.full(len(moves), 1.0 / len(moves)),
                                  "p_type": p_type.copy()})

    # ------------------------------------------------------------------
    def _ped_place(self, name, as_start):
        kind, edge, length = self.ped_arms[name]
        off = min(self.ped_offset, length * 0.5)
        pos = length - off if kind == "in" else off
        return edge, pos

    def setup(self):
        """trasy vozidiel + predpocitane trasy chodcov (po spusteni SUMO)"""
        for m in self.inter.movements:
            # Keep the movement selected from the controlled junction. Finding
            # a new shortest route between its far endpoints can silently turn
            # a requested straight movement into a loop/side-road turn.
            traci.route.add(m.id, m.edges)
            self.route_variants[m.id] = [m.id]
        self._complete_controlled_routes()
        self._add_random_route_variants()
        self._add_editor_routes(self._mean_counts)
        for arm in self.arms:
            for movement in arm["moves"]:
                if movement.id.startswith("editor_"):
                    traci.route.add(movement.id, movement.edges)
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
        self._build_network_ped_routes()

    def _build_network_ped_routes(self):
        """Find walk trips between sidewalk edges across every marked crossing."""
        pedestrian_edges = sorted(
            [edge for edge in self.inter.net.getEdges(withInternal=False)
             if edge.getFunction() == "" and edge.allows("pedestrian")],
            key=lambda edge: edge.getID())
        if len(pedestrian_edges) < 2:
            return
        for origin in pedestrian_edges:
            destinations = []
            depart_pos = max(0.1, min(origin.getLength() * 0.5, origin.getLength() - 0.1))
            for target in pedestrian_edges:
                if target == origin:
                    continue
                arrival_pos = max(0.1, min(target.getLength() * 0.5, target.getLength() - 0.1))
                try:
                    stages = traci.simulation.findIntermodalRoute(
                        origin.getID(), target.getID(), departPos=depart_pos,
                        arrivalPos=arrival_pos, pType="chodec")
                except traci.TraCIException:
                    continue
                edges = []
                for stage in stages:
                    for edge_id in stage.edges:
                        if not edges or edges[-1] != edge_id:
                            edges.append(edge_id)
                if edges:
                    destinations.append((target.getID(), edges, arrival_pos))
            if destinations:
                self.network_ped_routes[origin.getID()] = (depart_pos, destinations)

    @staticmethod
    def _join_routes(*parts):
        """Join SUMO routes which share their boundary edge."""
        joined = []
        for part in parts:
            part = tuple(part)
            if not part:
                return ()
            if joined and joined[-1] == part[0]:
                joined.extend(part[1:])
            else:
                joined.extend(part)
        return tuple(joined)

    def _route_between(self, start, end):
        first, last = self.inter.net.getEdge(start), self.inter.net.getEdge(end)
        for vclass, vtype in (("passenger", "osobne"), ("truck", "nakladne"), ("bus", "autobus")):
            if not first.allows(vclass) or not last.allows(vclass):
                continue
            try:
                route = traci.simulation.findRoute(start, end, vType=vtype)
            except traci.TraCIException:
                continue
            if route.edges:
                return tuple(route.edges)
        return ()

    def _boundary_edges(self):
        edges = [edge for edge in self.inter.net.getEdges(withInternal=False)
                 if edge.getFunction() == "" and any(edge.allows(kind) for kind in ("passenger", "truck", "bus"))]
        adjacent = {}
        for edge in edges:
            a, b = edge.getFromNode().getID(), edge.getToNode().getID()
            adjacent.setdefault(a, set()).add(b)
            adjacent.setdefault(b, set()).add(a)
        sources = [edge for edge in edges if len(adjacent[edge.getFromNode().getID()]) == 1]
        sinks = [edge for edge in edges if len(adjacent[edge.getToNode().getID()]) == 1]
        return sources, sinks

    def _complete_to_boundaries(self, route):
        """Keep a chosen turn/waypoint, adding a legal trip to/from the map edge."""
        route = tuple(route)
        sources, sinks = self._boundary_edges()
        # A deliberately closed map has no boundary. Keep its local trips.
        if not route or not sources or not sinks:
            return route
        source_ids, sink_ids = {edge.getID() for edge in sources}, {edge.getID() for edge in sinks}
        prefixes = [self._route_between(edge.getID(), route[0]) for edge in sources] if route[0] not in source_ids else [(route[0],)]
        suffixes = [self._route_between(route[-1], edge.getID()) for edge in sinks] if route[-1] not in sink_ids else [(route[-1],)]
        candidates = []
        for prefix in prefixes:
            for suffix in suffixes:
                candidate = self._join_routes(prefix, route, suffix)
                if not candidate:
                    continue
                first, last = self.inter.net.getEdge(candidate[0]), self.inter.net.getEdge(candidate[-1])
                if first.getFromNode() == last.getToNode():
                    continue
                candidates.append(candidate)
        return min(candidates, key=lambda edges: sum(self.inter.net.getEdge(e).getLength() for e in edges), default=())

    def _complete_controlled_routes(self):
        for movement in self.inter.movements:
            completed = self._complete_to_boundaries(movement.edges)
            if completed and completed != tuple(movement.edges):
                route_id = f"{movement.id}-boundary"
                traci.route.add(route_id, completed)
                self.route_variants[movement.id] = [route_id]

    def _add_random_route_variants(self, variants_per_movement=3):
        """Add destinations on editor streets without changing TLS turns.

        Each alternative keeps the selected incoming/outgoing pair at the
        controlled junction, then follows a SUMO-validated route into an
        editor street. Spawn logic randomly chooses among these variants.
        """
        vehicle_edges = [edge.getID() for edge in self.inter.net.getEdges(withInternal=False)
                         if edge.getFunction() == "" and any(
                             edge.allows(kind) for kind in ("passenger", "bus", "truck"))]
        editor_edges = [edge_id for edge_id in vehicle_edges
                        if edge_id.startswith(EDITOR_EDGE_PREFIX)]
        if not editor_edges:
            return
        for movement in self.inter.movements:
            variants = self.route_variants.setdefault(movement.id, [movement.id])
            split = len(self.inter.approach_by_name[movement.approach].chain)
            if split <= 0 or split >= len(movement.edges):
                continue
            # Keep the chosen inbound/outbound pair at the signal. Then let
            # SUMO route the car from that selected exit into a user-built
            # street. This makes side streets actual destinations without
            # changing the turn that the signal controller is servicing.
            prefix = tuple(movement.edges[:split + 1])
            outbound = movement.edges[split]
            targets = [edge for edge in editor_edges if edge not in prefix]
            if not targets:
                continue
            order = self.rng.permutation(len(targets))
            found = []
            for target_index in order:
                target = targets[int(target_index)]
                extension = self._route_between(outbound, target)
                route = self._join_routes(prefix, extension)
                route = self._complete_to_boundaries(route)
                if (not route or target not in route or route[0] != movement.edges[0]
                        or len(route) <= len(movement.edges)):
                    continue
                if route not in found:
                    found.append(route)
                if len(found) >= variants_per_movement:
                    break

            for index, route in enumerate(found):
                route_id = f"{movement.id}-random-{index}"
                traci.route.add(route_id, route)
                variants.append(route_id)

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
                route_ids = self.route_variants.get(m.id, [m.id])
                route_id = route_ids[int(self.rng.integers(len(route_ids)))]
                allowed = self._route_type_cache.get(route_id)
                if allowed is None:
                    edges = [self.inter.net.getEdge(edge) for edge in traci.route.getEdges(route_id)]
                    allowed = np.array([all(edge.allows(kind) for edge in edges)
                                        for kind in ("passenger", "truck", "bus")], dtype=bool)
                    self._route_type_cache[route_id] = allowed
                type_index = ("osobne", "nakladne", "autobus").index(vtype)
                if not allowed[type_index]:
                    probabilities = arm["p_type"] * allowed
                    if probabilities.sum() == 0:
                        probabilities = allowed.astype(float)
                    if probabilities.sum() == 0:
                        continue
                    probabilities = probabilities / probabilities.sum()
                    vtype = ("osobne", "nakladne", "autobus")[self.rng.choice(3, p=probabilities)]
                traci.vehicle.add(vid, route_id, typeID=vtype, departLane="best", departSpeed="max")
                self.vehicle_info[vid] = (t, arm["name"])
                added.append(vid)

        if self.network_ped_routes:
            origins = list(self.network_ped_routes)
            total_rate = sum(self.ped_rates.values())
            per_origin_rate = total_rate / len(origins) if origins else 0.0
            for origin in origins:
                n = self.rng.poisson(per_origin_rate * self.ped_level * dt)
                depart_pos, destinations = self.network_ped_routes[origin]
                for _ in range(n):
                    target, edges, arrival_pos = destinations[int(self.rng.integers(len(destinations)))]
                    pid = f"p{self._n_ped}_network"
                    self._n_ped += 1
                    traci.person.add(pid, origin, depart_pos, typeID="chodec")
                    traci.person.appendWalkingStage(pid, edges, arrival_pos)
        elif self.ped_routes:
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
