"""Keep the canvas editor controls and JavaScript wiring in sync."""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_editor_javascript_selectors_exist_in_page_markup():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'\$\("#([\w-]+)"', script))
    used.discard("tab-")  # The tab page selector appends the active tab name.
    declared = set(re.findall(r'id="([\w-]+)"', markup))
    assert used <= declared, f"Missing page controls: {sorted(used - declared)}"


def test_editor_has_asymmetric_lane_speed_and_bulldoze_controls():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'id="editLanes"' in markup and 'id="editReverseLanes"' in markup
    assert 'id="editSpeed"' in markup and 'value="delete_node"' in markup
    assert 'if(k==="move_node"){return;}' in script
    assert "format:\"krizovatka-editor\",version:2" in script
    assert 'd.format==="krizovatka-editor-v1"' in script
    assert 'value="slip_lane"' in markup
    assert 'value="slip_lane_convert"' in markup
    assert 'role:k==="slip_lane"?"slip_lane":"road"' in script
    assert 'lanes_forward:1,lanes_reverse:0,sidewalk_width:0' in script
    assert 'function convertRoadToSlipLane(p)' in script


def test_editor_uses_solid_centerline_only_for_two_way_roads_and_refreshes_live():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert 'forward>0&&reverse>0&&boundary===reverse?"solid":"dashed"' in script
    assert 'drawRoadLaneMarkings(points,forward,reverse)' in script
    assert 'networkDirty=true;staticDirty=true;rebuildSnapIndex()' in script
    assert 'point:editHover||snapRoadPoint(p)' in script
    assert "mapa bola okamžite aktualizovaná." in script


def test_sidewalks_and_waiting_areas_are_painted_over_junction_asphalt():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    junction_fill = script.index("// plocha krizovatky")
    pedestrian_fill = script.index("// Sidewalks and pedestrian waiting areas")
    crosswalk_fill = script.index("// priechody - zebra")
    assert junction_fill < pedestrian_fill < crosswalk_fill
    assert "sidewalk_areas" not in script
