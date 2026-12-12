"""Build/edit the village through actual headless canvas and toolbar clicks."""
import asyncio
import json
import time

from browser_session import Browser, ROOT


async def main():
    report = {"checks": [], "frames": []}
    async with Browser() as browser:
        await browser.open()
        await browser.selector("#editToggle")
        await browser.js("(async()=>{await sendRoadAction({type:'load_graph',network:{format:'krizovatka-roads',version:5,nodes:[],segments:[],road_types:[]}});$('#roadGridSnap').checked=false;$('#seedValue').value='37';$('#vehLevel').value='.3';$('#pedLevel').value='.3';return true;})()")
        await browser.selector('[data-road-preset="both"]')
        streets = [((-300,0),(300,0)),((0,-240),(0,240)),
                   ((-180,0),(-180,140)),((-180,140),(160,140)),
                   ((160,140),(160,-130)),((160,-130),(-180,-130)),
                   ((-180,-130),(-180,0)),((-180,-65),(160,-65)),
                   ((160,140),(240,200))]
        for start,end in streets:
            await browser.point(*start)
            await browser.point(*end)
            assert await browser.js("roadStart===null"), (start,end,await browser.js("$('#editStatus').textContent"))
        await browser.selector('[data-road-preset="oneway"]')
        for start,end in [((-90,140),(-90,70)),((-90,70),(0,70)),((0,105),(-90,105))]:
            await browser.point(*start)
            await browser.point(*end)
        await browser.selector('[data-tool="roundabout"]')
        for point,radius in [((0,0),24),((160,140),12)]:
            await browser.js(f"$('#roundaboutRadius').value='{radius}';true")
            await browser.point(*point)
        await browser.js("document.querySelectorAll('details').forEach(e=>e.open=true);true")
        await browser.selector('[data-tool="signal"]')
        for point in [(-180,0),(160,0),(0,140),(0,-65)]:
            await browser.point(*point)
        await browser.selector('[data-tool="crossing"]')
        for point in [(-95,-130),(75,140)]:
            await browser.point(*point)
        assert await browser.js("roadCoreGraph.nodes.filter(n=>n.type==='traffic_light').length") == 4
        report["checks"].append("canvas-built village, 2 rings, 4 signals, custom crossings")
        await browser.selector("#fitMap")
        await browser.shot("qa_village_editor.png",canvas_only=True)
        graph = await browser.js("roadCoreGraph")
        (ROOT / 'artifacts/village_browser_graph.json').write_text(json.dumps(graph,indent=2),encoding='utf-8')
        # A graph-only change used to get lost when the legacy item history
        # rebuilt the graph. Exercise the actual visible undo/redo buttons.
        await browser.selector('[data-tool="signal"]')
        await browser.point(160,0)
        assert await browser.js("roadCoreGraph.nodes.filter(n=>n.type==='traffic_light').length") == 3
        await browser.selector("#editUndo")
        await browser.js("(async()=>{await roadCoreQueue;return true;})()")
        restored = await browser.js("roadCoreGraph")
        if restored != graph:
            (ROOT/'artifacts/qa_undo_actual.json').write_text(json.dumps(restored,indent=2),encoding='utf-8')
            (ROOT/'artifacts/qa_undo_expected.json').write_text(json.dumps(graph,indent=2),encoding='utf-8')
            await browser.shot("qa_undo_failure.png")
        assert restored == graph
        await browser.selector("#editRedo")
        await browser.js("(async()=>{await roadCoreQueue;return true;})()")
        assert await browser.js("roadCoreGraph.nodes.filter(n=>n.type==='traffic_light').length") == 3
        await browser.selector("#editUndo")
        await browser.js("(async()=>{await roadCoreQueue;return true;})()")
        restored = await browser.js("roadCoreGraph")
        if restored != graph:
            (ROOT/'artifacts/qa_undo_actual.json').write_text(json.dumps(restored,indent=2),encoding='utf-8')
            (ROOT/'artifacts/qa_undo_expected.json').write_text(json.dumps(graph,indent=2),encoding='utf-8')
            await browser.shot("qa_undo_failure.png")
        assert restored == graph
        report["checks"].append("signal undo/redo preserves full canonical graph")
        await browser.selector("#editExit")
        await browser.wait("started&&!networkDirty",60)
        await browser.selector("#fitMap")
        await browser.selector('#speed [data-v="30"]')
        await browser.wait("cur&&cur.t>=300",30)
        await browser.selector("#btnPause")
        await browser.shot("qa_village_live.png",canvas_only=True)
        report['frames'].append(await browser.js("({time:cur.t,vehicles:cur.veh.size,pedestrians:cur.per.size,metrics:cur.metrics,errors:qaErrors})"))
        # Roundabout and signal closeups use the same rendered simulation.
        for name,x,y,scale in [('ring',0,0,3.8),('signal',-180,0,6),('small_ring',160,140,6)]:
            await browser.js(f"view.cx={x};view.cy={y};view.scale={scale};staticDirty=true;true")
            await browser.shot(f"qa_village_{name}.png",canvas_only=True)
        await browser.selector('[data-tab="results"]')
        assert await browser.js("$('#resultsTable').textContent.length") > 10
        await browser.shot("qa_village_results.png")
        await browser.selector('[data-tab="live"]')
        report["checks"].append("results tab renders without JavaScript errors")
        # The new example should load without depending on the base map and
        # should itself be reversible using the same button.
        await browser.selector("#editToggle")
        await browser.selector("#loadVillage")
        await browser.js("(async()=>{await roadCoreQueue;return true;})()")
        assert await browser.js("roadCoreGraph.segments.length") > 40
        await browser.selector("#fitMap")
        await browser.shot("qa_village_example.png")
        report["checks"].append("example village button and fit map")
        report['errors'] = await browser.js("qaErrors")
        assert not report['errors'], report['errors']
        assert not browser.errors, browser.errors
        (ROOT/'artifacts/qa_village_browser_report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(json.dumps(report),flush=True)


asyncio.run(main())
