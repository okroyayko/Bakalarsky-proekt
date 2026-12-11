"""Regressions for an edited street network with several junctions."""
import math

from roads.editor import Editor
from roads.model import RoadType
from roads.sumo_export import export_network
from sim.sumo_api import sumolib, traci


def test_six_drawn_roads_connect_and_vehicles_cross_all_four_junctions(tmp_path):
    editor = Editor()
    editor.set_road_type(RoadType.standard(2, "both"))
    streets = [((-420, 0), (420, 0)), ((-210, -150), (-210, 200)),
               ((-125, -72.5), (126, 72.5)), ((210, 160), (210, 0)),
               ((-210, 200), (210, 160)), ((-315, -120), (-315, 120))]
    for start, end in streets:
        editor.click(start)
        result = editor.click(end)
        assert result["committed"], result
    junctions = [node for node in editor.network.nodes.values() if len(node.segment_ids) >= 3]
    assert sorted(len(node.segment_ids) for node in junctions) == [3, 4, 4, 4]
    for node in junctions:
        editor.network.set_node_type(node.id, "traffic_light")
    output = export_network(editor.network, tmp_path)
    network = sumolib.net.readNet(output["net"], withInternal=True)
    west = min(network.getNodes(), key=lambda node: node.getCoord()[0])
    east = max(network.getNodes(), key=lambda node: node.getCoord()[0])
    routes = []
    for start, end in ((west, east), (east, west)):
        source = next(edge for edge in start.getOutgoing() if not edge.getFunction())
        sink = next(edge for edge in end.getIncoming() if not edge.getFunction())
        route, _ = network.getShortestPath(source, sink, vClass="passenger")
        assert route
        assert {node.id for node in junctions} <= {edge.getToNode().getID() for edge in route}
        routes.append([edge.getID() for edge in route])

    traci.start([sumolib.checkBinary("sumo"), "-n", output["net"], "--seed", "37",
                 "--step-length", ".5", "--no-step-log", "true", "--no-warnings", "true"])
    try:
        for i, route in enumerate(routes):
            traci.route.add(f"route-{i}", route)
            traci.vehicle.add(f"car-{i}", f"route-{i}", departLane="best")
        visited = {f"car-{i}": set() for i in range(len(routes))}
        arrived, teleports, collisions = set(), 0, 0
        for _ in range(1200):
            traci.simulationStep()
            arrived.update(traci.simulation.getArrivedIDList())
            teleports += traci.simulation.getStartingTeleportNumber()
            collisions += traci.simulation.getCollidingVehiclesNumber()
            for vehicle in traci.vehicle.getIDList():
                visited[vehicle].add(traci.vehicle.getRoadID(vehicle))
                assert all(math.isfinite(value) for value in traci.vehicle.getPosition(vehicle))
            if len(arrived) == len(routes):
                break
        assert arrived == set(visited)
        for i, route in enumerate(routes):
            assert set(route) <= visited[f"car-{i}"]
        assert teleports == collisions == 0
    finally:
        traci.close()
