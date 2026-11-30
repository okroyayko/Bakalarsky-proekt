"""
3) Adaptivny algoritmus podla dlzky kolony.

Senzory: E2 (100 m pred stopcarou) meria, kolko vozidiel stoji v kazdom pruhu,
         E1s (na stopciare) meria, ci vozidla z kolony skutocne odchadzaju.

a) Na zaciatku zelenej sa naplanuje jej dlzka podla najdlhsej kolony fazy:
       g = rozjazd + headway * kolona_max        (obmedzene min_green .. max_green)
b) Po uplynuti planu sa kazdy krok kontroluje:
       - cez stopciaru uz 3 s neprislo ziadne vozidlo
         (kolona sa vyprazdnila alebo je zablokovana)     -> prepni
       - ina faza ma vyrazne vacsiu kolonu (hysterezia)   -> prepni
       - inak zelenu predlzuj (najviac do max_green)
c) Dalsia faza sa vyberie podla skore, nie v pevnom poradi:
       skore = stojace vozidla + w_ped * cakajuci chodci + w_wait * cas od poslednej zelenej
   Faza, ktora caka dlhsie ako max_red, ma prednost (ochrana proti "vyhladovaniu").
"""
from .base import BaseController


class AdaptiveController(BaseController):
    name = "adaptive"
    label = "Adaptívny (dĺžka kolóny)"

    def setup(self):
        self.plan = 0.0
        super().setup()

    def ped_request(self, i):
        return self.stage_peds(i) > 0

    def queue(self, i):
        """stojace vozidla vo vsetkych pruhoch fazy i"""
        return sum(self.halting(ln) for ln in self.stages[i].lanes)

    def demand_of(self, i):
        return self.queue(i) + self.p["w_ped"] * self.stage_peds(i)

    def score(self, i, t):
        d = self.demand_of(i)
        if d <= 0:
            return 0.0
        return d + self.p["w_wait"] * (t - self.stages[i].last_end)

    def on_green_start(self, i, t):
        qmax = max((self.halting(ln) for ln in self.stages[i].lanes), default=0)
        g = self.p["startup_lost"] + self.p["headway"] * qmax
        self.plan = min(max(g, self.min_green(i, self.ped_on)), self.p["max_green"])

    def decide(self, t):
        if self.elapsed < self.min_green(self.cur, self.ped_on):
            return None
        scores = {i: self.score(i, t) for i in range(len(self.stages)) if i != self.cur}
        if not scores:
            return None
        best = max(scores, key=scores.get)
        if scores[best] <= 0:
            return None                      # nikde inde nikto necaka -> zelena zostava

        starving = [i for i, sc in scores.items()
                    if sc > 0 and t - self.stages[i].last_end >= self.p["max_red"]]
        if starving:
            return max(starving, key=lambda i: t - self.stages[i].last_end)
        if self.elapsed >= self.p["max_green"]:
            return best
        if self.elapsed < self.plan:
            return None

        lanes = self.stages[self.cur].lanes
        discharging = any(self.since_discharge(ln) < self.p["gap"] for ln in lanes)
        if not discharging:
            return best                      # kolona vyprazdnena alebo zablokovana
        if self.demand_of(self.cur) * self.p["hysteresis"] < scores[best]:
            return best                      # inde stoji ovela viac vozidiel
        return None

    def info(self):
        d = super().info()
        d["plan"] = {"green_planned": round(self.plan, 1)}
        return d
