"""
2) Reaktivny semafor s detektormi pritomnosti.

- kazda faza ma minimalnu zelenu (min_green) a maximalnu (max_green),
- zelena sa predlzuje, kym slucka E1 vidi vozidla s medzerou < gap sekund,
- ked medzera narastie (gap-out) alebo dosiahne max_green (max-out), prejde sa
  na dalsiu fazu v poradi, ktora ma "vyzvu" (stojace auto alebo chodca),
- fazy bez dopytu sa preskakuju, chodci dostanu zelenu len po stlaceni tlacidla.
"""
from .base import BaseController


class ActuatedController(BaseController):
    name = "actuated"
    label = "Reaktívny (detektory)"

    def setup(self):
        self.calls = None
        super().setup()
        self.calls = [False] * len(self.stages)

    def ped_request(self, i):
        return self.stage_peds(i) > 0

    def on_green_start(self, i, t):
        if self.calls is not None:
            self.calls[i] = False

    def _update_calls(self):
        for i, st in enumerate(self.stages):
            if i == self.cur or self.calls[i]:
                continue
            if any(self.halting(ln) > 0 or self.since_detection(ln) < self.dt for ln in st.lanes):
                self.calls[i] = True
            elif self.stage_peds(i) > 0:
                self.calls[i] = True

    def decide(self, t):
        self._update_calls()
        if self.elapsed < self.min_green(self.cur, self.ped_on):
            return None
        n = len(self.stages)
        waiting = [(self.cur + k) % n for k in range(1, n) if self.calls[(self.cur + k) % n]]
        if not waiting:
            return None                      # nikto necaka -> zelena zostava
        if self.elapsed >= self.p["max_green"]:
            return waiting[0]                # max-out
        lanes = self.stages[self.cur].lanes
        gap_out = all(self.since_detection(ln) > self.p["gap"] for ln in lanes)
        if gap_out:
            return waiting[0]
        return None
