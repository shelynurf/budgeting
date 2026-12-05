"""Chart data and geometry (pure): budget vs actual per category, rendered as inline SVG."""

LABEL_CHARS = 11


def category_points(summary):
    """Top-level categories of one period summary that have a budget or spending, in tree (name) order.

    Each point: label (shortened for the axis), name, budget (None if no budget), actual, over.
    """
    points = []
    for r in summary["rows"]:
        if r["depth"] != 0 or not (r["budget"] or r["spent"]):
            continue
        name = r["name"]
        label = name if len(name) <= LABEL_CHARS else name[:LABEL_CHARS - 1].rstrip() + "…"
        points.append({"label": label, "name": name, "category_id": r["category_id"], "budget": r["budget"],
                       "actual": r["spent"], "over": bool(r["budget"]) and r["spent"] > r["budget"]})
    return points


def nice_ticks(max_value, count=4):
    """Round axis ticks from 0 that cover max_value, e.g. 0, 500k, 1M, 1.5M, 2M (in cents)."""
    if max_value <= 0:
        return [0, 100_000_00]
    raw = max_value / count
    magnitude = 10 ** (len(str(int(raw))) - 1)
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    step = int(step)
    ticks = list(range(0, int(max_value) + step, step))
    return ticks if ticks[-1] >= max_value else ticks + [ticks[-1] + step]


def bar_path(x, y, w, h, r=4):
    """A bar anchored to the baseline with rounded top corners (SVG path data)."""
    r = min(r, h, w / 2)
    return (f"M{x} {y + h} V{y + r} Q{x} {y} {x + r} {y} H{x + w - r} "
            f"Q{x + w} {y} {x + w} {y + r} V{y + h} Z")


def bar_chart(points, width=640, height=240, pad_left=64, pad_right=16, pad_top=28, pad_bottom=32, gap=2):
    """Grouped bars per point: budget (left) and actual (right). No budget bar where budget is None."""
    if not points:
        return None
    top = max([p["actual"] for p in points] + [p["budget"] or 0 for p in points])
    ticks = nice_ticks(top)
    ymax = ticks[-1]
    plot_w, plot_h = width - pad_left - pad_right, height - pad_top - pad_bottom
    baseline = pad_top + plot_h
    group = plot_w / len(points)
    bar_w = round(min(22, (group * 0.62 - gap) / 2), 2)

    def bar(x, value):
        h = round(plot_h * value / ymax, 2)
        return {"x": round(x, 2), "y": round(baseline - h, 2), "w": bar_w, "h": h,
                "d": bar_path(round(x, 2), round(baseline - h, 2), bar_w, h) if h > 0 else None}

    out = []
    for i, p in enumerate(points):
        cx = pad_left + group * (i + 0.5)
        out.append({**p, "cx": round(cx, 2),
                    "budget_bar": bar(cx - gap / 2 - bar_w, p["budget"]) if p["budget"] is not None else None,
                    "actual_bar": bar(cx + gap / 2, p["actual"])})
    return {
        "width": width, "height": height, "points": out,
        "ticks": [{"value": t, "y": round(baseline - plot_h * t / ymax, 2)} for t in ticks],
        "left": pad_left, "right": width - pad_right, "bottom": baseline, "group": round(group, 2),
    }
