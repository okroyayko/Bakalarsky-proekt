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
                pos=await js(f"(()=>{{const r=canvas.getBoundingClientRect();view.scale=8;view.cx={point[0]}-25;view.cy={point[1]};staticDirty=true;const p=W2S({point[0]},{point[1]});return [r.left+p[0],r.top+p[1]];}})()")
                for event in ('mousePressed','mouseReleased'):
                    await cdp('Input.dispatchMouseEvent',{'type':event,'x':pos[0],'y':pos[1],'button':'left','clickCount':1})
                await js('(async()=>{await roadCoreQueue;clearTimeout(networkApplyTimer);return true;})()')

            async def capture(label,cx=0,cy=0,scale=3):
                await js(f'view.cx={cx};view.cy={cy};view.scale={scale};editHover=null;staticDirty=true;true')
                await asyncio.sleep(.2)
                rect=await js('(()=>{const r=canvas.getBoundingClientRect();return {x:r.x+250,y:r.y+150,width:650,height:500,scale:1};})()')
                await screenshot(label+'.png',rect)

            reports=[]
            keyboard=[]
            await js('canvas.focus();true')
            for key,code,axis,sign in [('w','KeyW','cy',1),('d','KeyD','cx',1),('a','KeyA','cx',-1),('s','KeyS','cy',-1)]:
                before=await js('({cx:view.cx,cy:view.cy})')
                await cdp('Input.dispatchKeyEvent',{'type':'keyDown','key':key,'code':code})
                await asyncio.sleep(.2)
                await cdp('Input.dispatchKeyEvent',{'type':'keyUp','key':key,'code':code})
                after=await js('({cx:view.cx,cy:view.cy})')
                assert (after[axis]-before[axis])*sign>0,(key,before,after)
                keyboard.append({'key':key,'before':before,'after':after})
            for preset,expected in [('oneway',[1,0]),('both',[1,1]),('two',[2,2])]:
                counts=await js(f"(()=>{{document.querySelector('[data-road-preset={preset}]').click();return [+$('#editLanes').value,+$('#editReverseLanes').value];}})()")
                assert counts==expected,(preset,counts)
            await reset()
            await js("$('#roadEditor').classList.add('open');$('#customRoadProfile').click();true")
            await cdp('Input.insertText',{'text':'3'})
            await js("$('#editReverseLanes').focus();$('#editReverseLanes').select();true")
            await cdp('Input.insertText',{'text':'1'})
            before=await js('({cx:view.cx,cy:view.cy})')
            await cdp('Input.dispatchKeyEvent',{'type':'keyDown','key':'w','code':'KeyW'})
            await asyncio.sleep(.1)
            await cdp('Input.dispatchKeyEvent',{'type':'keyUp','key':'w','code':'KeyW'})
            assert await js('({cx:view.cx,cy:view.cy})')==before
            for point in [(-90,0),(90,0)]:await click(point)
            graph=await js('roadCoreGraph')
            used={segment['road_type'] for segment in graph['segments']}
            assert any(sum(lane['direction']=='forward' for lane in road['lanes'])==3 and sum(lane['direction']=='backward' for lane in road['lanes'])==1 for road in graph['road_types'] if road['id'] in used)
            await js('view.cx=-60;view.cy=0;view.scale=3;staticDirty=true;true')
            await asyncio.sleep(.2)
            await screenshot('qa_lane_controls.png')

            scenes=[('tight_bend',2,0,[((-60,0),(0,0)),((0,0),(-30*math.cos(math.pi/6),15))]),
                    ('visible_lane_tee',2,0,[((0,-100),(0,100)),((-90,0),(3.2,0))])]
            for label,forward,reverse,streets in scenes:
                await reset(forward,reverse)
                for i,(start,end) in enumerate(streets):
                    if label=='visible_lane_tee' and i==1:await js("$('#editLanes').value='1';true")
                    await click(start);await click(end)
                graph=await js('roadCoreGraph')
                assert len(graph['segments'])>=2,graph
                if label=='visible_lane_tee':assert any(len(n['segment_ids'])==3 for n in graph['nodes']),graph
                await capture('qa_'+label+'_editor',scale=4)
                await js('scheduleNetworkApply();true')
                await wait_for('started&&networkIncludesEdits&&!networkDirty',40)
                await js("send({cmd:'speed',value:30});true")
                await wait_for('cur&&cur.t>=60',20)
                await js("send({cmd:'pause'});true")
                await capture('qa_'+label+'_live',scale=4)
                reports.append(await js(f"({{scene:'{label}',errors:qaErrors,vehicles:cur.veh.size,time:cur.t}})"))

            for label,radius in [('tiny',8),('normal',28)]:
                await reset(1,1)
                await js(f"document.querySelector('[data-tool=roundabout]').click();$('#roundaboutRadius').value='{radius}';true")
                await click((0,0))
                await js("document.querySelector('[data-tool=road]').click();true")
                for angle in (math.radians(20),math.pi,3*math.pi/2):
                    for distance in (radius+60,radius):
                        await click((distance*math.cos(angle),distance*math.sin(angle)))
                graph=await js('roadCoreGraph')
                assert sum(len(n['segment_ids'])==3 for n in graph['nodes'])==3,graph
                await capture('qa_ring_'+label+'_editor',scale=4 if radius==8 else 3)
                await js('scheduleNetworkApply();true')
                await wait_for('started&&networkIncludesEdits&&!networkDirty',40)
                await js("send({cmd:'speed',value:30});true")
                await wait_for('cur&&cur.t>=120',25)
                await js("send({cmd:'pause'});true")
                await capture('qa_ring_'+label+'_live',scale=4 if radius==8 else 3)
                reports.append(await js(f"({{scene:'ring_{label}',errors:qaErrors,vehicles:cur.veh.size,time:cur.t}})"))
            assert all(not item['errors'] for item in reports),reports
            result={'keyboard':keyboard,'scenes':reports}
            (OUT/'qa_controls_geometry_report.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
            print(json.dumps(result))
            await cdp("Browser.close")
    finally:
        try:
            edge.wait(timeout=5)
        except subprocess.TimeoutExpired:
            edge.kill()
        shutil.rmtree(profile, ignore_errors=True)


asyncio.run(main())
