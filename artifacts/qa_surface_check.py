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
            await cdp("Page.addScriptToEvaluateOnNewDocument", {"source":"window.qaErrors=[];addEventListener('error',e=>qaErrors.push(e.message));window.alert=message=>qaErrors.push(message);"})
            await cdp("Page.navigate", {"url":"http://127.0.0.1:8162/"})
            await wait_for("typeof roadCoreGraph!=='undefined'&&roadCoreGraph&&net&&ws?.readyState===1")

            async def reset(forward=2,reverse=0):
                await js(f"""(async()=>{{
                    send({{cmd:'stop'}});clearTimeout(networkApplyTimer);await roadCoreReady;
                    await sendRoadAction({{type:'load_graph',network:{{format:'krizovatka-roads',version:5,nodes:[],segments:[],road_types:[]}}}});
                    net={{center:[0,0],lanes:[],junctions:[],signals:[],ped_signals:[],approaches:[]}};cur=prev=null;started=false;
                    editMode=true;$('#roadEditor').classList.remove('open');
                    $('#editLanes').value='{forward}';$('#editReverseLanes').value='{reverse}';$('#roadGridSnap').checked=false;
                    $('#seedValue').value='37';$('#controller').value='fixed';
                    document.querySelector('[data-tool=road]').click();clearTimeout(networkApplyTimer);return true;
                }})()""")

            async def click(point):
                pos=await js(f"(()=>{{const r=canvas.getBoundingClientRect();view.scale=3;view.cx={point[0]}-60;view.cy={point[1]};staticDirty=true;const p=W2S({point[0]},{point[1]});return [r.left+p[0],r.top+p[1]];}})()")
                for event in ('mousePressed','mouseReleased'):
                    await cdp('Input.dispatchMouseEvent',{'type':event,'x':pos[0],'y':pos[1],'button':'left','clickCount':1})
                await js('(async()=>{await roadCoreQueue;clearTimeout(networkApplyTimer);return true;})()')

            async def capture(label,cx=0,cy=0,scale=3):
                await js(f'view.cx={cx};view.cy={cy};view.scale={scale};editHover=null;staticDirty=true;true')
                await asyncio.sleep(.2)
                rect=await js('(()=>{const r=canvas.getBoundingClientRect();return {x:r.x+250,y:r.y+150,width:650,height:500,scale:1};})()')
                await screenshot(label+'.png',rect)

            reports=[]
            scenes=[('oneway_bend',2,0,[((-120,0),(0,0)),((0,0),(100,65))]),
                    ('oneway_cross',2,0,[((-120,0),(120,0)),((0,-100),(0,100))]),
                    ('asymmetric_cross',3,1,[((-120,0),(120,0)),((0,-100),(0,100))]),
                    ('skew_cross',2,2,[((-120,0),(120,0)),((-104,-60),(104,60))])]
            for label,forward,reverse,streets in scenes:
                await reset(forward,reverse)
                for start,end in streets:
                    await click(start);await click(end)
                assert not await js('qaErrors'),await js('qaErrors')
                await capture('qa_'+label+'_editor')
                await js('scheduleNetworkApply();true')
                await wait_for('started&&networkIncludesEdits&&!networkDirty',40)
                await js("send({cmd:'speed',value:30});true")
                seen=set()
                for _ in range(120):
                    frame=await js('cur?{t:cur.t,ids:[...cur.veh.keys()]}:null')
                    if frame:
                        seen.update(frame['ids'])
                        if frame['t']>=65 and frame['ids']:
                            break
                    await asyncio.sleep(.2)
                assert seen,label
                await js("send({cmd:'pause'});true")
                await capture('qa_'+label+'_live')
                report=await js(f"({{scene:'{label}',errors:qaErrors,editorStillOpen:editMode,vehicles:cur.veh.size,time:cur.t,segments:roadCoreGraph.segments.length}})")
                report['observed_vehicles']=len(seen)
                reports.append(report)

            await reset(1,1)
            await js("document.querySelector('[data-tool=roundabout]').click();$('#roundaboutRadius').value='12';true")
            await click((-100,0))
            await js("$('#roundaboutRadius').value='70';true")
            await click((90,0))
            graph=await js('roadCoreGraph')
            assert all(len(node['segment_ids'])==2 for node in graph['nodes']),graph
            assert all(segment['role']=='roundabout' for segment in graph['segments']),graph
            await capture('qa_bare_roundabouts',cx=25,scale=1.8)
            await js("document.querySelector('[data-tool=road]').click();true")
            for angle in (0,2*math.pi/3,4*math.pi/3):
                for radius in (70,145):
                    await click((90+radius*math.cos(angle),radius*math.sin(angle)))
            assert sum(len(node['segment_ids'])==3 for node in (await js('roadCoreGraph'))['nodes'])==3
            await js('scheduleNetworkApply();true')
            await wait_for('started&&networkIncludesEdits&&!networkDirty',40)
            await js("send({cmd:'speed',value:30});true")
            await wait_for('cur&&cur.t>=120',20)
            await js("send({cmd:'pause'});true")
            await capture('qa_custom_roundabout_live',cx=75,scale=2.2)
            reports.append(await js("({scene:'custom_roundabouts',errors:qaErrors,vehicles:cur.veh.size,time:cur.t})"))
            assert all(not item['errors'] for item in reports),reports
            (OUT/'qa_surface_report.json').write_text(json.dumps(reports,indent=2),encoding='utf-8')
            print(json.dumps(reports))
            await cdp("Browser.close")
    finally:
        try:
            edge.wait(timeout=5)
        except subprocess.TimeoutExpired:
            edge.kill()
        shutil.rmtree(profile, ignore_errors=True)


asyncio.run(main())
