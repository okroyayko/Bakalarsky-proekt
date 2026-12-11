"""Build SUMO networks by compiling the editable road graph."""
from __future__ import annotations

import os
import shutil
import tempfile

from network.make_detectors import write_detectors
from roads.input import flatten_network, migrate_legacy_map
from roads.model import Network
from roads.sumo_export import export_network
from sim.sumo_api import sumolib


def build_editor_network(items, base_net_file, *, graph=None):
    """Migrate old Canvas maps if needed, then compile only the canonical graph."""
    temp_dir = tempfile.mkdtemp(prefix="krizovatka-editor-")
    detector_file = os.path.join(temp_dir, "detectors.add.xml")
    try:
        network = (migrate_legacy_map({"format": "krizovatka-editor", "version": 2,
                                       "items": items}, base_net_file)
                   if graph is None else flatten_network(Network.from_dict(graph)))
        compiled = export_network(network, temp_dir)
        net = sumolib.net.readNet(compiled["net"])
        traffic_lights = net.getTrafficLights()
        main_light = (next((light for light in traffic_lights if light.getID() == "base-node-C"),
                           max(traffic_lights, key=lambda light: len(light.getConnections())))
                      if traffic_lights else None)
        if main_light:
            write_detectors(compiled["net"], detector_file, tls_id=main_light.getID())
        else:
            with open(detector_file, "w", encoding="utf-8") as output:
                output.write('<?xml version="1.0" encoding="UTF-8"?><additional/>')
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    slip_lane_nodes = [network.nodes[node_id].point
                       for segment in network.segments.values() if segment.role == "slip_lane"
                       for node_id in (segment.start_node, segment.end_node)
                       if "base" not in network.nodes[node_id].flags]
    return {"directory": temp_dir, "net_file": compiled["net"], "detectors": detector_file,
            "tls_id": main_light.getID() if main_light else None, "custom_edges": compiled["custom_edges"],
            "slip_lane_nodes": slip_lane_nodes, "graph": network.to_dict(),
            "tls_ids": compiled["tls_ids"]}
