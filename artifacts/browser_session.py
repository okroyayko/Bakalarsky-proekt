"""Isolated headless Edge driver for this project's localhost UI checks."""
import asyncio
import base64
import json
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]


class Browser:
    def __init__(self, port=9437):
        self.port = port
        self.serial = 0
        self.profile = None
        self.process = None
        self.socket = None
        self.errors = []

    async def __aenter__(self):
        self.profile = tempfile.mkdtemp(prefix="krizovatka-village-qa-")
        self.process = subprocess.Popen([
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--hide-scrollbars", "--remote-allow-origins=*", f"--user-data-dir={self.profile}",
            f"--remote-debugging-port={self.port}", "--window-size=1600,1080", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=1) as response:
                    targets = json.load(response)
                target = next(item for item in targets if item.get("type") == "page")
                self.socket = await websockets.connect(target["webSocketDebuggerUrl"], max_size=30_000_000)
                break
            except Exception:
                await asyncio.sleep(.2)
        if not self.socket:
            raise RuntimeError("Headless Edge did not start")
        await self.call("Page.enable")
        await self.call("Runtime.enable")
        await self.call("Page.addScriptToEvaluateOnNewDocument", {"source": "window.qaErrors=[];addEventListener('error',e=>qaErrors.push(e.message));addEventListener('unhandledrejection',e=>qaErrors.push(String(e.reason)));window.alert=m=>qaErrors.push(m);window.confirm=()=>true;"})
        return self

    async def __aexit__(self, *exc):
        try:
            if self.socket:
                await self.call("Browser.close")
                await self.socket.close()
        except Exception:
            pass
        if self.process:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if self.profile:
            shutil.rmtree(self.profile, ignore_errors=True)

    async def call(self, method, params=None):
        self.serial += 1
        serial = self.serial
        await self.socket.send(json.dumps({"id":serial,"method":method,"params":params or {}}))
        while True:
            reply = json.loads(await asyncio.wait_for(self.socket.recv(), 30))
            if reply.get("method") == "Runtime.exceptionThrown":
                self.errors.append(reply["params"])
            if reply.get("id") == serial:
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply.get("result", {})

    async def js(self, expression):
        reply = await self.call("Runtime.evaluate", {"expression":expression,"awaitPromise":True,"returnByValue":True})
        if reply.get("exceptionDetails"):
            raise RuntimeError(reply["exceptionDetails"])
        return reply.get("result", {}).get("value")

    async def wait(self, expression, seconds=30):
        for _ in range(int(seconds * 5)):
            result = await self.js(expression)
            if result:
                return result
            await asyncio.sleep(.2)
        state=await self.js("typeof editMode==='undefined'?{}:({editMode,networkDirty,networkAutoApplying,started,revision:editorRevision,errors:qaErrors,status:$('#editStatus').textContent})")
        await self.shot("qa_browser_timeout.png")
        raise RuntimeError(f"Timed out: {expression}: {state}")

    async def open(self, url="http://127.0.0.1:8162/"):
        await self.call("Page.navigate", {"url":url})
        await self.wait("typeof roadCoreGraph!=='undefined'&&roadCoreGraph&&net&&ws?.readyState===1")

    async def selector(self, selector):
        point = await self.js(f"(()=>{{const e=document.querySelector({json.dumps(selector)});e.scrollIntoView({{block:'nearest'}});const r=e.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];}})()")
        await self.click(*point)

    async def click(self, x, y):
        for event in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent", {"type":event,"x":x,"y":y,"button":"left","clickCount":1})

    async def point(self, x, y, scale=3):
        point = await self.js(f"(()=>{{const r=canvas.getBoundingClientRect();view.cx={x}-50;view.cy={y};view.scale={scale};staticDirty=true;const p=W2S({x},{y});return [r.left+p[0],r.top+p[1]];}})()")
        await self.click(*point)
        await self.js("(async()=>{await roadCoreQueue;return true;})()")

    async def shot(self, name, canvas_only=False):
        await asyncio.sleep(.2)
        params = {"format":"png","fromSurface":True,"captureBeyondViewport":False}
        if canvas_only:
            params["clip"] = await self.js("(()=>{const r=canvas.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,scale:1};})()")
        result = await self.call("Page.captureScreenshot", params)
        dest = ROOT / "artifacts" / name
        dest.write_bytes(base64.b64decode(result["data"]))
        return str(dest)
