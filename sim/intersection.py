"""
Staticky popis krizovatky nacitany zo SUMO siete (sumolib).

Z .net.xml zistime: ramena (prijazdy/odjazdy), jazdne smery (vlavo/rovno/vpravo),
trasy vozidiel cez krizovatku a priechody pre chodcov. Funguje pre syntetickú
sieť aj pre sieť z OSM.
"""
import math
import xml.etree.ElementTree as ET

from .sumo_api import sumolib

COMPASS = [("sever", 0.0), ("vychod", 90.0), ("juh", 180.0), ("zapad", 270.0)]
VEH_CLASSES = ("passenger", "truck", "bus")
TURN = {"l": "vlavo", "L": "vlavo", "s": "rovno", "r": "vpravo", "R": "vpravo"}


def bearing(dx, dy):
    """azimut v stupnoch, 0 = sever, v smere hodinovych ruciciek"""
    return (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0


def compass_name(b):
    return min(COMPASS, key=lambda c: min(abs(b - c[1]), 360 - abs(b - c[1])))[0]


def allows_vehicles(edge):
    return edge.getFunction() == "" and any(edge.allows(c) for c in VEH_CLASSES)


class Approach:
    def __init__(self, name, edge, lanes, chain, bearing_deg):
        self.name = name            # napr. "zapad" = vozidla prichadzaju zo zapadu
        self.edge = edge            # posledna hrana pred krizovatkou
        self.lanes = lanes          # jazdne pruhy riadene semaforom
        self.chain = chain          # hrany od okraja siete po krizovatku
        self.bearing = bearing_deg

    @property
    def source(self):
        return self.chain[0]

    def __repr__(self):
        return f"Approach({self.name}, {self.edge}, lanes={self.lanes})"


class Exit:
    def __init__(self, name, edge, chain, bearing_deg):
        self.name = name
        self.edge = edge
        self.chain = chain          # hrany od krizovatky po okraj siete
        self.bearing = bearing_deg

    @property
    def sink(self):
        return self.chain[-1]


class Movement:
    def __init__(self, approach, exit_, direction, lanes, edges):
        self.approach = approach    # nazov ramena
        self.exit = exit_
        self.dir = direction        # vlavo / rovno / vpravo
        self.lanes = lanes          # pruhy prijazdu, z ktorych sa da odbocit
        self.edges = edges          # cela trasa (route) pre SUMO
        self.id = f"{approach}-{exit_}"


class Crossing:
    def __init__(self, edge_id, length, arm):
        self.id = edge_id
        self.length = length
        self.arm = arm              # cez ktore rameno priechod vedie


class Intersection:
    def __init__(self, net_file, tls_id=None):
        self.net_file = net_file
        self.net = sumolib.net.readNet(net_file, withInternal=True, withPedestrianConnections=True)
        tlss = self.net.getTrafficLights()
        if not tlss:
            self._build_uncontrolled()
            return
        tls = self.net.getTLS(tls_id) if tls_id else max(tlss, key=lambda t: len(t.getConnections()))
        self.tls_id = tls.getID()

        veh_conns = [(i, o) for i, o, _ in tls.getConnections()
                     if allows_vehicles(i.getEdge())]
        self.nodes = sorted({i.getEdge().getToNode().getID() for i, _ in veh_conns})
        xs = [self.net.getNode(n).getCoord()[0] for n in self.nodes]
        ys = [self.net.getNode(n).getCoord()[1] for n in self.nodes]
        self.center = (sum(xs) / len(xs), sum(ys) / len(ys))

        self._build_approaches(veh_conns)
        self._build_exits(veh_conns)
        self._build_movements()
        self._build_crossings()

    def _build_uncontrolled(self):
        """Use boundary origins/destinations for a network without signals."""
        self.tls_id = None
        edges = [edge for edge in self.net.getEdges(withInternal=False) if allows_vehicles(edge)]
        adjacent = {}
        for edge in edges:
            a, b = edge.getFromNode().getID(), edge.getToNode().getID()
            adjacent.setdefault(a, set()).add(b)
            adjacent.setdefault(b, set()).add(a)
        nodes = [node for node in self.net.getNodes() if len(adjacent.get(node.getID(), ())) > 1]
        if not nodes:
            nodes = self.net.getNodes()
        self.nodes = [node.getID() for node in nodes]
        self.center = (sum(node.getCoord()[0] for node in nodes) / len(nodes),
                       sum(node.getCoord()[1] for node in nodes) / len(nodes))
        self.approaches, self.exits = [], []
        for incoming in (True, False):
            used = set()
            for edge in sorted(edges, key=lambda value: value.getID()):
                boundary = edge.getFromNode() if incoming else edge.getToNode()
                if len(adjacent[boundary.getID()]) != 1:
                    continue
                point = boundary.getCoord()
                angle = bearing(point[0] - self.center[0], point[1] - self.center[1])
                name = self._name(angle, used)
                if incoming:
                    lanes = [lane.getID() for lane in edge.getLanes()
                             if any(lane.allows(kind) for kind in VEH_CLASSES)]
                    self.approaches.append(Approach(name, edge.getID(), lanes, [edge.getID()], angle))
                else:
                    self.exits.append(Exit(name, edge.getID(), [edge.getID()], angle))
        self.approach_by_edge = {arm.edge: arm for arm in self.approaches}
        self.approach_by_name = {arm.name: arm for arm in self.approaches}
        self.exit_by_edge = {arm.edge: arm for arm in self.exits}
        self.movements = []
        for source in self.approaches:
            for target in self.exits:
                first, last = self.net.getEdge(source.edge), self.net.getEdge(target.edge)
                if first.getFromNode() == last.getToNode():
                    continue
                route = None
                for kind in VEH_CLASSES:
                    if first.allows(kind) and last.allows(kind):
                        route, _ = self.net.getShortestPath(first, last, vClass=kind)
                        if route:
                            break
                if not route:
                    continue
                angle = ((target.bearing - source.bearing + 360) % 360) - 180
                direction = "rovno" if abs(angle) < 45 else "vlavo" if angle > 0 else "vpravo"
                self.movements.append(Movement(source.name, target.name, direction, source.lanes,
                                               [edge.getID() for edge in route]))
        self._build_crossings()

    # ------------------------------------------------------------------
    def _name(self, b, used):
        name = compass_name(b)
        if name in used:
            k = 2
            while f"{name}{k}" in used:
                k += 1
            name = f"{name}{k}"
        used.add(name)
        return name

    def _build_approaches(self, veh_conns):
        edges = []
        for i, _ in veh_conns:
            if i.getEdge() not in edges:
                edges.append(i.getEdge())
        tmp = []
        for e in edges:
            # retaz hran smerom proti prudu, kym je jednoznacna
            chain = [e]
            cur = e
            for _ in range(20):
                inc = [x for x in cur.getFromNode().getIncoming()
                       if allows_vehicles(x) and x.getFromNode() != cur.getToNode() and x not in chain]
                if len(inc) != 1:
                    break
                cur = inc[0]
                chain.insert(0, cur)
            far = chain[0].getShape()[0]
            b = bearing(far[0] - self.center[0], far[1] - self.center[1])
            lanes = [ln.getID() for ln in e.getLanes()
                     if any(ln.allows(c) for c in VEH_CLASSES)
                     and any(i.getID() == ln.getID() for i, _ in veh_conns)]
            tmp.append((b, e, lanes, chain))
        used = set()
        self.approaches = []
        for b, e, lanes, chain in sorted(tmp, key=lambda t: (t[0] + 45) % 360):
            self.approaches.append(Approach(self._name(b, used), e.getID(), lanes,
                                            [c.getID() for c in chain], b))
        self.approach_by_edge = {a.edge: a for a in self.approaches}
        self.approach_by_name = {a.name: a for a in self.approaches}

    def _build_exits(self, veh_conns):
        edges = []
        for _, o in veh_conns:
            if o.getEdge() not in edges:
                edges.append(o.getEdge())
        tmp = []
        for e in edges:
            chain = [e]
            cur = e
            for _ in range(20):
                out = [x for x in cur.getToNode().getOutgoing()
                       if allows_vehicles(x) and x.getToNode() != cur.getFromNode() and x not in chain]
                if len(out) != 1:
                    break
                cur = out[0]
                chain.append(cur)
            far = chain[-1].getShape()[-1]
            b = bearing(far[0] - self.center[0], far[1] - self.center[1])
            tmp.append((b, e, chain))
        used = set()
        self.exits = []
        for b, e, chain in sorted(tmp, key=lambda t: (t[0] + 45) % 360):
            self.exits.append(Exit(self._name(b, used), e.getID(), [c.getID() for c in chain], b))
        self.exit_by_edge = {x.edge: x for x in self.exits}

    def _build_movements(self):
        self.movements = []
        for a in self.approaches:
            ae = self.net.getEdge(a.edge)
            for x in self.exits:
                conns = ae.getConnections(self.net.getEdge(x.edge))
                if not conns:
                    continue
                d = TURN.get(conns[0].getDirection())
                if d is None:       # otocenie (t) neuvazujeme
                    continue
                lanes = sorted({c.getFromLane().getID() for c in conns})
                self.movements.append(Movement(a.name, x.name, d, lanes, a.chain + x.chain))

    def _build_crossings(self):
        # sumolib nenacita atribut crossingEdges, preto ho citame priamo z XML
        crossed_by = {}
        for _, el in ET.iterparse(self.net_file):
            if el.tag == "edge" and el.get("function") == "crossing":
                crossed_by[el.get("id")] = (el.get("crossingEdges") or "").split()
            el.clear()
        self.crossings = []
        for e in self.net.getEdges(withInternal=True):
            if e.getFunction() != "crossing" or e.getFromNode().getID() not in self.nodes:
                continue
            arm = "?"
            for cid in crossed_by.get(e.getID(), []):
                if cid in self.approach_by_edge:
                    arm = self.approach_by_edge[cid].name
                    break
                if cid in self.exit_by_edge:
                    arm = self.exit_by_edge[cid].name
            self.crossings.append(Crossing(e.getID(), e.getLanes()[0].getLength(), arm))
        self.crossing_by_id = {c.id: c for c in self.crossings}

    # ------------------------------------------------------------------
    def ped_arms(self):
        """ramena, kde mozu chodci zacat/skoncit: (nazov, hrana, pozicia)"""
        arms = {}
        for a in self.approaches:
            e = self.net.getEdge(a.edge)
            if e.allows("pedestrian"):
                arms[a.name] = ("in", a.edge, e.getLength())
        for x in self.exits:
            e = self.net.getEdge(x.edge)
            if x.name not in arms and e.allows("pedestrian"):
                arms[x.name] = ("out", x.edge, e.getLength())
        return arms

    def summary(self):
        lines = [f"semafor: {self.tls_id}, uzly: {self.nodes}"]
        for a in self.approaches:
            lines.append(f"  prijazd {a.name:8s} {a.edge:12s} pruhy={a.lanes}")
        for m in self.movements:
            lines.append(f"  smer {m.approach:>8s} -> {m.exit:8s} ({m.dir})")
        for c in self.crossings:
            lines.append(f"  priechod {c.id} cez rameno {c.arm}, {c.length:.1f} m")
        return "\n".join(lines)


if __name__ == "__main__":
    import sys
    print(Intersection(sys.argv[1]).summary())
