"""
Grafy z results/summary.csv -> results/*.png

  python experiments/plot_results.py
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "results")

CTRL = ["fixed", "actuated", "adaptive"]
CTRL_LABEL = {"fixed": "Pevný cyklus", "actuated": "Reaktívny", "adaptive": "Adaptívny"}
COLOR = {"fixed": "#257de0", "actuated": "#f47230", "adaptive": "#00b894"}
LEVEL_LABEL = {"nizka": "Nízka", "stredna": "Stredná", "vysoka": "Vysoká", "extremna": "Extrémna"}
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({
    "font.size": 10.5, "axes.edgecolor": GRID, "axes.labelcolor": INK2,
    "xtick.color": INK2, "ytick.color": INK2, "axes.titlecolor": INK,
    "axes.spines.top": False, "axes.spines.right": False,
})


def panels(df, metric, title, ylabel, fname, fmt="{:.0f}", ref=None, ref_label=None, note=""):
    levels = list(dict.fromkeys(df["level_name"]))
    fig, axes = plt.subplots(1, len(levels), figsize=(3.1 * len(levels), 3.6))
    if len(levels) == 1:
        axes = [axes]
    for ax, lv in zip(axes, levels):
        d = df[df["level_name"] == lv].set_index("controller").reindex(CTRL)
        xs = range(len(CTRL))
        vals = d[metric].values
        errs = d[metric + "_std"].values
        ax.bar(xs, vals, width=0.62, color=[COLOR[c] for c in CTRL], edgecolor="white", linewidth=2,
               yerr=errs, error_kw={"ecolor": INK2, "elinewidth": 1, "capsize": 3}, zorder=3)
        top = max(v + e for v, e in zip(vals, errs))
        extra = ""
        if ref is not None:
            rv = d[ref].iloc[0]
            ax.axhline(rv, color=INK2, linestyle="--", linewidth=1, zorder=4)
            extra = f"\n{ref_label} {rv:.0f}"
            top = max(top, rv)
        for x, v, e in zip(xs, vals, errs):
            ax.text(x, v + e + top * 0.02, fmt.format(v), ha="center", va="bottom", color=INK, fontsize=9.5, zorder=5,
                    bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.0})
        ax.set_ylim(0, top * 1.18)
        ax.set_xticks(list(xs))
        ax.set_xticklabels([CTRL_LABEL[c] for c in CTRL], fontsize=9)
        lvl = d["level"].iloc[0]
        ax.set_title(f"{LEVEL_LABEL.get(lv, lv)} doprava ({lvl:g}×){extra}", fontsize=10.5)
        ax.grid(axis="y", color=GRID, zorder=0)
    axes[0].set_ylabel(ylabel)
    fig.suptitle(title, x=0.01, ha="left", fontsize=12.5, color=INK, fontweight="bold")
    handles = [plt.Rectangle((0, 0), 1, 1, color=COLOR[c]) for c in CTRL]
    fig.legend(handles, [CTRL_LABEL[c] for c in CTRL], loc="upper right", ncol=3, frameon=False, fontsize=9.5)
    fig.text(0.01, 0.005, "Priemer z 5 behov (seedov), chybové úsečky = smerodajná odchýlka. Každý panel má vlastnú mierku." + note,
             color=INK2, fontsize=8.5)
    fig.tight_layout(rect=(0, 0.03, 1, 0.93))
    fig.savefig(os.path.join(RES, fname), dpi=150, facecolor="white")
    plt.close(fig)


def improvement(df, fname):
    levels = list(dict.fromkeys(df["level_name"]))
    fig, ax = plt.subplots(figsize=(7.5, 3.8))
    w = 0.34
    adaptive_vals = []
    for k, c in enumerate(["actuated", "adaptive"]):
        vals = []
        for lv in levels:
            d = df[df["level_name"] == lv].set_index("controller")
            base = d.loc["fixed", "avg_wait_veh"]
            vals.append(100.0 * (base - d.loc[c, "avg_wait_veh"]) / base)
        if c == "adaptive":
            adaptive_vals = vals
        xs = [i + (k - 0.5) * w for i in range(len(levels))]
        ax.bar(xs, vals, width=w, color=COLOR[c], edgecolor="white", linewidth=2, label=CTRL_LABEL[c], zorder=3)
        for x, v in zip(xs, vals):
            ax.text(x, v + 1.2, f"{v:.0f} %", ha="center", va="bottom", fontsize=9.5, color=INK)
    ax.set_xticks(range(len(levels)))
    ax.set_xticklabels([f"{LEVEL_LABEL.get(lv, lv)} ({df[df.level_name == lv].level.iloc[0]:g}×)" for lv in levels])
    ax.set_ylabel("skrátenie čakania oproti pevnému cyklu [%]")
    ax.set_ylim(0, 100)
    ax.grid(axis="y", color=GRID, zorder=0)
    ax.legend(frameon=False, loc="upper left")
    lo, hi = min(adaptive_vals), max(adaptive_vals)
    ax.set_title(f"Adaptívny algoritmus skracuje čakanie vozidiel o {lo:.0f}–{hi:.0f} % oproti pevnému cyklu",
                 loc="left", fontsize=11.5, fontweight="bold", color=INK)
    fig.tight_layout()
    fig.savefig(os.path.join(RES, fname), dpi=150, facecolor="white")
    plt.close(fig)
    return vals


def markdown_table(df):
    lines = ["| Úroveň | Algoritmus | Čakanie vozidiel [s] | Čakanie chodcov [s] | Priepustnosť [voz/h] | Dopyt [voz/h] | Max. kolóna [voz] | Max. kolóna [m] |",
             "|---|---|---|---|---|---|---|---|"]
    for _, r in df.iterrows():
        lines.append(f"| {LEVEL_LABEL.get(r.level_name, r.level_name)} ({r.level:g}×) | {CTRL_LABEL[r.controller]} | "
                     f"{r.avg_wait_veh:.1f} ± {r.avg_wait_veh_std:.1f} | {r.avg_wait_ped:.1f} ± {r.avg_wait_ped_std:.1f} | "
                     f"{r.throughput_veh_h:.0f} | {r.demand_veh_h:.0f} | {r.max_queue_veh:.1f} | {r.max_queue_m:.0f} |")
    with open(os.path.join(RES, "tabulka.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    df = pd.read_csv(os.path.join(RES, "summary.csv"))
    panels(df, "avg_wait_veh", "Priemerný čas čakania vozidla", "s / vozidlo", "graf_1_cakanie_vozidiel.png", "{:.1f}")
    panels(df, "throughput_veh_h", "Priepustnosť križovatky", "vozidiel / h", "graf_2_priepustnost.png",
           ref="demand_veh_h", ref_label="dopyt [voz/h]:", note=" Čiarkovaná čiara = dopyt (vygenerované vozidlá).")
    panels(df, "max_queue_veh", "Maximálna dĺžka kolóny na jednom ramene", "vozidiel", "graf_3_max_kolona.png")
    panels(df, "avg_wait_ped", "Priemerný čas čakania chodca", "s / chodec", "graf_4_cakanie_chodcov.png", "{:.1f}")
    improvement(df, "graf_5_zlepsenie.png")
    markdown_table(df)
    print("grafy ulozene v", RES)


if __name__ == "__main__":
    main()
