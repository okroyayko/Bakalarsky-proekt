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
                $('#editToggle').click(); view.cx=-70;view.cy=0;view.scale=2.2;staticDirty=true;
                return true;
            })()""")
            # Click the actual canvas at the two road endpoints. Both roads
            # pass through the same point; the editor must split the crossing.
            for point in [(-110,0),(110,0),(-110*math.cos(math.pi/6),-55),(110*math.cos(math.pi/6),55)]:
                pos = await js(f"(()=>{{const r=canvas.getBoundingClientRect();const p=W2S({point[0]},{point[1]});return [r.left+p[0],r.top+p[1]];}})()")
                await cdp("Input.dispatchMouseEvent", {"type":"mousePressed","x":pos[0],"y":pos[1],"button":"left","clickCount":1})
                await cdp("Input.dispatchMouseEvent", {"type":"mouseReleased","x":pos[0],"y":pos[1],"button":"left","clickCount":1})
                await js("(async()=>{await roadCoreQueue;clearTimeout(networkApplyTimer);return true;})()")
            graph = await js("roadCoreGraph")
            print('Created nodes:', [(node['x'], node['y'], len(node['segment_ids'])) for node in graph['nodes']], flush=True)
            assert len(graph["segments"]) == 4, graph
            center = next(node for node in graph["nodes"] if len(node["segment_ids"]) == 4)
            await js(f"(async()=>{{await sendRoadAction({{type:'set_node_type',node_id:{json.dumps(center['id'])},node_type:'traffic_light'}});clearTimeout(networkApplyTimer);return true;}})()")
            await js("$('#editStatus').textContent='Test: križovatka 30° · priechody a semafory na chodníkoch';staticDirty=true")
            await asyncio.sleep(.3)
            await js("view.cx=-40;view.cy=0;view.scale=4;staticDirty=true;true")
            await asyncio.sleep(.2)
            rect = await js("(()=>{const r=canvas.getBoundingClientRect(),p=W2S(0,0);return {x:r.x+p[0]-250,y:r.y+p[1]-220,width:500,height:440,scale:1};})()")
            await screenshot("qa_oblique_30_fixed_editor_full.png")
            await screenshot("qa_oblique_30_fixed_editor.png", rect)
            await js("$('#editExit').click();true")
            await wait_for("started&&cur&&networkIncludesEdits&&!networkDirty", 40)
            await js("send({cmd:'speed',value:30});true")
            states = set()
            max_vehicles = 0
            for _ in range(120):
                frame = await js("cur?{t:cur.t,vehicles:cur.veh.size,states:cur.tls_states}:null")
                if frame:
                    states.update(frame["states"].values())
                    max_vehicles = max(max_vehicles, frame["vehicles"])
                    if frame["t"] >= 180:
                        break
                await asyncio.sleep(.2)
            await js("send({cmd:'pause'});view.cx=-40;view.cy=0;view.scale=4;staticDirty=true;true")
            await asyncio.sleep(.3)
            await screenshot("qa_oblique_30_fixed_live_full.png")
            await screenshot("qa_oblique_30_fixed_live.png", rect)
            final = await js("({time:cur.t,vehicles:cur.veh.size,pedestrians:cur.per.size,errors:qaErrors,signals:net.signals.filter(s=>s.point).length,previewSignals:roadCoreJunctions.flatMap(j=>j.signals||[]).length})")
            final.update(canvas_clicks=4, road_segments=len(graph["segments"]), angle=30,
                         signal_states=sorted(states), max_vehicles=max_vehicles)
            assert final["errors"] == [], final
            assert max_vehicles > 0 and len(states) > 1, final
            (OUT / "qa_oblique_30_report.json").write_text(json.dumps(final, indent=2), encoding="utf-8")
            print(json.dumps(final))
            await cdp("Browser.close")
    finally:
        try:
            edge.wait(timeout=5)
        except subprocess.TimeoutExpired:
            edge.kill()
        shutil.rmtree(profile, ignore_errors=True)


asyncio.run(main())
