"""Fix the classic auto-skinning leak of A-pose characters: hands hang next to the hips, so heat-map
weights give belt, pouch and hip vertices to the hand/forearm (and fingers to the thighs). Then waving
a hand drags the hip props with it.

Rules, using which bone segment each vertex is actually nearest:
- a separate mesh piece (island) that is mostly not arm loses all arm weights (props on the belt);
- a vertex nearest the body/legs and well below the armpit loses arm weights;
- a vertex nearest an arm loses leg weights;
- a vertex that belongs mostly (>= 50%) to the head and neck loses collarbone and arm weights, so the head
  moves as one piece (characters without a neck: arms in a T-pose sit right under the head, and heat-map
  weights bind its lower half to the collarbones).
Weights are renormalised; a vertex left with nothing goes fully to its nearest remaining bone.
"""

import numpy as np


def _islands(me, co):
    """Connected mesh pieces. Vertices at the same position count as connected: glTF stores flat-shaded
    meshes with every face's corners split apart, which would otherwise make each face its own piece."""
    n = len(me.vertices)
    parent = np.arange(n)

    def find(i):
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != root:
            parent[i], i = root, parent[i]
        return root

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    edges = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", edges)
    for a, b in edges.reshape(-1, 2):
        union(a, b)
    _, first, inv = np.unique(np.round(co / 1e-5).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    for i, k in enumerate(inv.ravel()):
        if first[k] != i:
            union(i, first[k])
    return np.array([find(i) for i in range(n)])


def _seg_dist(p, a, b):
    """Distances (N,) from points p (N,3) to segment a-b."""
    ab = b - a
    t = np.clip(((p - a) @ ab) / max(ab @ ab, 1e-12), 0.0, 1.0)
    return np.linalg.norm(p - (a + t[:, None] * ab), axis=1)


def clean(rig, mesh, segments: dict, arm_bones: dict, upper_arm: dict, leg_bones: set, armpit_z: dict,
          head_bones: set = frozenset(), collar_bones: set = frozenset()) -> dict:
    """segments: bone name -> (head, end) world Vectors for every deform bone.
    arm_bones: side -> set of bone names (upper arm and everything under it); upper_arm: side -> the
    upper-arm bones only. leg_bones: thigh and everything under it, both sides.
    armpit_z: side -> world z below which body vertices can't belong to the arm."""
    me = mesh.data
    n = len(me.vertices)
    if not n or not segments:
        return {}
    co = np.empty(n * 3)
    me.vertices.foreach_get("co", co)
    mw = np.array(mesh.matrix_world)
    co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]

    names = [b for b in segments if b in mesh.vertex_groups]
    dist = np.stack([_seg_dist(co, np.array(segments[b][0]), np.array(segments[b][1])) for b in names], axis=1)
    nearest = [names[i] for i in dist.argmin(axis=1)]
    region = np.array(["L" if b in arm_bones["L"] else "R" if b in arm_bones["R"] else "body" for b in nearest])

    # An island "has" an arm if it reaches the upper arm (body, sleeve, jacket) or is mostly arm (glove,
    # bracer). A pouch hanging next to the hand does neither.
    islands = _islands(me, co)
    near_upper = {s: np.array([b in upper_arm[s] for b in nearest]) for s in ("L", "R")}
    arm_island = {}
    for isl in np.unique(islands):
        mask = islands == isl
        for side in ("L", "R"):
            arm_island[(side, isl)] = near_upper[side][mask].sum() >= 5 or (region[mask] == side).mean() >= 0.5

    gi = {g.index: g.name for g in mesh.vertex_groups}
    groups = {g.name: g for g in mesh.vertex_groups}
    stats = {"arm_from_body": 0, "arm_from_props": 0, "leg_from_arm": 0, "arm_from_head": 0, "reassigned": 0}

    shoulder_side = arm_bones["L"] | arm_bones["R"] | set(collar_bones)
    for v in me.vertices:
        i = v.index
        w = {gi[g.group]: g.weight for g in v.groups if g.weight > 0}
        if not w:
            continue
        drop = set()
        for side in ("L", "R"):
            arm_w = [b for b in w if b in arm_bones[side]]
            if not arm_w:
                continue
            if not arm_island[(side, islands[i])]:
                drop.update(arm_w)
                stats["arm_from_props"] += 1
            elif region[i] == "body" and co[i][2] < armpit_z[side]:
                drop.update(arm_w)
                stats["arm_from_body"] += 1
        if head_bones and sum(x for b, x in w.items() if b in head_bones) >= 0.5 * sum(w.values()):
            pulled = [b for b in w if b in shoulder_side]
            if pulled:
                drop.update(pulled)
                stats["arm_from_head"] += 1
        if region[i] in ("L", "R"):
            legs = [b for b in w if b in leg_bones]
            if legs:
                drop.update(legs)
                stats["leg_from_arm"] += 1
        if not drop:
            continue
        keep = {b: x for b, x in w.items() if b not in drop}
        for b in drop:
            groups[b].remove([i])
        total = sum(keep.values())
        if total < 1e-6:
            allowed = [k for k in np.argsort(dist[i]) if names[k] not in drop]
            b = names[allowed[0]] if allowed else nearest[i]
            groups[b].add([i], 1.0, "REPLACE")
            stats["reassigned"] += 1
        else:
            for b, x in keep.items():
                groups[b].add([i], x / total, "REPLACE")
    return stats


def hold(mesh, segments: dict, hand: str, arm_side: set, box_m) -> int:
    """Bind an object held in a hand (a sword, a staff) rigidly to the hand bone. The object is often modelled
    into the same piece as the hand, so it's found geometrically: inside the box Claude drew around it on the
    front view (world x/z, metres), and away from every body part. A vertex counts as part of a bone's body
    part if it's within that bone's thickness (1.5 x the median distance of the vertices nearest to it).
    Returns how many vertices were bound."""
    me = mesh.data
    n = len(me.vertices)
    names = [b for b in segments if b in mesh.vertex_groups]
    if not n or hand not in names:
        return 0
    co = np.empty(n * 3)
    me.vertices.foreach_get("co", co)
    mw = np.array(mesh.matrix_world)
    co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    dist = np.stack([_seg_dist(co, np.array(segments[b][0]), np.array(segments[b][1])) for b in names], axis=1)
    nearest = dist.argmin(axis=1)
    radius = np.array([1.5 * float(np.median(dist[nearest == i, i])) if (nearest == i).any() else 0.0
                       for i in range(len(names))])
    x0, z0, x1, z1 = box_m
    inbox = (co[:, 0] >= x0) & (co[:, 0] <= x1) & (co[:, 2] >= z0) & (co[:, 2] <= z1)
    # Part of the body, or of the holding hand and forearm: those keep their weights.
    on_body = (dist < radius[None, :]).any(axis=1)
    seed = inbox & ~on_body
    # Claude's box is tight and can clip the tip or the pommel: grow along the mesh to neighbouring vertices
    # that aren't body, within the box enlarged by a quarter of its size on each side.
    mx, mz = 0.25 * (x1 - x0), 0.25 * (z1 - z0)
    near = ((co[:, 0] >= x0 - mx) & (co[:, 0] <= x1 + mx) & (co[:, 2] >= z0 - mz) & (co[:, 2] <= z1 + mz)
            & ~on_body)
    edges = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", edges)
    edges = edges.reshape(-1, 2)
    grown = seed.copy()
    for _ in range(200):
        a, b = grown[edges[:, 0]] & near[edges[:, 1]] & ~grown[edges[:, 1]], grown[edges[:, 1]] & near[edges[:, 0]] & ~grown[edges[:, 0]]
        if not (a.any() or b.any()):
            break
        grown[edges[a, 1]] = True
        grown[edges[b, 0]] = True
    prop = np.where(grown)[0]
    groups = {g.name: g for g in mesh.vertex_groups}
    for i in prop:
        for g in [g for g in me.vertices[i].groups]:
            mesh.vertex_groups[g.group].remove([int(i)])
        groups[hand].add([int(i)], 1.0, "REPLACE")
    return int(len(prop))


def edge_islands(me) -> np.ndarray:
    """Mesh pieces joined by edges only (not by vertices that merely touch): an armour plate modelled on the
    body's surface shares vertex positions with it along its rim but is still its own piece."""
    n = len(me.vertices)
    parent = np.arange(n)

    def find(i):
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != root:
            parent[i], i = root, parent[i]
        return root
    edges = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", edges)
    for a, b in edges.reshape(-1, 2):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return np.array([find(i) for i in range(n)])


def torn_pieces(me, rest: np.ndarray, posed: list, height: float, ratio: float = 2.5) -> list:
    """Small pieces that tear in the given poses: some of their edges stretch more than `ratio` times (half the
    piece follows one bone and half another: a shoulder plate split between arm and spine, a front plate between
    both thighs, a hip plate that picked up the hand's weight). Only pieces that could be rigid count: under 20%
    of the character's height across and under 10% of the mesh. Returns lists of vertex indices."""
    if not posed or not len(me.edges):
        return []
    E = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", E)
    E = E.reshape(-1, 2)
    rl = np.linalg.norm(rest[E[:, 0]] - rest[E[:, 1]], axis=1)
    worst = np.zeros(len(E))
    for co in posed:
        worst = np.maximum(worst, np.linalg.norm(co[E[:, 0]] - co[E[:, 1]], axis=1) / np.maximum(rl, 1e-7))
    isl = edge_islands(me)
    torn = np.bincount(isl[E[worst > ratio, 0]], minlength=len(isl))
    out = []
    for k in np.nonzero(torn)[0]:
        idx = np.nonzero(isl == k)[0]
        if torn[k] < 3 and len(idx) > 12:   # a few torn edges show as a spike; on a scrap of a few faces, any
            continue
        if len(idx) > 0.1 * len(rest) or np.ptp(rest[idx], axis=0).max() > 0.2 * height:
            continue
        out.append(idx)
    return out


def drop_minor_bones(mesh, pieces: list, droppable: set, arm_chains: set = frozenset(), min_share: float = 0.2) -> int:
    """In each piece, drop the `droppable` bones (the forearms, hands and fingers) that carry only a small share of
    it (under `min_share` of the piece's total weight) when the piece belongs mainly to another bone: a hand hanging
    beside the hips leaks onto the hip plates, and those few vertices tear off and stretch into long spikes when
    the arm rises. The other way round too: a glove that belongs to the hand drops the body bones (a thigh it
    touches) that carry a small share of it. Each vertex keeps its other weights (renormalised), so the piece still bends like its neighbours
    and plates that meet stay together; a vertex left with nothing goes to the piece's main bone. Mixes that belong
    at a joint (a shoulder plate between arm and spine, an upper-arm plate with some forearm weight by the elbow)
    aren't touched. A piece split between the forearm/hand and
    the body (bones outside `arm_chains`: spine, hips, legs), each with at least `min_share` of it (a strap hanging
    from a glove onto the shorts), follows whichever has more. Returns the pieces changed."""
    gi = {g.index: g.name for g in mesh.vertex_groups}
    groups = {g.name: g for g in mesh.vertex_groups}
    vs = mesh.data.vertices
    done = 0
    for idx in pieces:
        tot = {}
        for i in idx:
            for g in vs[i].groups:
                if g.weight > 0:
                    tot[gi[g.group]] = tot.get(gi[g.group], 0.0) + g.weight
        s = sum(tot.values())
        if s <= 0:
            continue
        main = max(tot, key=tot.get)
        distal = sum(w for b, w in tot.items() if b in droppable) / s
        body = sum(w for b, w in tot.items() if b not in arm_chains and b not in droppable) / s
        if distal >= min_share and body >= min_share:
            minor = {b for b in tot if (b in droppable) == (distal < body) and (b in droppable or b not in arm_chains)}
            main = max((b for b in tot if b not in minor), key=tot.get)
        elif main in droppable:   # a glove or bracer with a few vertices on the thigh it touches: drop those
            minor = {b for b, w in tot.items() if w / s < min_share and b not in droppable and b not in arm_chains}
        elif main in arm_chains:   # an upper-arm plate near the elbow: some forearm weight belongs there
            continue
        else:
            minor = {b for b, w in tot.items() if w / s < min_share and b in droppable}
        if not minor:
            continue
        for i in idx:
            w = {gi[g.group]: g.weight for g in vs[i].groups if g.weight > 0}
            drop = [b for b in w if b in minor]
            if not drop:
                continue
            keep = {b: x for b, x in w.items() if b not in minor}
            for b in drop:
                groups[b].remove([int(i)])
            k = sum(keep.values())
            if k < 1e-6:
                groups[main].add([int(i)], 1.0, "REPLACE")
            else:
                for b, x in keep.items():
                    groups[b].add([int(i)], x / k, "REPLACE")
        done += 1
    return done



def seal_seams(mesh, rest: np.ndarray, tol: float) -> int:
    """Pieces that touch keep touching: vertices of different mesh pieces that sit at the same spot at rest
    (within `tol`) get the same weights, the average of theirs. An armour plate or a bracer modelled on the body
    shares its rim with the skin or the next plate, but heat-map weights give the two sides slightly different
    blends, and at a bent joint the seam opens into a crack (the Werewolf's elbows: up to 4 cm when punching).
    Returns the vertices changed."""
    from mathutils import kdtree
    n = len(rest)
    if n < 2:
        return 0
    isl = edge_islands(mesh.data)
    kd = kdtree.KDTree(n)
    for i, p in enumerate(rest):
        kd.insert(p, i)
    kd.balance()
    parent = np.arange(n)

    def find(i):
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != root:
            parent[i], i = root, parent[i]
        return root
    for i, p in enumerate(rest):
        for _, j, _ in kd.find_range(p, tol):
            if isl[j] != isl[i]:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    roots = np.array([find(i) for i in range(n)])
    order = np.argsort(roots, kind="stable")
    cuts = np.nonzero(np.diff(roots[order]))[0] + 1
    gi = {g.index: g.name for g in mesh.vertex_groups}
    groups = {g.name: g for g in mesh.vertex_groups}
    vs = mesh.data.vertices
    done = 0
    for idx in np.split(order, cuts):
        if len(idx) < 2:
            continue
        ws = [{gi[g.group]: g.weight for g in vs[i].groups if g.weight > 0} for i in idx]
        if all(w == ws[0] for w in ws[1:]):
            continue
        avg = {}
        for w in ws:
            s = sum(w.values()) or 1.0
            for b, x in w.items():
                avg[b] = avg.get(b, 0.0) + x / s / len(ws)
        for i, w in zip(idx, ws):
            for b in w:
                if b not in avg:
                    groups[b].remove([int(i)])
            for b, x in avg.items():
                groups[b].add([int(i)], x, "REPLACE")
        done += len(idx)
    return done
