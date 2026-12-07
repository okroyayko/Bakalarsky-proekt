"""Fixed signal timing taken from the SUMO program exported by the map editor."""
from .base import BaseController


class ManualPlanController(BaseController):
    name = "manual"
    label = "Vlastný pevný plán"
    ped_always = True

    def decide(self, t):
        stage = self.stages[self.cur]
        green = max(stage.duration, self.p["min_green"])
        if stage.crossings:
            green = max(green, self.p["ped_min_walk"] + self.ped_clearance(stage.crossings))
        if self.ped_on:
            green -= self.ped_clearance(stage.crossings)
        if self.elapsed >= green:
            return (self.cur + 1) % len(self.stages)
        return None

    def info(self):
        data = super().info()
        data["plan"] = {
            "cycle": round(sum(max(stage.duration, self.p["min_green"]) for stage in self.stages), 1),
            "green": [round(max(stage.duration, self.p["min_green"]), 1) for stage in self.stages],
            "source": "map",
        }
        return data
