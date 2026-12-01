"""
Zostavenie SUMO siete krizovatky.

  python network/build_network.py synthetic
  python network/build_network.py osm --osm data/map.osm

Pri OSM rezime sa sit vytvori z exportu z openstreetmap.org (Export -> .osm)
a hned sa vygeneruju aj detektory.
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sim.sumo_api import sumolib  # noqa: E402  (nastavi aj SUMO_HOME)
from network.make_detectors import write_detectors  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(cmd):
    print(">", " ".join(cmd))
    subprocess.run(cmd, check=True)


def build_synthetic(out_dir):
    d = os.path.join(ROOT, "network", "synthetic")
    net = os.path.join(out_dir, "krizovatka.net.xml")
    run([
        sumolib.checkBinary("netconvert"),
        "--node-files", os.path.join(d, "krizovatka.nod.xml"),
        "--edge-files", os.path.join(d, "krizovatka.edg.xml"),
        "--connection-files", os.path.join(d, "krizovatka.con.xml"),
        # Respect sidewalkWidth attributes in synthetic edge definitions.
        "--sidewalks.guess", "true",
        "--sidewalks.guess.max-speed", "19.5",
        "--crossings.guess", "true",
        "--walkingareas", "true",
        "--no-turnarounds", "true",
        "--tls.default-type", "static",
        "--tls.yellow.time", "3",
        "--junctions.corner-detail", "5",
        "-o", net,
    ])
    return net


def build_osm(osm_file, out_dir):
    net = os.path.join(out_dir, "krizovatka.net.xml")
    typemap = os.path.join(os.environ["SUMO_HOME"], "data", "typemap", "osmNetconvert.typ.xml")
    cmd = [
        sumolib.checkBinary("netconvert"),
        "--osm-files", osm_file,
        "--type-files", typemap,
        "--keep-edges.by-vclass", "passenger,pedestrian,bus,truck",
        "--remove-edges.isolated", "true",
        "--geometry.remove", "true",
        "--roundabouts.guess", "true",
        "--ramps.guess", "true",
        "--junctions.join", "true",
        "--junctions.join-dist", "15",
        "--tls.guess-signals", "true",
        "--tls.discard-simple", "true",
        "--tls.join", "true",
        "--tls.default-type", "static",
        "--tls.yellow.time", "3",
        "--sidewalks.guess", "true",
        "--sidewalks.guess.max-speed", "19.5",   # chodniky aj pri ceste do 70 km/h
        "--crossings.guess", "true",
        "--walkingareas", "true",
        "--no-turnarounds", "true",
        "--output.street-names", "true",
        "--edges.join", "true",
        "--junctions.corner-detail", "5",
        "-o", net,
    ]
    if not os.path.exists(typemap):
        i = cmd.index("--type-files")
        del cmd[i:i + 2]
    run(cmd)
    return net


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["synthetic", "osm"])
    ap.add_argument("--osm", help="cesta k .osm suboru (len pre rezim osm)")
    ap.add_argument("--out", help="vystupny priecinok")
    ap.add_argument("--tls", help="ID semaforu (ak je v sieti viac semaforov)")
    a = ap.parse_args()

    out_dir = a.out or os.path.join(ROOT, "network", a.mode)
    os.makedirs(out_dir, exist_ok=True)
    if a.mode == "synthetic":
        net = build_synthetic(out_dir)
    else:
        if not a.osm:
            ap.error("pre rezim osm treba zadat --osm subor")
        net = build_osm(a.osm, out_dir)

    det = write_detectors(net, os.path.join(out_dir, "detektory.add.xml"), tls_id=a.tls)
    print("siet:", net)
    print("detektory:", det)


if __name__ == "__main__":
    main()
