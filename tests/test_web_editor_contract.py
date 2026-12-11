"""Keep the canvas editor controls and JavaScript wiring in sync."""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_controller_menu_includes_map_timing_mode():
    from web.server import api_config

    assert api_config()["controllers"]["manual"] == "Vlastný pevný plán"


def test_editor_javascript_selectors_exist_in_page_markup():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'\$\("#([\w-]+)"', script))
    used.discard("tab-")  # The tab page selector appends the active tab name.
    declared = set(re.findall(r'id="([\w-]+)"', markup))
    assert used <= declared, f"Missing page controls: {sorted(used - declared)}"


def test_live_page_exposes_repeatable_seed_and_teleport_metric():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'id="seedValue" type="number" min="1" max="2147483647" step="1" placeholder="náhodné"' in markup
    assert 'id="seedRandom"' in markup and "Prázdne = nový náhodný beh" in markup
    assert "seed," in script and "Semeno posledného behu" in script
    assert 'id="mTeleports"' in markup and '$("#mTeleports").textContent = k.teleports ?? 0' in script


def test_live_metrics_can_be_exported_as_a_csv_matching_the_chart_window():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'id="btnCsv"' in markup and "function downloadMetricsCsv()" in script
    assert 'm.series.slice(-60)' in script
    assert 'join(";")' in script and 'avg_vehicle_wait_s' in script


def test_editor_has_asymmetric_lane_speed_and_bulldoze_controls():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'id="editLanes"' in markup and 'id="editReverseLanes"' in markup
    assert 'id="editSpeed"' in markup and 'value="delete_node"' in markup
    assert 'if(k==="move_node"){return;}' in script
    assert "format:\"krizovatka-editor\",version:3,items:editItems,network:roadCoreGraph" in script
    assert 'type:"load_graph",network:d.network' in script
    assert 'd.format==="krizovatka-editor-v1"' in script
    assert 'value="slip_lane"' in markup
    assert 'value="slip_lane_convert"' in markup
    assert 'role:k==="slip_lane"?"slip_lane":"road"' in script
    assert 'lanes_forward:1,lanes_reverse:0,sidewalk_width:0' in script
    assert 'function convertRoadToSlipLane(p)' in script


def test_road_palette_and_graph_inspector_are_wired_to_canvas_tools():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    for preset in ("two", "four", "oneway", "avenue"):
        assert f'data-road-preset="{preset}"' in markup
    for tool in ("road", "upgrade", "move_node", "lane_connection", "crossing", "signal", "delete"):
        assert f'data-tool="{tool}"' in markup
    assert 'type:"set_node_type",node_id:selectedRoadNode' in script
    assert 'type:"connect_lanes",node_id:hit.node.nodeId' in script
    assert 'distanceToPolyline(p,lane.path||[lane.point])' in script
    assert '"path": [list(point) for point in path]' in (ROOT / "roads/render.py").read_text(encoding="utf-8")
    assert 'Povolené spojenia pre fázy' in script
    assert '"connections": [connection.to_dict()' in (ROOT / "roads/render.py").read_text(encoding="utf-8")


def test_editor_keeps_roads_flat_and_uses_graph_snapping():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    styles = (ROOT / "web/static/style.css").read_text(encoding="utf-8")
    assert 'start_elevation:0,elevation:0,structure:"ground"' in script
    assert 'point:snapRoadPoint(p,roadStart),snap_radius:lastSnap?snapRadiusForView():0,...settings' in script
    assert 'data-tool="elevation"' not in markup
    assert 'id="editStartElevation"' not in markup
    assert '<details class="editor-advanced">' in markup
    assert 'id="editExit"' in markup
    assert 'Všetky cesty sa vytvárajú na jednej úrovni.' in markup
    assert 'data-tool="road" class="selected"' in markup
    assert 'data-road-preset="eight">Diaľnica 8 + 8' in markup
    assert '<option value="8">8</option>' in markup
    assert 'eight:[8,8,3,"car","car"]' in script
    assert '.edit-toggle.editor-open { left:290px; }' in styles


def test_editor_uses_solid_centerline_only_for_two_way_roads_and_refreshes_live():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert 'forward>0&&reverse>0&&boundary===forward?"solid":"dashed"' in script
    assert 'drawRoadLaneMarkings(points,forward,reverse)' in script
    assert 'networkDirty=true;staticDirty=true;rebuildSnapIndex()' in script
    assert 'point:snapRoadPoint(p,roadStart),snap_radius:lastSnap?snapRadiusForView():0,...settings' in script
    assert "mapa sa automaticky zostavuje." in script


def test_editor_road_shoulders_use_rounded_ribbons_and_hubs_cover_seams():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    start = script.index("function drawEditItems()")
    end = script.index("// --------------------------------------------------------------- spravy", start)
    renderer = script[start:end]
    assert 'roadWidth+2*sidewalk' in renderer
    assert 'round_start:o.roundStart,round_end:o.roundEnd' in renderer
    assert 'strokeLaneShape(ctx,{shape:points,round_start:o.roundStart,round_end:o.roundEnd}' in renderer
    roads = renderer.index('o.kind!=="road"?"#343a40"')
    junction_fill = renderer.index("// Draw the asphalt hub after road shoulders")
    assert roads < junction_fill
    assert 'ctx.lineCap="round";ctx.lineJoin="round"' not in renderer
    assert "offsetRoadPath(points,side*(roadWidth/2+sidewalk/2))" not in renderer


def test_walkways_fill_junction_gaps_and_crosswalks_draw_narrow_bars():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    sidewalk_fill = script.index("// Edge sidewalks sit under roads")
    road_fill = script.index('const roads = net.lanes.filter')
    junction_fill = script.index("// plocha krizovatky")
    graph_sidewalk_fill = script.index("// Fill the complete outside curb footprint")
    walkingarea_fill = script.index("// Fill pedestrian corners")
    road_surface_overlay = script.index("// SUMO walkingarea polygons can extend across the carriageway")
    graph_asphalt_fill = script.index("// Restore the graph-derived junction asphalt")
    crosswalk_fill = script.index("// Paint narrow zebra bars")
    assert sidewalk_fill < road_fill < junction_fill < walkingarea_fill < graph_sidewalk_fill < road_surface_overlay < graph_asphalt_fill < crosswalk_fill
    assert "strokeLaneShape(g, l, COLORS.asphalt, l.width + 0.1)" in script[road_surface_overlay:graph_asphalt_fill]
    assert "drawCrosswalkMarking({points:[first,last],halfWidth:depth/2},g)" in script
    assert "context.lineWidth=Math.min(px(.45),px(span))" in script
    assert "sidewalk_areas" not in script


def test_junction_curves_are_not_stroked_as_sidewalk_over_asphalt():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert "sidewalk gray here paints a false curb" in script
    assert 'for(const curve of junction.corners||[])' not in script


def test_editor_paints_all_road_asphalt_after_road_edges():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    overlay = script[script.index("function drawEditItems()"):
                     script.index("// --------------------------------------------------------------- spravy")]
    edges = overlay.index("// Paint every road edge first.")
    asphalt = overlay.index("// Then lay down all carriageways over those edges")
    markings = overlay.index("drawRoadLaneMarkings(points,forward,reverse)")
    hub = overlay.index("// Draw the asphalt hub after road shoulders")
    assert edges < asphalt < markings < hub


def test_road_direction_arrows_are_centered_inside_their_lanes():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert "function drawLaneArrow(points,forward,lanesForward=1,lanesReverse=1,laneWidth=3.2)" in script
    assert "const dividerOffset=-total*laneWidth/2+forwardCount*laneWidth" in script
    assert "const laneOffset=dividerOffset+(forward?-1:1)*laneWidth/2" in script
    assert "drawLaneArrow(points,true,forward,reverse)" in script
    assert "drawLaneArrow(points,false,forward,reverse)" in script


def test_compiled_editor_geometry_receives_graph_junction_patches():
    server = (ROOT / "web/server.py").read_text(encoding="utf-8")
    geometry = (ROOT / "web/geometry.py").read_text(encoding="utf-8")
    assert "editor_graph=workspace.get(\"graph\") if workspace else None" in server
    assert '"graph_junctions": graph_junctions' in geometry


def test_road_changes_are_applied_while_editor_remains_open():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert "function scheduleNetworkApply()" in script
    assert "if(changed){editorRevision++;networkDirty=true;staticDirty=true;rebuildSnapIndex();scheduleNetworkApply();}" in script
    assert "networkAutoApplying=true" in script


def test_road_snap_preview_uses_server_graph_and_matching_world_radius():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    server = (ROOT / "web/server.py").read_text(encoding="utf-8")
    assert '"network": editor.network.to_dict(), "snap_radius": config.SNAP_RADIUS' in server
    assert '"snap_radius_max": config.MAX_SNAP_RADIUS' in server
    assert "roadSnapRadius=data.snap_radius" in script
    assert "roadSnapMaxRadius=data.snap_radius_max" in script
    assert "function rebuildSnapIndex(){editorSnapCells=new Map();editorSnapNodeCells=new Map();const graph=roadCoreGraph" in script
    assert "function snapRadiusForView(){return Math.min(roadSnapMaxRadius,Math.max(.5,14/Math.max(.05,view.scale)));}" in script
    assert "function snapRoadPoint(p,anchor=roadStart){\n const threshold=snapRadiusForView()" in script
    assert 'point:snapRoadPoint(p,roadStart),snap_radius:lastSnap?snapRadiusForView():0' in script


def test_road_builder_has_optional_grid_and_circle_guides():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'id="roadGridSnap"' in markup and 'id="roadGridSize"' in markup
    assert 'id="roadCircleGuide"' in markup
    assert 'localStorage.setItem("road-editor-grid-snap"' in script
    assert 'const gridEnabled=editMode&&["road","slip_lane"].includes($("#editKind").value)&&$("#roadGridSnap")?.checked' in script
    assert 'Math.round(p[0]/size)*size,Math.round(p[1]/size)*size' in script
    assert 'ctx.arc(center[0],center[1],radius,0,Math.PI*2)' in script
    assert 'style.css?v=15' in markup and 'app.js?v=50' in markup


def test_bus_and_bicycle_road_profiles_are_exclusive_and_visually_marked():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'data-road-preset="busway"' in markup
    assert 'id="editForwardOuterKind"' in markup and 'id="editBackwardOuterKind"' in markup
    assert 'forward_outer_kind:$("#editForwardOuterKind").value' in script
    assert 'backward_outer_kind:$("#editBackwardOuterKind").value' in script
    assert 'drawDedicatedLaneMarkings(points,o.laneKindsForward,o.laneKindsReverse)' in script
    assert '"bus_lane","bicycle_lane"' in script


def test_lane_turn_tool_draws_active_and_disabled_turn_arrows_for_selected_lane():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    renderer = (ROOT / "roads/render.py").read_text(encoding="utf-8")
    assert 'function drawLaneTurnArrow(junction,connection,enabled,index)' in script
    assert 'candidates.filter(item=>item.in_lane===selectedLaneStart.lane.key)' in script
    assert 'enabled?"#16a34a":"#ef4444"' in script
    assert '"automaticConnections": [connection.to_dict()' in renderer
    assert 'selectedLaneStart=null' in script
    assert 'function laneTurnArrowDistance(point,junction,connection,index)' in script
    assert 'e.stopImmediatePropagation();sendRoadAction({type:"connect_lanes"' in script


def test_crosswalk_tool_edits_graph_and_renders_graph_crossings():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    assert 'data-tool="crossing"' in markup
    assert 'type:"toggle_crosswalk_at",segment_id:road.segmentId,point:road.point' in script
    assert "roadCoreCrossings=data.crossings||[]" in script
    assert "drawCrosswalkMarking(crossing)" in script
    assert 'l.kind !== "crossing" || (editMode && networkDirty)' in script
    assert '"crossings": crosswalk_items(editor)' in (ROOT / "roads/input.py").read_text(encoding="utf-8")


def test_lane_connector_hit_tests_actual_road_lane_geometry():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    renderer = (ROOT / "roads/render.py").read_text(encoding="utf-8")

    assert "function distanceToPolyline(point, shape)" in script
    assert "distanceToPolyline(p,lane.path||[lane.point])" in script
    assert '"path": [list(point) for point in path]' in renderer


def test_websocket_busy_refusal_stops_retry_loop_and_allows_manual_retry():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    server = (ROOT / "web/server.py").read_text(encoding="utf-8")

    assert "let reconnectTimer = null, reconnectBlocked = false, reconnectDelay = 2500" in script
    assert "if (reconnectBlocked && !force) return" in script
    assert 'serverMessage.includes("Server už používa iné okno")' in script
    assert "pendingStart = command; connect(true)" in script
    assert "Server už používa iné okno prehliadača." in server


def test_signal_tools_write_to_graph_and_legacy_markers_are_discarded_after_import():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert 'type:"set_node_type",node_id:nearest.id,node_type:nearest.type==="traffic_light"?"priority":"traffic_light"' in script
    assert 'type:"toggle_ped_signal",node_id:nearest.id' in script
    assert 'limit=Math.min(60,24/Math.max(.05,view.scale))' in script
    assert 'graphOwnedLegacyItems=new Set(["crossing","signal","ped_signal","lane_connection","intersection"])' in script
    assert 'import_legacy_controls(editor, items)' in (ROOT / "roads/input.py").read_text(encoding="utf-8")
    assert 'type:"load_graph",network:roadCoreGraph,items:editItems' in script
    assert "drawGraphSignalPreview()" in script
    assert "if(graphChanged&&!itemChanged){editorRevision++;networkDirty=true;staticDirty=true;scheduleNetworkApply();}" in script


def test_static_map_draws_generated_lane_styles_without_gutters():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    assert "net.road_markings || []" in script
    assert "l.width + 0.4" in script and "l.width + 0.1" in script
    assert 'const dash = Math.max(3, px(2.2))' in script
    assert "isJunction(points[0])?7:0" in script
    assert "function strokeLaneShape(g, lane, color, width)" in script
    assert 'g.lineCap = "butt";' in script
    assert "lane.round_start" in script and "lane.round_end" in script


def test_static_map_does_not_render_sumos_triangular_dead_end_shapes():
    geometry = (ROOT / "web/geometry.py").read_text(encoding="utf-8")
    assert 'if n.getType() == "dead_end":' in geometry


def test_map_overview_mode_supports_mouse_and_keyboard_navigation_without_editing():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    markup = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    styles = (ROOT / "web/static/style.css").read_text(encoding="utf-8")

    assert 'id="map" tabindex="0"' in markup
    assert 'id="overviewToggle"' in markup
    assert '$("#overviewToggle").onclick=()=>setOverviewMode(!overviewMode)' in script
    assert 'canvas.focus({ preventScroll: true });' in script
    assert 'canvas.addEventListener("click", event => { if (overviewMode)' in script
    assert 'if (e.button !== 0 || (editMode && !overviewMode)) return;' in script
    assert 'KeyA: "left", KeyD: "right", KeyW: "up", KeyS: "down"' in script
    assert 'arrowleft: "left", a: "left", arrowright: "right", d: "right"' in script
    assert 'arrowup: "up", w: "up", arrowdown: "down", s: "down"' in script
    assert 'window.addEventListener("keyup"' in script and 'window.addEventListener("blur", clearMapPanKeys)' in script
    navigation = script[script.index("function mapNavigationKey(event)"):script.index("function animateMapPan(time)")]
    assert '$("#tab-live").classList.contains("active")' in navigation
    assert '/^(INPUT|SELECT|TEXTAREA)$/' in navigation
    assert 'document.activeElement !== canvas' not in navigation
    assert '.overview-toggle.active' in styles and '#map.overview-mode' in styles


def test_live_road_overlay_is_painted_under_vehicles_and_signals():
    script = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    render = script[script.index("function render() {"):script.index("function stateColor(")]

    assert render.index("drawEditItems();") < render.index("drawSignals(")
    assert render.index("drawSignals(") < render.index("drawVehicles(a)")
    assert render.index("drawVehicles(a)") < render.index("drawPersons(a)")


def test_editor_close_control_stays_compact_and_visible_on_small_screens():
    styles = (ROOT / "web/static/style.css").read_text(encoding="utf-8")
    assert "@media (max-width: 500px)" in styles
    assert ".edit-toggle.editor-open { left:auto; right:12px; z-index:6; width:40px;" in styles
    assert '.edit-toggle.editor-open::after { content:"×";' in styles
