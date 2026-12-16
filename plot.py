"""
plot.py — one PNG per demo step: floor plan, diff highlight, validator failures, walkable areas.

Terminal side only (matplotlib). Style is deliberately plain here; the unified visual layer
(plot_style.py, fixed body colours, shape-coded diffs, hero/contact sheet) comes later and will
import these helpers rather than rewrite them.

Everything is labelled in English: Chinese glyphs are missing from the default matplotlib fonts.
x is drawn left to right (depth from the door wall), y bottom to top. All frames use the same limits
so steps can be compared side by side.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                  # noqa: E402
from matplotlib.patches import Polygon, Rectangle                # noqa: E402

from spatial import registry, scene, walk                        # noqa: E402

BODY_COLORS = {"adult": "#0072B2", "child": "#009E73", "cat": "#D55E00"}
INK = "#2F3438"
GREY = "#6B7379"
LIGHT = "#E9ECEF"
BG = "#FCFCFB"
LIMITS = ((-10, 490), (-10, 430))


def _frame(ax):
    ax.set_xlim(*LIMITS[0])
    ax.set_ylim(*LIMITS[1])
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_facecolor(BG)


def _poly(ax, pts, **kw):
    kw.setdefault("closed", True)
    ax.add_patch(Polygon(pts, **kw))


def _walls(ax, room):
    X, Y = room["x"], room["y"]
    d0, d1 = room["doorway"]["y"]
    kw = dict(color=INK, linewidth=2.0, solid_capstyle="butt", zorder=5)
    ax.plot([X, X], [0, Y], **kw)                 # back wall
    ax.plot([0, X], [0, 0], **kw)                 # left wall
    ax.plot([0, X], [Y, Y], **kw)                 # right wall
    ax.plot([0, 0], [0, d0], **kw)                # front wall, below the door
    ax.plot([0, 0], [d1, Y], **kw)                # front wall, above the door
    ax.text(-16, (d0 + d1) / 2, "door", rotation=90, ha="center", va="center",
            fontsize=6, color=GREY)


def _label(ax, pts, text, dx=0.0, dy=0.0, size=6.2, color=INK):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    ax.text(sum(xs) / len(xs) + dx, sum(ys) / len(ys) + dy, text,
            ha="center", va="center", fontsize=size, color=color, zorder=7)


def _draw_object(ax, spec, o, changed=False, dashed=False, ghost=False, label=True):
    pts = scene.outline(spec, o)
    if ghost:
        _poly(ax, pts, facecolor="#D8DBDE", edgecolor=GREY, linewidth=1.0,
              linestyle=(0, (1, 1)), hatch="///", zorder=2)
    elif o["type"] == "item":
        _poly(ax, pts, facecolor="#C8CED4", edgecolor=GREY, linewidth=0.9, zorder=3)
    else:
        _poly(ax, pts, facecolor="#F2F4F6" if not changed else "#DDEBF3",
              edgecolor=INK if changed else "#7C868D", linewidth=1.2,
              linestyle="--" if dashed else "-", zorder=2)
    if label and o["type"] != "item" and not ghost:
        _label(ax, pts, o["id"], size=6.2, color=GREY if not changed else INK)


def _error_point(e):
    for k in ("pinch", "where", "at"):
        v = e.get(k)
        if isinstance(v, (list, tuple)) and len(v) == 2:
            return v
    r = e.get("rect")
    if isinstance(r, (list, tuple)) and len(r) == 4:
        return [(r[0] + r[1]) / 2, (r[2] + r[3]) / 2]
    return None


def _failure(ax, e):
    p = _error_point(e)
    if p is None:
        return
    ax.scatter([p[0]], [p[1]], marker="x", s=90, linewidths=2.0, color="#B00020", zorder=9)
    body = (" " + e["body"]) if e.get("body") else ""
    ax.annotate(f"{e.get('rule', '?')}{body}", p, xytext=(5, 5), textcoords="offset points",
                fontsize=6.0, color="#B00020", zorder=9)


def _diff_maps(diffs):
    """id -> how it changed, for the objects that changed; removed ones keep their 'before' copy."""
    out = {}
    for d in diffs or ():
        for c in d.get("changes", []):
            b, a = c.get("before"), c.get("after")
            if b is None and a is not None:
                out[c["id"]] = ("add", None, a)
            elif a is None and b is not None:
                out[c["id"]] = ("remove", b, None)
            elif b is not None and a is not None:
                out[c["id"]] = ("change", b, a)
    return out


def _reach(spec, body_name, sidestep=False):
    body = walk.BODIES.get(body_name)
    if body is None:
        return None
    free, xs, ys = walk.grid(spec, body, sidestep=sidestep)
    return walk.reachable(free), xs, ys


def draw(path, spec, diffs=(), errors=(), targets=(), title="", note="", dpi=150):
    """Write one figure: layout (+diff, failures) and one panel of reachable floor per body."""
    bodies = []
    for t in targets:
        if t.get("body") not in bodies and t.get("body") in walk.BODIES:
            bodies.append(t["body"])
    changes = _diff_maps(diffs)

    fig, axes = plt.subplots(1, 1 + len(bodies), figsize=(5.4 * (1 + len(bodies)), 4.9),
                             constrained_layout=True)
    if not isinstance(axes, (list, tuple)) and hasattr(axes, "__len__") is False:
        axes = [axes]
    elif hasattr(axes, "ravel"):
        axes = list(axes.ravel())
    main = axes[0]
    fig.patch.set_facecolor(BG)
    fig.suptitle(title or "Room Spec step", fontsize=11, color=INK)

    # ---- main panel: layout + diff + validator failures
    _frame(main)
    _walls(main, spec["room"])
    for o in spec["objects"]:
        kind = changes.get(o["id"], ("none", None, None))[0]
        _draw_object(main, spec, o, changed=(kind == "change"), dashed=(kind == "add"))
    for oid, (kind, before, after) in changes.items():
        if kind == "remove":
            _draw_object(main, spec, before, ghost=True, label=False)
            _label(main, scene.outline(spec, before), oid, size=5.8, color=GREY)
    for e in errors or ():
        _failure(main, e)
    for t in targets:
        if "at" in t:
            main.scatter([t["at"][0]], [t["at"][1]], marker="o", s=26, facecolors="none",
                         edgecolors=INK, linewidths=1.0, zorder=8)
    head = "layout"
    if changes:
        n_add = sum(1 for v in changes.values() if v[0] == "add")
        n_rm = sum(1 for v in changes.values() if v[0] == "remove")
        head += f"  +{n_add} -{n_rm}"
    if errors:
        head += f"  {len(errors)} failure(s)"
    main.set_title(head, fontsize=8.5, color=GREY)

    # ---- one walkable-area panel per body
    for ax, name in zip(axes[1:], bodies):
        _frame(ax)
        for o in spec["objects"]:
            _draw_object(ax, spec, o, label=False)
        _walls(ax, spec["room"])
        got = _reach(spec, name, sidestep=(name == "adult"))
        if got is None:
            ax.set_title(name, fontsize=8.5, color=GREY)
            continue
        seen, xs, ys = got
        n = 0
        for i in range(len(xs)):
            for j in range(len(ys)):
                if seen[i][j]:
                    n += 1
                    ax.add_patch(Rectangle((xs[i] - 2.5, ys[j] - 2.5), 5, 5, facecolor=BODY_COLORS[name],
                                           edgecolor="none", alpha=0.22, zorder=1))
        for t in targets:
            if t.get("body") != name:
                continue
            if "object" in t:
                try:
                    pts = scene.outline(spec, scene.find(spec, t["object"]))
                    p = [(sum(q[0] for q in pts) / len(pts)), (sum(q[1] for q in pts) / len(pts))]
                except KeyError:
                    p = None
            else:
                p = t.get("at")
            if p:
                ax.scatter([p[0]], [p[1]], marker="o", s=40, facecolors="none",
                           edgecolors=BODY_COLORS[name], linewidths=1.4, zorder=8)
        ax.set_title(f"{name}  reachable {n}", fontsize=8.5, color=BODY_COLORS[name])

    if note:
        fig.text(0.01, 0.005, note, fontsize=7, color=GREY)
    fig.savefig(path, dpi=dpi, facecolor=BG)
    plt.close(fig)
    return path
