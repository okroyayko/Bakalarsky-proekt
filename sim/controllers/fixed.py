"""
1) Pevny casovy cyklus.

Dlzky zelenych sa vypocitaju raz na zaciatku Websterovou metodou
z ocakavanej intenzity a pocas simulacie sa uz nemenia.

    C0 = (1.5 * L + 5) / (1 - Y)
    g_i = (C0 - L) * y_i / Y

L  - strateny cas v cykle (zlta + vsetko cervene + rozjazd) za vsetky fazy
y_i - stupen vytazenia fazy i = max(q / (s * pocet pruhov)) cez prijazdy fazy
Y  - sucet y_i

Intenzita q sa prepocita na jednotkove vozidla (pcu): odbocenie vlavo
bez chranenej sipky "stoji" viac ako jazda rovno, nakladne auto viac ako osobne.
"""
from .base import BaseController


class FixedTimeController(BaseController):
    name = "fixed"
    label = "Pevný cyklus"
    ped_always = True

    def setup(self):
        # plan treba mat pred prvou fazou, preto najprv nacitame fazy z rodica
        self.green = None
        super().setup()
        self.compute_plan()

    def _primary_stage(self, k):
        """faza, v ktorej ma signal k hlavnu zelenu (G); inak prvu s 'g'"""
        for st in self.stages:
            if st.state[k] == "G":
                return st.idx
        for st in self.stages:
            if st.state[k] == "g":
                return st.idx
        return None

    def compute_plan(self):
        p = self.p
        level = None
        if p.get("design_level") is not None and self.demand is not None:
            level = p["design_level_value"]
        flows = self.demand.expected_flows(level) if self.demand else {}
        s = p["saturation_flow"]
        n = len(self.stages)

        # pohyby (smer + prijazd) -> faza, kde su obsluzene
        stage_moves = {i: {} for i in range(n)}     # i -> {prijazd: (set pohybov, set pruhov)}
        for k in self.veh_idx:
            m = self.link_move[k]
            i = self._primary_stage(k)
            if m is None or i is None:
                continue
            moves, lanes = stage_moves[i].setdefault(m.approach, (set(), set()))
            moves.add(m.id)
            lanes.add(self.link_lane[k])

        pcu = p["pcu"]
        heavy = {}
        if self.demand:
            for arm in self.demand.arms:
                heavy[arm["name"]] = 1.0 + (pcu["tazke"] - 1.0) * float(arm["p_type"][1] + arm["p_type"][2])
        protected = {}
        for k in self.veh_idx:
            m = self.link_move[k]
            if m is not None and any(st.state[k] == "G" for st in self.stages):
                protected[m.id] = True

        def e(mid, m_dir):
            if m_dir == "vlavo":
                return pcu["vlavo_chranene"] if protected.get(mid) else pcu["vlavo"]
            return pcu.get(m_dir, 1.0)

        dir_of = {m.id: m.dir for m in self.inter.movements}
        y = []
        for i in range(n):
            yi = 0.0
            for appr, (moves, lanes) in stage_moves[i].items():
                q = sum(flows.get(mid, 0.0) * e(mid, dir_of[mid]) for mid in moves)
                q *= heavy.get(appr, 1.0)
                yi = max(yi, q / (s * max(1, len(lanes))))
            y.append(yi)
        Y = sum(y)
        L = n * (p["yellow"] + p["all_red"] + p["startup_lost"])
        Yc = min(Y, 0.9)                     # nad 0.9 je krizovatka presycena
        C = (1.5 * L + 5.0) / (1.0 - Yc)
        C = min(max(C, p["cycle_min"]), p["cycle_max"])

        g_eff = C - L
        green = []
        for i, st in enumerate(self.stages):
            gi = g_eff * y[i] / Y if Y > 0 else g_eff / n
            gi += p["startup_lost"]
            g_min = p["min_green"]
            if st.crossings:
                g_min = max(g_min, p["ped_min_walk"] + self.ped_clearance(st.crossings))
            green.append(round(max(gi, g_min)))
        self.green = green
        self.y = [round(float(v), 3) for v in y]
        self.cycle = sum(green) + n * (p["yellow"] + p["all_red"])

    def decide(self, t):
        if self.green is None:
            return None
        g = self.green[self.cur]
        if self.ped_on:
            g -= self.ped_clearance(self.stages[self.cur].crossings)
        if self.elapsed >= g:
            return (self.cur + 1) % len(self.stages)
        return None

    def info(self):
        d = super().info()
        d["plan"] = {"cycle": self.cycle, "green": self.green}
        return d
