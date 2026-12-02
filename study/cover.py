"""Draw the Kaggle gallery cover from the measured bounds of the local IFC fixture."""

from itertools import product
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon

from ifc_source import describe


def render():
    root = Path(__file__).resolve().parents[1]
    model = describe(str(root / "tests" / "placed-wall.ifc"), "W01", 1, True)
    wall = model["products"][0]
    dx, dy, dz = [b - a for a, b in zip(wall["min_m"], wall["max_m"], strict=True)]
    paper, ink, rule, amber = "#10262d", "#f4f3e9", "#8fb8b4", "#ffba6b"
    fig = plt.figure(figsize=(12, 6), facecolor=paper)
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, 12), ylim=(0, 6), aspect="equal")
    ax.set_axis_off()

    def project(x, y, z):
        return 8.95 + 1.15 * (x - y), 1.53 + 0.43 * (x + y) + z

    for n in range(-2, 5):
        for line in ((project(n, -1, 0), project(n, 3, 0)),
                     (project(-1, n, 0), project(3, n, 0))):
            ax.plot(*zip(*line), lw=0.55, color="#244249", clip_on=True)

    corners = {p: project(p[0] * dx, p[1] * dy, p[2] * dz) for p in product((0, 1), repeat=3)}
    for face, fill in (
        ([(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)], "#36545b"),
        ([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)], "#497779"),
        ([(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)], "#8bb2ac"),
    ):
        ax.add_patch(Polygon([corners[i] for i in face], closed=True, facecolor=fill,
                             edgecolor="#cee2d8", linewidth=1.05, zorder=3))

    x, y = corners[1, 0, 0]
    top = y + dz
    ax.plot([x + .10, x + .54], [y, y], color=rule, lw=.8)
    ax.plot([x + .10, x + .54], [top, top], color=rule, lw=.8)
    ax.annotate("", (x + .42, top), (x + .42, y),
                arrowprops={"arrowstyle": "<->", "color": amber, "lw": 1.2, "shrinkA": 0, "shrinkB": 0})
    ax.text(x + .57, y + dz / 2, f"{dz:.2f} m", va="center", color=amber, size=15)

    # Leave the title area clear of the projection grid.
    ax.add_patch(plt.Rectangle((0, 0), 6.25, 6, color=paper, zorder=4))
    ax.text(.72, 3.11, "VoDich", color=ink, size=64, weight="bold", zorder=5)
    ax.text(.77, 2.12, "An agent harness for\nPhysical-Engineering’s Last Exam",
            linespacing=1.45, color=ink, size=17, va="center", zorder=5)
    ax.text(.77, .49, "Local IFC test model", color=rule, size=12, zorder=5)
    ax.text(11.31, .49, f"{model['schema']}   /   {wall['tag']}", color=ink, size=12,
            ha="right", bbox={"facecolor": paper, "edgecolor": "none", "pad": 3})
    output = root / "study" / "media" / "cover.png"
    fig.savefig(output, dpi=160, facecolor=paper)
    plt.close(fig)


if __name__ == "__main__":
    render()
