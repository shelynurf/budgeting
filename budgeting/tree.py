"""Category tree helpers. Pure functions over (id, name, parent_id) records."""

SEP = " › "


def ordered(cats):
    """Depth-first order (siblings by name). Returns dicts with depth, path, ancestors, has_children.

    cats: iterable of mappings with at least id, name, parent_id. Unknown parents are treated
    as top level so a bad record can never hide a category.
    """
    items = [dict(c) for c in cats]
    ids = {c["id"] for c in items}
    children = {}
    for c in items:
        parent = c["parent_id"] if c["parent_id"] in ids else None
        children.setdefault(parent, []).append(c)
    for kids in children.values():
        kids.sort(key=lambda c: c["name"].lower())

    out, seen = [], set()

    def walk(parent, depth, ancestors, path):
        for c in children.get(parent, []):
            if c["id"] in seen:  # defensive: never loop on corrupt data
                continue
            seen.add(c["id"])
            full = path + [c["name"]]
            c.update(depth=depth, ancestors=list(ancestors), path=SEP.join(full),
                     has_children=bool(children.get(c["id"])))
            out.append(c)
            walk(c["id"], depth + 1, ancestors + [c["id"]], full)

    walk(None, 0, [], [])
    return out


def paths(cats):
    """{id: "Food › Eating Out"}"""
    return {c["id"]: c["path"] for c in ordered(cats)}


def descendants(cats, cat_id):
    """Ids of all descendants of cat_id (not including itself)."""
    kids = {}
    for c in cats:
        kids.setdefault(c["parent_id"], []).append(c["id"])
    out, stack = [], list(kids.get(cat_id, []))
    while stack:
        i = stack.pop()
        if i in out:
            continue
        out.append(i)
        stack.extend(kids.get(i, []))
    return out


def can_move(cats, cat_id, new_parent_id):
    """A category may not become its own parent or a child of its descendants."""
    if new_parent_id is None:
        return True
    return new_parent_id != cat_id and new_parent_id not in descendants(cats, cat_id)
