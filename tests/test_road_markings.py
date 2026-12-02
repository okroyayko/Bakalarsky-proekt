"""Lane separators are dashed within a direction and solid between directions."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from web.geometry import _road_markings  # noqa: E402


class Node:
    def __init__(self, node_id, node_type="priority"):
        self.id = node_id
        self.node_type = node_type

    def getID(self):
        return self.id

    def getType(self):
        return self.node_type


class Lane:
    def __init__(self, shape):
        self.shape = shape

    def allows(self, vehicle_class):
        return vehicle_class == "passenger"

    def getShape(self):
        return self.shape


class Edge:
    def __init__(self, start, end, lanes):
        self.start, self.end = start, end
        self.lanes = [Lane(shape) for shape in lanes]

    def getFunction(self):
        return ""

    def getLanes(self):
        return self.lanes

    def getFromNode(self):
        return self.start

    def getToNode(self):
        return self.end


class Network:
    def __init__(self, edges, nodes):
        self.edges, self.nodes = edges, nodes

    def getEdges(self, withInternal=False):
        return self.edges

    def getNodes(self):
        return self.nodes


def point_y(shape):
    return [point[1] for point in shape]


def test_two_way_multilane_road_marks_lane_dividers_and_trims_centerline():
    a, b = Node("a", "traffic_light"), Node("b", "traffic_light")
    net = Network([
        Edge(a, b, [[(0, -4), (100, -4)], [(0, -1), (100, -1)]]),
        Edge(b, a, [[(100, 5), (0, 5)], [(100, 2), (0, 2)]]),
    ], [a, b])

    marks = _road_markings(net)
    dashed = [mark for mark in marks if mark["style"] == "dashed"]
    solid = [mark for mark in marks if mark["style"] == "solid"]
    assert len(dashed) == 2
    assert [point_y(mark["shape"])[0] for mark in dashed] == [-2.5, 3.5]
    assert [mark["shape"][0][0] for mark in dashed] == [7, 93]
    assert [mark["shape"][-1][0] for mark in dashed] == [93, 7]
    assert len(solid) == 1
    assert point_y(solid[0]["shape"]) == [0.5, 0.5]
    assert solid[0]["shape"][0][0] == 7
    assert solid[0]["shape"][-1][0] == 93


def test_one_way_road_has_no_opposing_direction_solid_centerline():
    a, b = Node("a"), Node("b")
    net = Network([Edge(a, b, [[(0, 0), (50, 0)], [(0, 3), (50, 3)]])], [a, b])
    marks = _road_markings(net)
    assert len(marks) == 1
    assert marks[0]["style"] == "dashed"
