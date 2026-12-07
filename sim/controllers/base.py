"""
Spolocny zaklad vsetkych riadiacich algoritmov.

Semafor riadime cez TraCI priamo stavom signalov (setRedYellowGreenState).
Z povodneho programu, ktory vytvoril netconvert, zistime "fazy" (stage) -
kombinacie zelenych signalov. Prechod medzi fazami generujeme sami:

    zelena A -> (vypratanie chodcov) -> zlta -> vsetko cervene -> zelena B

Vdaka tomu moze adaptivny algoritmus prepinat fazy v lubovolnom poradi.
"""
from collections import deque

from ..sumo_api import traci

GREEN = "Gg"


class Stage:
    def __init__(self, idx, state, duration=0.0):
        self.idx = idx
        self.state = state          # nominalny stav signalov (chodci maju zelenu)
        self.duration = float(duration)  # zelena z rucneho programu SUMO
        self.veh_links = []         # indexy signalov pre vozidla, ktore maju zelenu
        self.ped_links = []
        self.lanes = []             # obsluhovane prijazdove pruhy
        self.crossings = []         # obsluhovane priechody
        self.label = ""
        self.last_end = 0.0         # kedy naposledy skoncila zelena
        self.green_time_total = 0.0


class BaseController:
    name = "base"
    label = "zaklad"
    ped_always = False              # pevny cyklus dava chodcom zelenu vzdy

    def __init__(self, inter, params, demand=None, step_length=1.0):
        self.inter = inter
        self.p = params
        self.demand = demand
        self.dt = step_length
        self.tls = inter.tls_id

    # ------------------------------------------------------------------ setup
    def setup(self):
        links = traci.trafficlight.getControlledLinks(self.tls)
        self.n_links = len(links)
        self.link_lane = [None] * self.n_links
        self.link_crossing = [None] * self.n_links
        self.link_move = [None] * self.n_links
        move_by_edges = {(m.approach, m.exit): m for m in self.inter.movements}
        for k, lk in enumerate(links):
            if not lk:
                continue
            in_lane, out_lane, via = lk[0]
            # signal pre chodcov: walkingarea -> crossing
            crossing = next((x.rsplit("_", 1)[0] for x in (out_lane, via)
                             if x and x.rsplit("_", 1)[0] in self.inter.crossing_by_id), None)
            if crossing:
                self.link_crossing[k] = crossing
                continue
            if in_lane.startswith(":"):
                continue
            self.link_lane[k] = in_lane
            a = self.inter.approach_by_edge.get(in_lane.rsplit("_", 1)[0])
            x = self.inter.exit_by_edge.get(out_lane.rsplit("_", 1)[0])
            if a and x:
                self.link_move[k] = move_by_edges.get((a.name, x.name))
        self.veh_idx = [k for k in range(self.n_links) if self.link_lane[k]]
        self.ped_idx = [k for k in range(self.n_links) if self.link_crossing[k]]

        self.stages = self._extract_stages()
        if not self.stages:
            raise RuntimeError("nepodarilo sa najst ziadnu zelenu fazu")

        # detektory podla pruhu
        loops = traci.inductionloop.getIDList()
        self.e1 = {traci.inductionloop.getLaneID(d): d for d in loops if not d.startswith("e1s_")}
        self.e1_stop = {traci.inductionloop.getLaneID(d): d for d in loops if d.startswith("e1s_")}
        self.e2 = {traci.lanearea.getLaneID(d): d for d in traci.lanearea.getIDList()}
        self.walkingareas = {e.getID() for e in self.inter.net.getEdges(withInternal=True)
                             if e.getFunction() == "walkingarea"}

        self._ped_cache_t = None
        self.cur = 0
        self.elapsed = 0.0
        self.ped_on = self.ped_request(0)
        self.seq = deque()
        self.seq_t = 0.0
        self.target = None
        self.state = None
        self.switches = 0
        self.ped_since = 0.0
        self.apply(self.green_state(0, self.ped_on))
        self.on_green_start(0, 0.0)

    def _extract_stages(self):
        prog = traci.trafficlight.getProgram(self.tls)
        logics = traci.trafficlight.getAllProgramLogics(self.tls)
        logic = next((lg for lg in logics if lg.programID == prog), logics[0])
        by_key = {}
        duration_by_key = {}
        order = []
        for ph in logic.phases:
            s = ph.state
            if any(c in "yYuo" for c in s):
                continue                        # zlta / prechodova faza
            if not any(s[k] in GREEN for k in range(len(s))):
                continue                        # vsetko cervene
            key = "".join(s[k] for k in self.veh_idx)
            if key not in by_key:
                by_key[key] = list(s)
                duration_by_key[key] = max(0.0, float(ph.duration))
                order.append(key)
            else:                               # rovnaka faza, len ina zelena chodcov
                st = by_key[key]
                duration_by_key[key] += max(0.0, float(ph.duration))
                for k in self.ped_idx:
                    if s[k] in GREEN:
                        st[k] = "G"
        stages = []
        for i, key in enumerate(order):
            st = Stage(i, "".join(by_key[key]), duration_by_key[key])
            st.veh_links = [k for k in self.veh_idx if st.state[k] in GREEN]
            st.ped_links = [k for k in self.ped_idx if st.state[k] in GREEN]
            st.lanes = sorted({self.link_lane[k] for k in st.veh_links})
            st.crossings = sorted({self.link_crossing[k] for k in st.ped_links})
            st.label = self._stage_label(st)
            stages.append(st)
        return stages

    def _stage_label(self, st):
        dirs = {}
        for k in st.veh_links:
            m = self.link_move[k]
            if m is None or st.state[k] != "G":
                continue
            dirs.setdefault(m.approach, set()).add(m.dir)
        parts = [f"{a}: {'+'.join(sorted(d))}" for a, d in dirs.items()]
        if st.crossings:
            arms = sorted({self.inter.crossing_by_id[c].arm for c in st.crossings})
            parts.append("chodci cez " + ", ".join(arms))
        return "; ".join(parts) or f"faza {st.idx + 1}"

    # ----------------------------------------------------------- signaly
    def apply(self, state):
        if state != self.state:
            traci.trafficlight.setRedYellowGreenState(self.tls, state)
            self.state = state

    def green_state(self, i, ped):
        s = list(self.stages[i].state)
        if not ped:
            for k in self.stages[i].ped_links:
                s[k] = "r"
        return "".join(s)

    def ped_clearance(self, crossings):
        if not crossings:
            return 0.0
        longest = max(self.inter.crossing_by_id[c].length for c in crossings)
        return round(longest / self.p["ped_speed"])

    def transition(self, frm, to):
        """postupnost (stav, trvanie) z jednej zelenej do druhej"""
        seq = []
        cur = list(frm)
        ped_off = [k for k in self.ped_idx if cur[k] in GREEN and to[k] not in GREEN]
        if ped_off:
            for k in ped_off:
                cur[k] = "r"
            crs = {self.link_crossing[k] for k in ped_off}
            seq.append(("".join(cur), self.ped_clearance(crs)))
        veh_off = [k for k in self.veh_idx if cur[k] in GREEN and to[k] not in GREEN]
        if veh_off:
            y = list(cur)
            for k in veh_off:
                y[k] = "y"
            seq.append(("".join(y), self.p["yellow"]))
            if self.p["all_red"] > 0:
                ar = [cur[k] if (cur[k] in GREEN and to[k] in GREEN) else "r" for k in range(len(cur))]
                seq.append(("".join(ar), self.p["all_red"]))
        seq.append((to, None))
        return seq

    def switch_to(self, nxt, t):
        ped = self.ped_request(nxt)
        to = self.green_state(nxt, ped)
        st = self.stages[self.cur]
        st.green_time_total += self.elapsed
        self.seq = deque(self.transition(self.state, to))
        self.seq_t = 0.0
        self.target = (nxt, ped)
        self.switches += 1
        self._advance_seq(t)

    def _advance_seq(self, t):
        state, dur = self.seq[0]
        self.apply(state)
        if dur is None:
            self.stages[self.cur].last_end = t
            nxt, ped = self.target
            self.seq.clear()
            self.cur, self.ped_on, self.elapsed = nxt, ped, 0.0
            self.ped_since = 0.0
            self.on_green_start(nxt, t)

    def in_transition(self):
        return bool(self.seq)

    # ------------------------------------------------------------ krok
    def step(self, t):
        if self.seq:
            self.seq_t += self.dt
            if self.seq_t >= self.seq[0][1] - 1e-6:
                self.seq.popleft()
                self.seq_t = 0.0
                self._advance_seq(t)
            return
        self.elapsed += self.dt
        if not self.ped_on and self.stages[self.cur].crossings and self.ped_request(self.cur):
            # chodec stlacil tlacidlo pocas zelenej pre "jeho" smer -> zapneme zelenu chodcom
            self.ped_on = True
            self.ped_since = self.elapsed
            self.apply(self.green_state(self.cur, True))
        nxt = self.decide(t)
        if nxt is not None and nxt != self.cur:
            self.switch_to(nxt, t)

    # -------------------------------------------------- senzory (detektory)
    def halting(self, lane):
        """pocet stojacich vozidiel v pruhu (E2 detektor, ak existuje)"""
        d = self.e2.get(lane)
        if d:
            return traci.lanearea.getLastStepHaltingNumber(d)
        return traci.lane.getLastStepHaltingNumber(lane)

    def since_detection(self, lane):
        """cas od posledneho prejazdu vozidla cez slucku E1 [s]"""
        d = self.e1.get(lane)
        if d:
            return traci.inductionloop.getTimeSinceDetection(d)
        return 0.0 if traci.lane.getLastStepVehicleNumber(lane) else 1e9

    def since_discharge(self, lane):
        """cas od posledneho vozidla, ktore preslo stopcarou [s]"""
        d = self.e1_stop.get(lane)
        if d:
            return traci.inductionloop.getTimeSinceDetection(d)
        return self.since_detection(lane)

    def peds_waiting(self):
        """pocet chodcov cakajucich pred kazdym priechodom ("stlacene tlacidlo")"""
        t = traci.simulation.getTime()
        if self._ped_cache_t == t:
            return self._ped_cache
        cnt = {c.id: 0 for c in self.inter.crossings}
        for pid in traci.person.getIDList():
            if traci.person.getRoadID(pid) not in self.walkingareas:
                continue
            nxt = traci.person.getNextEdge(pid)
            if nxt in cnt and traci.person.getWaitingTime(pid) > 0:
                cnt[nxt] += 1
        self._ped_cache, self._ped_cache_t = cnt, t
        return cnt

    def stage_peds(self, i):
        w = self.peds_waiting()
        return sum(w.get(c, 0) for c in self.stages[i].crossings)

    def min_green(self, i, ped):
        g = self.p["min_green"]
        if ped and self.stages[i].crossings:
            since = self.ped_since if i == self.cur else 0.0
            g = max(g, since + self.p["ped_min_walk"])
        return g

    # ------------------------------------------- metody pre konkretne algoritmy
    def ped_request(self, i):
        return self.ped_always and bool(self.stages[i].crossings)

    def on_green_start(self, i, t):
        pass

    def decide(self, t):
        raise NotImplementedError

    def info(self):
        """stav pre webovu vizualizaciu"""
        st = self.stages[self.cur]
        return {
            "stage": self.cur,
            "stage_label": st.label,
            "elapsed": round(self.elapsed, 1),
            "transition": self.in_transition(),
            "state": self.state,
            "switches": self.switches,
        }
