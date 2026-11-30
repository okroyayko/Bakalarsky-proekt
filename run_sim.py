"""
Jeden beh simulacie z prikazoveho riadku.

  python run_sim.py --controller adaptive --level 1.5
  python run_sim.py --controller fixed --level stredna --gui      (otvori sumo-gui)
"""
import argparse
import json

from sim.config import load_config
from sim.simulation import Simulation


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--controller", choices=["fixed", "actuated", "adaptive"], default="adaptive")
    ap.add_argument("--level", default="stredna", help="nazov urovne alebo cislo (nasobok intenzity)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--duration", type=int, default=None)
    ap.add_argument("--gui", action="store_true")
    ap.add_argument("--config", default=None)
    a = ap.parse_args()

    cfg = load_config(a.config)
    levels = cfg["demand"]["levels"]
    level = levels[a.level] if a.level in levels else float(a.level)
    sim = Simulation(cfg, a.controller, level=level, seed=a.seed, gui=a.gui, duration=a.duration)
    print(f"algoritmus={a.controller}, uroven={level}, seed={a.seed}")
    print(sim.inter.summary())
    res = sim.run(verbose=True)
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
