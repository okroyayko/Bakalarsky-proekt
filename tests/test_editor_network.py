"""Web editor roads must become real SUMO roads and carry simulated traffic."""
import copy
import os
import shutil
import xml.etree.ElementTree as ET

import pytest

os.environ.setdefault("USE_LIBSUMO", "1")

from sim.config import load_config, path  # noqa: E402
from sim.simulation import Simulation  # noqa: E402
from sim.sumo_api import tc  # noqa: E402
from web.editor_network import _build_graph, _editor_segments, build_editor_network  # noqa: E402


def test_editor_road_settings_keep_direction_and_sidewalk_width():
    segments = _editor_segments([{
        "kind": "road", "points": [[0, 0], [20, 0]], "lanes": 2,
        "lanesForward": 2, "lanesReverse": 0, "sidewalkWidth": 4,
    }])
    assert len(segments) == 1
    assert (segments[0].ab, segments[0].ba, segments[0].sidewalk_width) == (2, 0, 4)

    nodes, edges, _, _ = _build_graph({}, segments, [], base_count=0)
    edge = edges.find("edge")
    assert edge is not None
    assert edge.get("numLanes") == "2"
    assert edge.get("sidewalkWidth") == "4.00"
    assert len(edges.findall("edge")) == 1


def test_editor_curve_is_kept_as_connected_segments():
    curve = [[0, 0], [6, 3], [12, 6], [18, 3], [24, 0]]
    segments = _editor_segments([{"kind": "road", "points": curve, "lanes": 1}])
    assert len(segments) == 4
    nodes, edges, _, _ = _build_graph({}, segments, [], base_count=0)
    assert len(nodes.findall("node")) == 5
    assert len(edges.findall("edge")) == 8


@pytest.mark.parametrize("sidewalk_width", [0, 1.5, 4])
def test_compiled_editor_sidewalk_width(sidewalk_width):
    config = load_config()
    workspace = build_editor_network([{
        "kind": "road", "points": [[200, 200], [260, 200]], "lanes": 1,
        "lanesForward": 1, "lanesReverse": 0, "sidewalkWidth": sidewalk_width,
    }], path(config["network"]["net_file"]))
    try:
        root = ET.parse(workspace["net_file"]).getroot()
        custom = [edge for edge in root.findall("edge") if edge.get("id") in workspace["custom_edges"]]
        pedestrian = [lane for edge in custom for lane in edge.findall("lane")
                      if "pedestrian" in (lane.get("allow") or "")]
        assert len(custom) == 1
        assert len(pedestrian) == (0 if sidewalk_width == 0 else 1)
        if pedestrian:
            assert float(pedestrian[0].get("width")) == sidewalk_width
    finally:
        shutil.rmtree(workspace["directory"], ignore_errors=True)


@pytest.mark.parametrize("controller", ["fixed", "actuated", "adaptive"])
def test_drawn_road_is_built_and_used_by_traffic(controller):
    config = copy.deepcopy(load_config())
    items = [{"kind": "road", "points": [[300, 250], [450, 400]], "lanes": 2}]
    workspace = build_editor_network(items, path(config["network"]["net_file"]))
    sim = None
    try:
        assert workspace["custom_edges"]
        config["network"]["net_file"] = workspace["net_file"]
        config["network"]["additional"] = [path("network/vtypes.add.xml"), workspace["detectors"]]
        config["network"]["tls_id"] = workspace["tls_id"]

        sim = Simulation(config, controller, level=2.0, seed=5, warmup=0,
                         duration=100, step_length=0.5)
        sim.start()
        custom_routes = [move for arm in sim.demand.arms for move in arm["moves"]
                         if set(move.edges).intersection(workspace["custom_edges"])]
        assert custom_routes

        for _ in range(150):
            sim.step()
        vehicle_roads = {data[tc.VAR_ROAD_ID] for data in sim.veh.values()}
        assert vehicle_roads.intersection(workspace["custom_edges"])
    finally:
        if sim is not None:
            sim.close()
        shutil.rmtree(workspace["directory"], ignore_errors=True)
