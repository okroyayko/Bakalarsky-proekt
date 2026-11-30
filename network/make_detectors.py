"""
Generovanie detektorov pre semaforom riadene prijazdy.

E1  (indukcna slucka)   - 30 m pred stopcarou, reaktivny semafor (medzery medzi autami)
E1s (slucka na stopcare) - 1 m pred stopcarou, meria odchod vozidiel z kolony (adaptivny)
E2  (plosny detektor)   - poslednych 100 m pred stopcarou, meria dlzku kolony (adaptivny)
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sim.sumo_api import sumolib  # noqa: E402

E1_DIST = 30.0
E2_LEN = 100.0


def pick_tls(net, tls_id=None):
    tlss = net.getTrafficLights()
    if not tlss:
        raise RuntimeError("v sieti nie je ziadny semafor")
    if tls_id:
        return net.getTLS(tls_id)
    # ak ich je viac, berieme ten s najviac signalmi (hlavna krizovatka)
    return max(tlss, key=lambda t: len(t.getConnections()))


def controlled_vehicle_lanes(tls):
    lanes = []
    for in_lane, _out, _idx in tls.getConnections():
        if in_lane.getEdge().getFunction() != "":
            continue
        if not (in_lane.allows("passenger") or in_lane.allows("bus") or in_lane.allows("truck")):
            continue
        if in_lane not in lanes:
            lanes.append(in_lane)
    return lanes


def write_detectors(net_file, out_file, tls_id=None):
    net = sumolib.net.readNet(net_file)
    tls = pick_tls(net, tls_id)
    rows = []
    for lane in controlled_vehicle_lanes(tls):
        lid = lane.getID()
        length = lane.getLength()
        e1_pos = max(0.5, length - E1_DIST)
        e2_len = min(E2_LEN, length - 1.0)
        e2_pos = max(0.0, length - 0.5 - e2_len)
        rows.append(f'    <inductionLoop id="e1_{lid}" lane="{lid}" pos="{e1_pos:.2f}" period="60" file="NUL"/>')
        rows.append(f'    <inductionLoop id="e1s_{lid}" lane="{lid}" pos="{max(0.5, length - 1.0):.2f}" period="60" file="NUL"/>')
        rows.append(f'    <laneAreaDetector id="e2_{lid}" lane="{lid}" pos="{e2_pos:.2f}" length="{e2_len:.2f}" '
                    f'period="60" file="NUL" timeThreshold="1" speedThreshold="1.39" jamThreshold="10"/>')
    with open(out_file, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write(f"<!-- detektory pre semafor {tls.getID()} (vygenerovane make_detectors.py) -->\n")
        f.write("<additional>\n")
        f.write("\n".join(rows))
        f.write("\n</additional>\n")
    return out_file


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("net")
    ap.add_argument("--out", default=None)
    ap.add_argument("--tls", default=None)
    a = ap.parse_args()
    out = a.out or os.path.join(os.path.dirname(a.net), "detektory.add.xml")
    print(write_detectors(a.net, out, a.tls))
