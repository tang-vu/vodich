"""Render the architecture diagram and produce paired figures from official PLE results."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

INK, PAPER, BLUE, ORANGE = "#172d3a", "#f7f6f0", "#086d80", "#ab512a"


def architecture(out):
    fig, ax = plt.subplots(figsize=(13.6, 7.65))
    fig.patch.set_facecolor(PAPER)
    ax.set(xlim=(0, 100), ylim=(0, 100))
    ax.axis("off")
    ax.text(2, 91, "VoDich", color=INK, size=43, weight="bold")
    ax.text(
        2,
        84,
        "Evidence and verification in physical engineering tasks",
        color=INK,
        size=18,
    )

    def box(x, y, w, h, title, lines, accent):
        ax.add_patch(
            FancyBboxPatch(
                (x, y),
                w,
                h,
                boxstyle="round,pad=0.5,rounding_size=1.1",
                facecolor="white",
                edgecolor=accent,
                linewidth=1.5,
            )
        )
        ax.text(
            x + 1.4,
            y + h - 4,
            title,
            size=14.5,
            weight="bold",
            ha="left",
            va="top",
            color=accent,
        )
        ax.text(
            x + 1.4,
            y + h - 10,
            lines,
            size=11.5,
            va="top",
            ha="left",
            color=INK,
            linespacing=1.35,
        )

    def arrow(x1, y1, x2, y2):
        ax.annotate(
            "",
            (x2, y2),
            (x1, y1),
            arrowprops=dict(arrowstyle="-|>", lw=1.8, color=INK, mutation_scale=15),
        )

    box(
        2,
        48,
        24,
        25,
        "Task workspace",
        "Project files and drawings\nDeclared application tools",
        BLUE,
    )
    box(
        37,
        48,
        25,
        25,
        "Engineer",
        "Inspect source records\nCalculate and write outputs",
        BLUE,
    )
    box(
        73,
        48,
        25,
        25,
        "File checks",
        "Reopen declared paths\nCheck container formats",
        BLUE,
    )
    box(
        37,
        7,
        25,
        24,
        "Engineering review",
        "Fresh model context\nInspect governing evidence",
        ORANGE,
    )
    box(
        73,
        7,
        25,
        24,
        "Handoff",
        "Verified output locations\nResults and open issues",
        BLUE,
    )
    arrow(26.3, 60, 36.5, 60)
    arrow(62.5, 60, 72.4, 60)
    arrow(85, 47.5, 85, 31.5)
    ax.plot([77, 77, 62.6], [47.5, 37.5, 37.5], color=INK, lw=1.5)
    arrow(62.6, 37.5, 59, 31.6)
    ax.text(65, 40, "Complex work", size=10, color=INK)
    arrow(42, 31.5, 42, 47.5)
    ax.text(35, 39, "Repair", size=10, color=ORANGE)
    arrow(62.5, 19, 72.4, 19)
    ax.text(65, 21, "Pass", size=10, color=INK)
    fig.subplots_adjust(left=0.04, right=0.96, top=0.97, bottom=0.03)
    fig.savefig(out / "architecture.png", dpi=150)
    plt.close(fig)


def load_run(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    rows = report["tasks"]
    ids = {r["id"] for r in rows}
    if len(rows) != 29 or len(ids) != 29:
        raise ValueError(f"{path}: need 29 distinct dev tasks for a full-set figure")
    if any(not 0 <= r["score"] <= 1 for r in rows):
        raise ValueError(f"{path}: score outside the normalized range")
    return report, ids


def performance(runs, out, causes):
    """Use elapsed agent-minutes as the measured cost axis (no dollar-price assumptions)."""
    fig, ax = plt.subplots(figsize=(8.5, 4.8), layout="constrained")
    previous_ids = None
    for label, path in runs:
        run, ids = load_run(Path(path))
        if previous_ids is not None and ids != previous_ids:
            raise ValueError("the compared runs must use the same task IDs")
        previous_ids = ids
        rows = run["tasks"]
        if any(r["seconds"] is None for r in rows):
            raise ValueError(f"{label}: incomplete timing; repeat missing measurements")
        minutes = mean(r["seconds"] for r in rows) / 60
        score = mean(r["score"] for r in rows)
        point = ax.scatter(
            minutes, score, s=80, label=f"{label}  ·  {score:.3f} at {minutes:.1f} min"
        )
        ax.axhline(score, xmax=0.06, color=point.get_facecolor()[0], alpha=0.4)
    ax.set(
        xlabel="Mean agent runtime per task (minutes)",
        ylabel="Mean dev score",
        ylim=(0, 1),
        title="Dev score against runtime across the same 29 tasks",
    )
    ax.grid(alpha=0.2)
    ax.legend(fontsize=9, loc="best")
    fig.savefig(out / "score-vs-cost.png", dpi=170)
    plt.close(fig)

    # Attribute each shortfall to one primary cause from a human-reviewed trace.
    # This preserves the denominator when multiple symptoms occur in one task.
    run, _ = load_run(Path(runs[-1][1]))
    counts = Counter()
    for row in run["tasks"]:
        if not row["measured"]:
            category = "Unmeasured"
        elif row["score"] >= 0.999999:
            category = "Full credit"
        else:
            record = causes.get(row["id"], {})
            category = record.get("cause")
            if not category or not record.get("evidence"):
                raise ValueError(
                    f"{row['id']}: supply a primary cause and evidence from the dev run"
                )
        counts[category] += 1
    fig, ax = plt.subplots(
        figsize=(9, max(4, len(counts) * 0.48)), layout="constrained"
    )
    labels = sorted(counts, key=counts.get)
    bars = ax.barh(
        labels,
        [counts[label] for label in labels],
        color=[BLUE if label == "Full credit" else ORANGE for label in labels],
    )
    ax.bar_label(bars, padding=4)
    ax.set(xlabel="Tasks", xlim=(0, 30), title=f"Dev-set outcomes  |  {runs[-1][0]}")
    fig.savefig(out / "failure-breakdown.png", dpi=170)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--run", action="append", nargs=2, metavar=("LABEL", "RESULTS_JSON")
    )
    parser.add_argument(
        "--causes",
        type=Path,
        help="JSON by task ID with cause and evidence for each score shortfall.",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    architecture(args.out)
    if args.run:
        if not args.causes:
            parser.error("--run requires --causes for the candidate failure breakdown")
        performance(
            args.run, args.out, json.loads(args.causes.read_text(encoding="utf-8"))
        )
