"""Export geometrie siete do JSON pre vykreslenie na canvase."""
import math

VEH = ("passenger", "truck", "bus")


def _r(v):
    return round(v, 2)


def _shape(sh):
    return [[_r(x), _r(y)] for x, y in sh]


def network_geometry(inter, *, suppress_junctions=()):
    net = inter.net
    lanes = []
    for e in net.getEdges(withInternal=True):
        f = e.getFunction()
        for ln in e.getLanes():
            if f == "walkingarea":
                kind = "walkingarea"
            elif f == "crossing":
                kind = "crossing"
            elif any(ln.allows(c) for c in VEH):
                kind = "road"
            elif ln.allows("pedestrian"):
                kind = "sidewalk"
            else:
                kind = "other"
            lanes.append({"id": ln.getID(), "edge": e.getID(), "kind": kind,
                          "internal": f != "", "width": _r(ln.getWidth()),
                          "shape": _shape(ln.getShape())})

    junctions = []
    suppressed = [tuple(map(float, point)) for point in suppress_junctions]
    for n in net.getNodes():
        if any(math.dist(n.getCoord(), point) < 0.1 for point in suppressed):
            continue
        sh = n.getShape()
        if sh and len(sh) > 2:
            junctions.append({"id": n.getID(), "shape": _shape(sh)})

    # stop-ciary: kazdy signal (link) ma kusok ciary na konci prijazdoveho pruhu
    tls = net.getTLS(inter.tls_id)
    by_lane = {}
    for in_lane, out_lane, idx in tls.getConnections():
        if out_lane.getEdge().getFunction() == "crossing":
            continue
        by_lane.setdefault(in_lane.getID(), []).append(idx)
    signals = []
    for lane_id, idxs in by_lane.items():
        ln = net.getLane(lane_id)
        sh = ln.getShape()
        (x1, y1), (x2, y2) = sh[-2], sh[-1]
        dx, dy = x2 - x1, y2 - y1
        d = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / d, dx / d             # kolmica na smer jazdy
        w = ln.getWidth()
        idxs = sorted(set(idxs))
        k = len(idxs)
        for j, idx in enumerate(idxs):
            a = -w / 2 + w * j / k
            b = -w / 2 + w * (j + 1) / k
            signals.append({"idx": idx, "lane": lane_id,
                            "p1": [_r(x2 + nx * a), _r(y2 + ny * a)],
                            "p2": [_r(x2 + nx * b), _r(y2 + ny * b)]})
    ped_signals = []
    for in_lane, out_lane, idx in tls.getConnections():
        if out_lane.getEdge().getFunction() == "crossing":
            ped_signals.append({"idx": idx, "crossing": out_lane.getEdge().getID(),
                                "shape": _shape(out_lane.getShape()), "width": _r(out_lane.getWidth())})

    approaches = []
    for a in inter.approaches:
        ln = net.getEdge(a.edge).getLanes()[-1]
        sh = ln.getShape()
        L = ln.getLength()
        pos = max(0.0, L - 45.0)
        # bod na pruhu 45 m pred krizovatkou
        acc = 0.0
        px, py = sh[0]
        for (x1, y1), (x2, y2) in zip(sh, sh[1:]):
            seg = math.hypot(x2 - x1, y2 - y1)
            if acc + seg >= pos:
                t = (pos - acc) / seg if seg else 0
                px, py = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                break
            acc += seg
        approaches.append({"name": a.name, "edge": a.edge, "label": [_r(px), _r(py)],
                           "lanes": a.lanes})

    xmin, ymin, xmax, ymax = (min(p[0] for ln in lanes for p in ln["shape"]),
                              min(p[1] for ln in lanes for p in ln["shape"]),
                              max(p[0] for ln in lanes for p in ln["shape"]),
                              max(p[1] for ln in lanes for p in ln["shape"]))
    return {
        "tls": inter.tls_id,
        "center": [_r(inter.center[0]), _r(inter.center[1])],
        "bbox": [_r(xmin), _r(ymin), _r(xmax), _r(ymax)],
        "lanes": lanes,
        "junctions": junctions,
        "signals": signals,
        "ped_signals": ped_signals,
        "approaches": approaches,
    }
