"""Sustained real-time village run, sampled and photographed in the background."""
import asyncio
import json
import sys
import time

from browser_session import Browser, ROOT


async def main(minutes=80):
    report={"minutes":minutes,"samples":[],"errors":[]}
    started=time.monotonic()
    async with Browser(port=9443) as browser:
        await browser.open("http://127.0.0.1:8163/")
        await browser.selector("#editToggle")
        await browser.js("$('#seedValue').value='37';$('#vehLevel').value='.5';$('#pedLevel').value='.5';$('#controller').value='adaptive';true")
        await browser.selector("#loadVillage")
        await browser.js("(async()=>{await roadCoreQueue;return true;})()")
        await browser.selector("#editExit")
        await browser.wait("started&&!networkDirty",60)
        await browser.selector('#speed [data-v="1"]')
        await browser.selector("#fitMap")
        phase=-1
        while time.monotonic()-started < minutes*60:
            elapsed=time.monotonic()-started
            sample=await browser.js("({time:cur?.t,vehicles:cur?.veh.size,pedestrians:cur?.per.size,metrics:cur?.metrics,errors:qaErrors,series:latestSeries.length,heap:performance.memory?.usedJSHeapSize,ws:ws?.readyState,status:$('#conn').textContent})")
            sample['elapsed']=round(elapsed,1)
            report['samples'].append(sample)
            assert sample['ws']==1,sample
            assert not sample['errors'],sample
            assert sample['series']<=60,sample
            assert sample['metrics']['teleports']==0,sample
            current=int(elapsed//600)
            if current!=phase:
                phase=current
                await browser.shot(f"qa_village_soak_{phase:02d}.png",canvas_only=True)
                print(json.dumps(sample),flush=True)
            (ROOT/'artifacts/qa_village_soak_report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
            await asyncio.sleep(30)
        report['elapsed']=round(time.monotonic()-started,1)
        report['errors']=await browser.js('qaErrors')
        await browser.shot('qa_village_soak_final.png',canvas_only=True)
        (ROOT/'artifacts/qa_village_soak_report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('SOAK COMPLETE',report['elapsed'],len(report['samples']),'samples',flush=True)


asyncio.run(main(int(sys.argv[1]) if len(sys.argv)>1 else 80))
