"""Room for a raised arm: does a posed arm go into the character's own body?

Body = the vertices that don't follow the arm. Arm = the vertices that do, posed with linear blend skinning from
the arm's bone deltas (what the GPU will do with the same weights). An arm vertex is in the body when it is
nearer than `margin` to the body's surface, or plainly behind it: at least 6 of the 8 nearest body vertices have
normals pointing away from it (more than 120 degrees off). One vertex isn't trusted on its own: beside a curved
surface, or near a stray piece weighted to the head, a single normal can point away from a point that is outside.
The forearm and hand are checked against the whole body; the elbow half of the upper arm only against the head
(the upper arm always touches the torso at the armpit, and the shoulder squeezes into the trapezius, which some
rigs weight to the head on very muscular characters). Used by clips.py to open a procedural pose until the arm
clears.
"""
import numpy as np
from mathutils.kdtree import KDTree


class Room:
    def __init__(self, meshes, rest, chain, head_bones, height, upper_axis=None, sample=600, seed=0):
        """meshes: skinned mesh objects; rest: {mesh name: (coords (N,3), normals (N,3)) in world space at rest};
        chain: [(key, set of bone names that move with it)] from the shoulder down, e.g. shoulder, upper arm,
        forearm, hand (each set excludes the next one's); head_bones: bone names of the head; upper_axis: the
        shoulder and elbow joints (only the upper arm's half towards the elbow is checked)."""
        self.keys = [k for k, _ in chain]
        co_all, n_all, w_all, head_all = [], [], [], []
        for o in meshes:
            co, nr = rest[o.name]
            gi = {g.index: g.name for g in o.vertex_groups}
            seg = {}
            for j, (_, names) in enumerate(chain):
                for nm in names:
                    seg[nm] = j
            w = np.zeros((len(co), len(chain) + 1))   # last column: everything else (stays put)
            hw = np.zeros(len(co))
            for i, v in enumerate(o.data.vertices):
                tot = 0.0
                for g in v.groups:
                    if g.weight <= 0:
                        continue
                    nm = gi.get(g.group)
                    tot += g.weight
                    w[i, seg.get(nm, len(chain))] += g.weight
                    if nm in head_bones:
                        hw[i] += g.weight
                if tot > 0:
                    w[i] /= tot
                    hw[i] /= tot
                else:
                    w[i, -1] = 1.0
            co_all.append(co); n_all.append(nr); w_all.append(w); head_all.append(hw)
        co, nr, w, hw = (np.concatenate(x) for x in (co_all, n_all, w_all, head_all))
        arm = w[:, :-1].sum(1)
        body = arm < 0.05
        head = body & (hw >= 0.5)
        names = [k[0] for k in self.keys]
        distal_cols = [j for j, r in enumerate(names) if r in ("forearm", "hand")]
        upper_cols = [j for j, r in enumerate(names) if r == "upper_arm"]
        distal = w[:, distal_cols].sum(1) >= 0.5
        upper = (w[:, upper_cols].sum(1) >= 0.5) & ~distal
        if upper_axis is not None:
            a, b = (np.asarray(x, dtype=float) for x in upper_axis)
            ab = b - a
            upper &= (co - a) @ ab / max(float(ab @ ab), 1e-12) >= 0.5
        rng = np.random.default_rng(seed)

        def pick(mask):
            idx = np.flatnonzero(mask)
            return idx if len(idx) <= sample else np.sort(rng.choice(idx, sample, replace=False))

        self.margin = 0.01 * height
        self.tests = []    # (rest coords, weights, kd, normals) per test group
        for mask, obst in ((distal, body), (upper, head)):
            idx, ob = pick(mask), np.flatnonzero(obst)
            if not len(idx) or not len(ob):
                continue
            kd = KDTree(len(ob))
            for j, i in enumerate(ob):
                kd.insert(co[i], j)
            kd.balance()
            self.tests.append((co[idx], w[idx], kd, nr[ob]))
        self.counts = {"forearm_hand": int(distal.sum()), "upper_arm": int(upper.sum()),
                       "body": int(body.sum()), "head": int(head.sum())}

    def hits(self, D, J, Jp):
        """Arm vertices inside the body, for bone deltas D[key] (3x3, world) about rest joints J[key] that are
        now at Jp[key]. Returns (count, sampled)."""
        n = tot = 0
        for co, w, kd, nr in self.tests:
            p = co * w[:, -1:]
            for j, k in enumerate(self.keys):
                if k in D:
                    p = p + w[:, j:j + 1] * (np.asarray(Jp[k]) + (co - np.asarray(J[k])) @ np.asarray(D[k]).T)
                else:
                    p = p + w[:, j:j + 1] * co
            for q in p:
                near = kd.find_n(q, 8)
                if near[0][2] < self.margin:
                    n += 1
                    continue
                behind = sum(float(np.dot(q - np.asarray(c), nr[i])) < -0.5 * d for c, i, d in near)
                if behind >= 6:
                    n += 1
            tot += len(p)
        return n, tot
