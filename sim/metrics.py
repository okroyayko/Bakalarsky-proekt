"""
Zber metrik pocas simulacie.

- priemerny cas cakania vozidla = sekundy so speed < 0.1 m/s v sieti
  + cas, kym sa vozidlo kvoli kolone nemohlo vlozit do siete
- priemerny cas cakania chodca  = sekundy, ked chodec stoji (najma pred priechodom)
- priepustnost = pocet vozidiel, ktore presli stop-ciarou za hodinu
- max. dlzka kolony = najviac stojacich vozidiel na jednom prijazde
  (+ vozidla cakajuce na vlozenie, t.j. kolona za hranicou mapy)

Merame len v meracom okne [warmup, warmup + duration]; vozidla vygenerovane
v okne sa sleduju az do opustenia siete.
"""
from collections import deque
import statistics

from .sumo_api import tc

STOP_SPEED = 0.1
VEH_SPACE = {"osobne": 7.0, "nakladne": 11.5, "autobus": 14.5}   # dlzka + medzera [m]
SERIES_WINDOW = 600.0
SERIES_INTERVAL = 10.0


class Metrics:
    def __init__(self, inter, demand, warmup, gen_end, step_length):
        self.demand = demand
        self.warmup = warmup
        self.gen_end = gen_end
        self.dt = step_length
        self.appr_of_edge = {}
        for a in inter.approaches:
            for e in a.chain:
                self.appr_of_edge[e] = a.name
        self.stopline_edge = {a.edge: a.name for a in inter.approaches}
        self.approaches = [a.name for a in inter.approaches]

        self.veh_wait = {}
        self.veh_delay = {}         # cakanie na vlozenie do siete
        self.departed = set()
        self.prev_road = {}
        self.ped_wait = {}
        self.ped_start = {}

        self.done_veh = []          # (rameno, cakanie)
        self.recent_veh_wait = deque()  # (čas dokončenia, čakanie), posledných 10 minút
        self.done_ped = []
        self.passed = 0
        self.passed_by = {a: 0 for a in self.approaches}
        self.ped_passed = 0
        self.max_q = 0
        self.max_q_m = 0.0
        self.max_q_by = {a: 0 for a in self.approaches}
        self.q_sum = 0.0
        self.q_n = 0
        self.queue_now = {a: 0 for a in self.approaches}
        self.queue_m_now = {a: 0.0 for a in self.approaches}
        self.teleports = 0
        self.pending_now = 0
        self.series = deque(maxlen=60)  # posledných 10 minút, bez rastúcej spotreby RAM
        self.next_series_at = float(warmup) + SERIES_INTERVAL

    def in_window(self, t):
        return self.warmup <= t < self.gen_end

    def on_departed(self, vid, t):
        t_add = self.demand.vehicle_info.get(vid, (t, None))[0]
        self.veh_delay[vid] = max(0.0, t - t_add - self.dt)
        self.veh_wait[vid] = 0.0
        self.departed.add(vid)

    def on_person_departed(self, pid, t):
        self.ped_wait[pid] = 0.0
        self.ped_start[pid] = t

    def step(self, t, veh, per, arrived, arrived_p, pending, teleports=0):
        self.t = t
        win = self.in_window(t)
        self.teleports += teleports
        q = {a: 0 for a in self.approaches}
        qm = {a: 0.0 for a in self.approaches}

        for vid, d in veh.items():
            road = d[tc.VAR_ROAD_ID]
            if d[tc.VAR_SPEED] < STOP_SPEED:
                self.veh_wait[vid] = self.veh_wait.get(vid, 0.0) + self.dt
                a = self.appr_of_edge.get(road)
                if a:
                    q[a] += 1
                    qm[a] += VEH_SPACE.get(d[tc.VAR_TYPE], 7.0)
            prev = self.prev_road.get(vid)
            if prev in self.stopline_edge and road != prev:
                if win:
                    self.passed += 1
                    self.passed_by[self.stopline_edge[prev]] += 1
            self.prev_road[vid] = road

        for vid in pending:
            a = self.demand.vehicle_info.get(vid, (0, None))[1]
            if a in q:
                q[a] += 1
                qm[a] += 7.0

        for pid, d in per.items():
            if d[tc.VAR_SPEED] < STOP_SPEED:
                self.ped_wait[pid] = self.ped_wait.get(pid, 0.0) + self.dt

        for vid in arrived:
            t_add, a = self.demand.vehicle_info.get(vid, (-1, None))
            if self.in_window(t_add):
                wait = self.veh_wait.get(vid, 0.0) + self.veh_delay.get(vid, 0.0)
                self.done_veh.append((a, wait))
                self.recent_veh_wait.append((t, wait))
            for dct in (self.veh_wait, self.veh_delay, self.prev_road):
                dct.pop(vid, None)

        for pid in arrived_p:
            t0 = self.ped_start.get(pid, -1)
            if self.in_window(t0):
                self.done_ped.append(self.ped_wait.get(pid, 0.0))
                if win:
                    self.ped_passed += 1
            self.ped_wait.pop(pid, None)
            self.ped_start.pop(pid, None)

        self.queue_now, self.queue_m_now = q, qm
        self.pending_now = len(pending)
        if win:
            for a in self.approaches:
                self.max_q_by[a] = max(self.max_q_by[a], q[a])
            self.max_q = max(self.max_q, max(q.values(), default=0))
            self.max_q_m = max(self.max_q_m, max(qm.values(), default=0.0))
            self.q_sum += sum(q.values())
            self.q_n += 1
        if t >= self.next_series_at:
            while self.recent_veh_wait and self.recent_veh_wait[0][0] < t - SERIES_WINDOW:
                self.recent_veh_wait.popleft()
            self.series.append({
                "t": t,
                "queue": sum(q.values()),
                "avg_wait": round(statistics.fmean(wait for _finished, wait in self.recent_veh_wait), 2)
                if self.recent_veh_wait else 0.0,
            })
            self.next_series_at = t + SERIES_INTERVAL

    @staticmethod
    def avg(done):
        vals = [w for _, w in done] if done and isinstance(done[0], tuple) else done
        return round(statistics.fmean(vals), 2) if vals else 0.0

    def finish(self, t):
        """vozidla, ktore do konca nedorazili, zapocitame s doterajsim cakanim"""
        unfinished = 0
        for vid, w in list(self.veh_wait.items()):
            t_add, a = self.demand.vehicle_info.get(vid, (-1, None))
            if self.in_window(t_add):
                self.done_veh.append((a, w + self.veh_delay.get(vid, 0.0)))
                unfinished += 1
        for vid, (t_add, a) in self.demand.vehicle_info.items():
            if vid not in self.departed and self.in_window(t_add):
                self.done_veh.append((a, t - t_add))   # vobec sa nedostalo do siete
                unfinished += 1
        self.unfinished = unfinished

    def summary(self):
        hours = (self.gen_end - self.warmup) / 3600.0
        generated = sum(1 for t_add, _ in self.demand.vehicle_info.values() if self.in_window(t_add))
        by_appr = {}
        for a in self.approaches:
            w = [x for aa, x in self.done_veh if aa == a]
            by_appr[a] = {
                "avg_wait": round(statistics.fmean(w), 2) if w else 0.0,
                "passed_h": round(self.passed_by[a] / hours, 1),
                "max_queue": self.max_q_by[a],
            }
        return {
            "avg_wait_veh": self.avg(self.done_veh),
            "avg_wait_ped": self.avg(self.done_ped),
            "throughput_veh_h": round(self.passed / hours, 1),
            "throughput_ped_h": round(self.ped_passed / hours, 1),
            "demand_veh_h": round(generated / hours, 1),
            "max_queue_veh": self.max_q,
            "max_queue_m": round(self.max_q_m, 1),
            "avg_queue_veh": round(self.q_sum / self.q_n, 2) if self.q_n else 0.0,
            "unfinished_veh": getattr(self, "unfinished", 0),
            "teleports": self.teleports,
            "by_approach": by_appr,
        }

    def live(self):
        """priebezne hodnoty pre web"""
        hours = (min(self.gen_end, getattr(self, "t", 0.0)) - self.warmup) / 3600.0
        return {
            "avg_wait_veh": self.avg(self.done_veh),
            "avg_wait_ped": self.avg(self.done_ped),
            "passed": self.passed,
            "throughput_veh_h": round(self.passed / hours, 1) if hours > 0 else 0,
            "max_queue_veh": self.max_q,
            "max_queue_m": round(self.max_q_m, 1),
            "queue_now": self.queue_now,
            "queue_m_now": {a: round(v, 1) for a, v in self.queue_m_now.items()},
            "teleports": self.teleports,
        }
