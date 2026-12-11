"""Undoable circular junctions built from the canonical road graph."""
from __future__ import annotations

import copy
import math

from roads.commands import NetworkSnapshotCommand
from roads.geometry import bezier_point, sample_bezier, split_bezier
from roads.model import Lane, Network, RoadType


def roundabout_loops(network):
    """Return complete directed ring cycles, including arcs split by new streets."""
    remaining = {segment.id for segment in network.segments.values() if segment.role == "roundabout"}
    loops = []
    while remaining:
        first = network.segments[min(remaining)]
        loop, visited = [], set()
        current = first
        while current.id not in visited:
            visited.add(current.id)
            loop.append(current.id)
            choices = [network.segments[key] for key in network.nodes[current.end_node].segment_ids
                       if key in remaining and network.segments[key].start_node == current.end_node]
            if len(choices) != 1:
                break
            current = choices[0]
        remaining -= visited
        if current.id == first.id and len(loop) >= 3:
            loops.append(loop)
    return loops


def create_roundabout(editor, center, radius=28.0, lanes=1):
    center = tuple(map(float, center))
    radius = float(radius)
    lanes = int(lanes)
    if len(center) != 2 or not all(math.isfinite(value) for value in (*center, radius)):
        raise ValueError("Stred a polomer kruhového objazdu musia byť konečné čísla.")
    if not 8 <= radius <= 200 or lanes not in (1, 2):
        raise ValueError("Zvoľ polomer 8–200 m a jeden alebo dva pruhy.")
    before = copy.deepcopy(editor.network.to_dict())
    network = editor.network
    try:
        # A click snapped to a road can replace its middle with a roundabout.
        snap = editor.snap(center, radius=.1)
        center_node = editor._materialize(snap, 0) if snap.kind != "free" else None
        if center_node:
            center = center_node.point
        incident = set(center_node.segment_ids) if center_node else set()
        for segment in list(network.segments.values()):
            if segment.id not in incident and any(
                    math.dist(point, center) < radius - .2 for point in sample_bezier(editor.curve_for(segment), 64)):
                raise ValueError("Kruh zasahuje inú cestu. Vyber menší polomer alebo stred existujúcej križovatky.")

        ports = []
        for segment_id in sorted(incident):
            segment = network.segments[segment_id]
            curve = editor.curve_for(segment)
            at_start = segment.start_node == center_node.id
            outward = curve if at_start else tuple(reversed(curve))
            if math.dist(outward[-1], center) < radius + 12:
                raise ValueError("Pri križovatke nie je dosť miesta na tento kruh. Zmenši polomer.")
            samples = sample_bezier(outward, 96)
            index = next((i for i in range(1, len(samples)) if math.dist(samples[i], center) >= radius), None)
            if index is None:
                raise ValueError("Príjazdovú cestu sa nepodarilo pripojiť ku kruhu.")
            low, high = (index - 1) / 96, index / 96
            for _ in range(32):
                mid = (low + high) / 2
                if math.dist(bezier_point(outward, mid), center) < radius:
                    low = mid
                else:
                    high = mid
            _, outside = split_bezier(outward, (low + high) / 2)
            port = network.add_node(outside[0])
            port.flags.add("roundabout")
            ports.append(port)
            kept = outside if at_start else tuple(reversed(outside))
            network.nodes[segment.start_node if at_start else segment.end_node].segment_ids.discard(segment.id)
            if at_start:
                segment.start_node = port.id
                segment.crosswalk_start = True
            else:
                segment.end_node = port.id
                segment.crosswalk_end = True
            port.segment_ids.add(segment.id)
            segment.start_direction = kept[1][0] - kept[0][0], kept[1][1] - kept[0][1]
            segment.end_direction = kept[3][0] - kept[2][0], kept[3][1] - kept[2][1]
        if center_node:
            del network.nodes[center_node.id]

        def angle(node):
            return math.atan2(node.y - center[1], node.x - center[0]) % math.tau

        port_angles = sorted(angle(port) for port in ports)
        if any((port_angles[(i + 1) % len(port_angles)] - value) % math.tau < math.radians(16)
               for i, value in enumerate(port_angles)):
            raise ValueError("Príjazdy sú príliš blízko seba. Posuň stred alebo uprav príjazdové cesty.")
        for index in range(8):
            value = index * math.tau / 8
            if all(abs((value - angle(port) + math.pi) % math.tau - math.pi) > math.radians(20) for port in ports):
                node = network.add_node((center[0] + radius * math.cos(value), center[1] + radius * math.sin(value)))
                node.flags.add("roundabout")
                ports.append(node)
        ports.sort(key=angle)
        # A one-way road may use a centered reference axis. This keeps the
        # visible circle and the SUMO vehicle lanes on the same radius.
        ring_type = RoadType(f"roundabout-{lanes}", "Kruhový objazd", [
            Lane(f"forward-{i}", (lanes / 2 - i - .5) * 3.2, 3.2, "forward", speed_limit=8.33)
            for i in range(lanes)], sidewalk_width=2.5)
        network.road_types[ring_type.id] = ring_type
        ring_ids = []
        for i, start in enumerate(ports):
            end = ports[(i + 1) % len(ports)]
            a, b = angle(start), angle(end)
            delta = (b - a) % math.tau
            handle = 4 / 3 * math.tan(delta / 4) * radius
            segment = network.add_segment(start.id, end.id,
                (-math.sin(a) * handle, math.cos(a) * handle),
                (-math.sin(b) * handle, math.cos(b) * handle), ring_type.id, role="roundabout")
            segment.crosswalk_start = segment.crosswalk_end = False
            ring_ids.append(segment.id)
        editor.cancel_pending()
        after = copy.deepcopy(network.to_dict())
        editor.history.execute(NetworkSnapshotCommand.between("Create roundabout", before, after), network)
        return {"changed": True, "center": list(center), "radius": radius, "segments": ring_ids,
                "message": "Kruh pridaný. Príjazdy môžeš pripojiť nástrojom Cesta; vozidlá v kruhu majú prednosť."}
    except Exception:
        network.replace_with(Network.from_dict(before))
        raise
