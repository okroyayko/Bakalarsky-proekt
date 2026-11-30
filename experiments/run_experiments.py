"""
Davkove experimenty: kazdy algoritmus x kazda uroven dopravy x niekolko seedov.

  python experiments/run_experiments.py                  (vsetko, 5 seedov)
  python experiments/run_experiments.py --seeds 3 --jobs 4
  python experiments/run_experiments.py --levels stredna vysoka --controllers fixed adaptive

Vysledky: results/experiments.csv (jeden riadok = jeden beh)
          results/summary.csv     (priemer a smerodajna odchylka)
"""
import argparse
import csv
import os
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("USE_LIBSUMO", "1")       # rychlejsie, bez GUI

METRICS = ["avg_wait_veh", "avg_wait_ped", "throughput_veh_h", "throughput_ped_h",
           "max_queue_veh", "max_queue_m", "avg_queue_veh", "demand_veh_h", "unfinished_veh", "switches"]


def one_run(args):
    controller, level_name, level, seed, config = args
    from sim.config import load_config
    from sim.simulation import Simulation
    cfg = load_config(config)
    t0 = time.time()
    res = Simulation(cfg, controller, level=level, seed=seed).run()
    res["level_name"] = level_name
    res["runtime_s"] = round(time.time() - t0, 1)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--levels", nargs="*", default=None)
    ap.add_argument("--controllers", nargs="*", default=["fixed", "actuated", "adaptive"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--out", default=os.path.join(ROOT, "results"))
    a = ap.parse_args()

    from sim.config import load_config
    cfg = load_config(a.config)
    levels = cfg["demand"]["levels"]
    level_names = a.levels or list(levels)
    tasks = [(c, ln, levels[ln], s, a.config)
             for ln in level_names for c in a.controllers for s in range(1, a.seeds + 1)]
    print(f"{len(tasks)} behov, {a.jobs} paralelne")

    rows = []
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        futs = {ex.submit(one_run, t): t for t in tasks}
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            rows.append(r)
            print(f"[{i:3d}/{len(tasks)}] {r['controller']:9s} {r['level_name']:9s} seed={r['seed']}  "
                  f"cakanie={r['avg_wait_veh']:7.1f}s  priepustnost={r['throughput_veh_h']:6.0f}/h  "
                  f"max_kolona={r['max_queue_veh']:4d}  ({r['runtime_s']}s)")

    os.makedirs(a.out, exist_ok=True)
    order = {c: i for i, c in enumerate(a.controllers)}
    lorder = {n: i for i, n in enumerate(level_names)}
    rows.sort(key=lambda r: (lorder[r["level_name"]], order[r["controller"]], r["seed"]))
    with open(os.path.join(a.out, "experiments.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["controller", "level_name", "level", "seed"] + METRICS)
        for r in rows:
            w.writerow([r["controller"], r["level_name"], r["level"], r["seed"]] + [r[m] for m in METRICS])

    with open(os.path.join(a.out, "summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        head = ["controller", "level_name", "level", "runs"]
        for m in METRICS:
            head += [m, m + "_std"]
        w.writerow(head)
        for ln in level_names:
            for c in a.controllers:
                rs = [r for r in rows if r["controller"] == c and r["level_name"] == ln]
                line = [c, ln, levels[ln], len(rs)]
                for m in METRICS:
                    vals = [float(r[m]) for r in rs]
                    line += [round(statistics.fmean(vals), 2), round(statistics.stdev(vals), 2) if len(vals) > 1 else 0.0]
                w.writerow(line)
    print("ulozene do", a.out)


if __name__ == "__main__":
    main()
