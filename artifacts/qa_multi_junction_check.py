"""Run against a separate localhost server; uses an isolated headless Edge."""
import asyncio
import base64
import json
import math
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts"


async def main():
    profile = tempfile.mkdtemp(prefix="krizovatka-skew-qa-")
    edge = subprocess.Popen([
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--hide-scrollbars", "--remote-allow-origins=*", f"--user-data-dir={profile}",
        "--remote-debugging-port=9437", "--window-size=1600,1000", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(70):
            try:
                with urllib.request.urlopen("http://127.0.0.1:9437/json/list", timeout=1) as response:
                    targets = json.load(response)
                break
            except Exception:
                await asyncio.sleep(.2)
        target = next(item for item in targets if item.get("type") == "page")
        async with websockets.connect(target["webSocketDebuggerUrl"], max_size=30_000_000) as socket:
            serial = 0
            async def cdp(method, params=None):
                nonlocal serial
                serial += 1
                call_id = serial
                await socket.send(json.dumps({"id":call_id, "method":method, "params":params or {}}))
                while True:
                    message = json.loads(await asyncio.wait_for(socket.recv(), 30))
                    if message.get("id") == call_id:
                        if "error" in message:
                            raise RuntimeError(message["error"])
                        return message.get("result", {})

            async def js(expression):
                result = await cdp("Runtime.evaluate", {"expression":expression, "awaitPromise":True, "returnByValue":True})
                if result.get("exceptionDetails"):
                    raise RuntimeError(result["exceptionDetails"])
                return result.get("result", {}).get("value")

            async def wait_for(expression, seconds=25):
                for _ in range(int(seconds * 5)):
                    value = await js(expression)
                    if value:
                        return value
                    await asyncio.sleep(.2)
                raise RuntimeError(f"Timed out: {expression}")

            async def screenshot(name, clip=None):
                params = {"format":"png", "fromSurface":True, "captureBeyondViewport":False}
                if clip:
                    params["clip"] = clip
                shot = await cdp("Page.captureScreenshot", params)
                (OUT / name).write_bytes(base64.b64decode(shot["data"]))

            await cdp("Page.enable")
            await cdp("Runtime.enable")
            await cdp("Page.addScriptToEvaluateOnNewDocument", {"source": "window.qaErrors=[];addEventListener('error',e=>qaErrors.push(e.message));window.alert=message=>qaErrors.push(message);"})
            await cdp("Page.navigate", {"url":"http://127.0.0.1:8162/"})
            await wait_for("typeof roadCoreGraph!=='undefined'&&roadCoreGraph&&net&&ws?.readyState===1")
            await js("""(async()=>{
                await roadCoreReady;
                await sendRoadAction({type:'load_graph',network:{format:'krizovatka-roads',version:5,nodes:[],segments:[],road_types:[]}});
                net={center:[0,0],lanes:[],junctions:[],signals:[],ped_signals:[],approaches:[]};
                $('#editLanes').value='2';$('#editReverseLanes').value='2';$('#roadGridSnap').checked=false;
                $('#seedValue').value='37';$('#controller').value='fixed';
                $('#editToggle').click();staticDirty=true;
                return true;
            })()""")
            streets = [((-420,0),(420,0)),((-210,-150),(-210,200)),
                       ((-125,-72.5),(126,72.5)),((210,160),(210,0)),
                       ((-210,200),(210,160)),((-315,-120),(-315,120))]
            # Pan for each endpoint so that the editor panel never catches a
            # canvas click. Test the same click path used by a person drawing.
            for start,end in streets:
                for point in (start,end):
                    pos = await js(f"(()=>{{const r=canvas.getBoundingClientRect();view.scale=2;view.cx={point[0]}-70;view.cy={point[1]};staticDirty=true;const p=W2S({point[0]},{point[1]});return [r.left+p[0],r.top+p[1]];}})()")
                    await cdp("Input.dispatchMouseEvent", {"type":"mousePressed","x":pos[0],"y":pos[1],"button":"left","clickCount":1})
                    await cdp("Input.dispatchMouseEvent", {"type":"mouseReleased","x":pos[0],"y":pos[1],"button":"left","clickCount":1})
                    await js("(async()=>{await roadCoreQueue;clearTimeout(networkApplyTimer);return true;})()")
                await js("sendRoadAction({type:'cancel'})")
            graph = await js("roadCoreGraph")
            print('Created nodes:', [(node['x'], node['y'], len(node['segment_ids'])) for node in graph['nodes']], flush=True)
            junctions = [node for node in graph['nodes'] if len(node['segment_ids']) >= 3]
            assert sorted(len(node['segment_ids']) for node in junctions) == [3,4,4,4], graph
            for node in junctions:
                await js(f"(async()=>{{await sendRoadAction({{type:'set_node_type',node_id:{json.dumps(node['id'])},node_type:'traffic_light'}});clearTimeout(networkApplyTimer);return true;}})()")
            await js("$('#editStatus').textContent='Test: 6 ciest · 4 prepojené križovatky';view.cx=0;view.cy=40;view.scale=1.2;staticDirty=true;true")
            await asyncio.sleep(.2)
            await js("$('#roadEditor').classList.remove('open');true")
            rect = await js("(()=>{const r=canvas.getBoundingClientRect();return {x:r.x,y:r.y+70,width:r.width,height:r.height-130,scale:1};})()")
            await screenshot("qa_multi_junction_editor.png",rect)
            data = await js("({format:'krizovatka-editor',version:3,items:editItems,network:roadCoreGraph})")
            (OUT/'qa_multi_junction_map.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
            await js("$('#editExit').click();true")
            await wait_for("started&&cur&&networkIncludesEdits&&!networkDirty", 40)
            await js("send({cmd:'speed',value:30});true")
            states = set()
            max_vehicles = 0
            seen = set()
            per_junction = {}
            for _ in range(220):
                frame = await js("cur?{t:cur.t,vehicles:cur.veh.size,states:cur.tls_states}:null")
                if frame:
                    visible = await js("cur?[...cur.veh.values()].map(v=>({id:v[0],x:v[1],y:v[2]})):[]")
                    for vehicle in visible:
                        for node in junctions:
                            if math.hypot(vehicle['x']-node['x'],vehicle['y']-node['y']) < 40:
                                per_junction.setdefault(node['id'],set()).add(vehicle['id'])
                        seen.add(vehicle['id'])
                    states.update(frame["states"].values())
                    max_vehicles = max(max_vehicles, frame["vehicles"])
                    if frame["t"] >= 300 and len(per_junction)==4:
                        break
                await asyncio.sleep(.2)
            await js("send({cmd:'pause'});view.cx=0;view.cy=40;view.scale=1.2;staticDirty=true;true")
            await asyncio.sleep(.3)
            await screenshot("qa_multi_junction_live_full.png")
            await screenshot("qa_multi_junction_live.png",rect)
            for label,point in [('right_angle',(-210,0)),('skew',(0,0)),('t_junction',(210,0)),('bend_left',(-210,200)),('bend_right',(210,160))]:
                await js(f"view.cx={point[0]};view.cy={point[1]};view.scale=3;staticDirty=true;true")
                await asyncio.sleep(.2)
                detail = await js("(()=>{const r=canvas.getBoundingClientRect(),p=W2S(view.cx,view.cy);return {x:r.x+p[0]-230,y:r.y+p[1]-170,width:460,height:340,scale:1};})()")
                await screenshot(f'qa_multi_{label}.png',detail)
            final = await js("({time:cur.t,vehicles:cur.veh.size,pedestrians:cur.per.size,errors:qaErrors,signals:net.signals.filter(s=>s.point).length,previewSignals:roadCoreJunctions.flatMap(j=>j.signals||[]).length})")
            final.update(canvas_clicks=len(streets)*2, drawn_roads=len(streets), junctions=len(junctions),
                         road_segments=len(graph["segments"]), observed_vehicles=len(seen),
                         vehicles_near_each_junction={node:len(ids) for node,ids in per_junction.items()},
                         signal_states=sorted(states), max_vehicles=max_vehicles)
            assert final["errors"] == [], final
            assert max_vehicles > 0 and len(states) > 1 and len(per_junction)==4, final
            (OUT / "qa_multi_junction_report.json").write_text(json.dumps(final, indent=2), encoding="utf-8")
            print(json.dumps(final))
            await cdp("Browser.close")
    finally:
        try:
            edge.wait(timeout=5)
        except subprocess.TimeoutExpired:
            edge.kill()
        shutil.rmtree(profile, ignore_errors=True)


asyncio.run(main())
