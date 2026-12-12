"""Deterministic geometry sweep over mixed widths, angles and road directions."""
import json
import math
import random
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from roads.editor import Editor
from roads.model import Network,RoadType
from roads.surfaces import network_surfaces,connection_paths,_contains,_crosses_itself


def main(count=1000):
    rng=random.Random(437)
    failures=[]
    started=time.monotonic()
    for seed in range(count):
        graph=Network()
        center=graph.add_node((0,0))
        number=rng.choice([2,3,4])
        while True:
            angles=sorted(rng.uniform(0,math.tau) for _ in range(number))
            if min((angles[(i+1)%number]-angle)%math.tau for i,angle in enumerate(angles))>math.radians(16):
                break
        for angle in angles:
            forward,reverse=rng.choice([(1,0),(0,1),(1,1),(2,2),(3,1),(1,3),(4,4)])
            road=RoadType.from_lane_counts(forward,reverse,sidewalk_width=rng.choice([0,1.5,2.5,4]))
            graph.road_types[road.id]=road
            length=rng.uniform(80,200)
            end=graph.add_node((length*math.cos(angle),length*math.sin(angle)))
            start,end=(center,end) if rng.random()<.5 else (end,center)
            direction=((end.x-start.x)/3,(end.y-start.y)/3)
            graph.add_segment(start.id,end.id,direction,direction,road.id)
        surfaces=network_surfaces(Editor(graph))
        paths=connection_paths(graph,surfaces)
        patch=surfaces['junctions'][0]
        problem=[]
        if _crosses_itself(patch['surface']):problem.append('asphalt self crossing')
        if _crosses_itself(patch['sidewalkSurface']):problem.append('curb self crossing')
        for key,path in paths.items():
            for point in path:
                if not all(math.isfinite(x) for x in point):problem.append('nonfinite path')
                if not _contains(patch['surface'],point):
                    problem.append('path outside junction')
                    break
        if problem:
            failures.append({'seed':seed,'problems':sorted(set(problem)),'network':graph.to_dict()})
        if (seed+1)%100==0:print(seed+1,'cases',len(failures),'failures',round(time.monotonic()-started,1),'s',flush=True)
    result={'cases':count,'seconds':round(time.monotonic()-started,2),'failures':failures}
    (ROOT/'artifacts/qa_geometry_matrix.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print('done',count,'failures',len(failures),flush=True)


main(int(sys.argv[1]) if len(sys.argv)>1 else 1000)
