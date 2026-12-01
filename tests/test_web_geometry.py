"""Geometry sent to the canvas includes walkable closed street blocks."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from network.build_network import build_synthetic  # noqa: E402
from sim.sumo_api import sumolib  # noqa: E402


def test_synthetic_sumo_network_builds_sidewalk_lanes(tmp_path):
    network_path = build_synthetic(str(tmp_path))
    net = sumolib.net.readNet(network_path)
    sidewalks = [lane for edge in net.getEdges()
                 for lane in edge.getLanes() if lane.allows("pedestrian")]
    assert len(sidewalks) >= 4
    assert all(lane.getWidth() > 0 for lane in sidewalks)
