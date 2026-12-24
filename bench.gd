extends SceneTree
# Godot Auto-Healer benchmark runner. Loads the project's main scene (or --scene=),
# samples frame times and engine monitors, writes JSON to --out=.
# godot --path <project> --script bench.gd -- --seconds=10 --out=/tmp/r.json

const WARMUP := 2.0
const TIMES := {
	"process_ms": Performance.TIME_PROCESS,
	"physics_ms": Performance.TIME_PHYSICS_PROCESS,
}
const COUNTS := {
	"nodes": Performance.OBJECT_NODE_COUNT,
	"orphan_nodes": Performance.OBJECT_ORPHAN_NODE_COUNT,
	"objects": Performance.OBJECT_COUNT,
	"draw_calls": Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME,
	"primitives": Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME,
	"vram_mb": Performance.RENDER_VIDEO_MEM_USED,
	"static_mem_mb": Performance.MEMORY_STATIC,
}

var seconds := 10.0
var out_path := ""
var scene_path := ""
var elapsed := 0.0
var last_us := 0
var load_ms := 0.0
var failed := ""
var frame_ms: Array = []
var acc: Dictionary = {}


func _initialize() -> void:
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--seconds="):
			seconds = a.substr(10).to_float()
		elif a.begins_with("--out="):
			out_path = a.substr(6)
		elif a.begins_with("--scene="):
			scene_path = a.substr(8)
	if scene_path == "":
		scene_path = str(ProjectSettings.get_setting("application/run/main_scene", ""))
	var t0 := Time.get_ticks_usec()
	var ps = load(scene_path) if scene_path != "" else null
	if ps == null:
		failed = "Could not load scene '%s'" % scene_path
		return
	var scene: Node = ps.instantiate()
	root.add_child(scene)
	# Without this, change_scene_to_file() cannot remove the first scene (a menu
	# would stay on top of the level it loads).
	current_scene = scene
	load_ms = (Time.get_ticks_usec() - t0) / 1000.0
	last_us = Time.get_ticks_usec()


func _process(delta: float) -> bool:
	if failed != "":
		_write()
		return true
	var now := Time.get_ticks_usec()
	var dt := (now - last_us) / 1000.0
	last_us = now
	elapsed += delta
	if elapsed < WARMUP:
		# Uncap FPS; repeated during warmup in case the game turns it back on.
		DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)
		Engine.max_fps = 0
		return false
	frame_ms.append(dt)
	if frame_ms.size() % 5 == 0:
		_sample()
	if elapsed >= WARMUP + seconds:
		_write()
		return true
	return false


func _sample() -> void:
	for k in TIMES:
		_add(k, Performance.get_monitor(TIMES[k]) * 1000.0)
	for k in COUNTS:
		var v: float = Performance.get_monitor(COUNTS[k])
		_add(k, v / 1048576.0 if k.ends_with("_mb") else v)


func _add(k: String, v: float) -> void:
	if not acc.has(k):
		acc[k] = []
	acc[k].append(v)


func _stats(arr: Array) -> Dictionary:
	if arr.is_empty():
		return {"avg": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
	var s := arr.duplicate()
	s.sort()
	var sum := 0.0
	for v in s:
		sum += v
	var n := s.size()
	return {
		"avg": sum / n,
		"p50": s[int(n * 0.50)],
		"p95": s[min(int(n * 0.95), n - 1)],
		"p99": s[min(int(n * 0.99), n - 1)],
		"max": s[n - 1],
	}


# Runs once, after sampling, so it does not affect the timings. It lists what is
# in the tree when the run ends; draw calls here are an estimate (one per surface).
func _inventory() -> Dictionary:
	var objects := {}
	var textures := {}
	var faces := {}
	var stack: Array = [root]
	while not stack.is_empty():
		var n: Node = stack.pop_back()
		stack.append_array(n.get_children())
		var mesh: Mesh = null
		var copies := 1
		if n is MeshInstance3D:
			mesh = n.mesh
		elif n is MultiMeshInstance3D and n.multimesh:
			mesh = n.multimesh.mesh
			copies = n.multimesh.visible_instance_count
			if copies < 0:
				copies = n.multimesh.instance_count
		if mesh == null or not n.is_visible_in_tree():
			continue
		if not faces.has(mesh):
			faces[mesh] = mesh.get_faces().size() / 3
		var key := mesh.resource_path
		if key == "":
			key = str(n.name).rstrip("0123456789")
		if not objects.has(key):
			objects[key] = {"name": key, "example": str(n.get_path()), "count": 0, "draws": 0, "triangles": 0}
		var o: Dictionary = objects[key]
		o["count"] += copies
		o["draws"] += mesh.get_surface_count()
		o["triangles"] += faces[mesh] * copies
		for i in mesh.get_surface_count():
			var mat: Material = n.material_override
			if mat == null:
				mat = n.get_surface_override_material(i) if n is MeshInstance3D else null
			if mat == null:
				mat = mesh.surface_get_material(i)
			if mat == null:
				continue
			for p in mat.get_property_list():
				var t = mat.get(p["name"])
				if t is Texture2D and not textures.has(t):
					var img: Image = t.get_image()
					textures[t] = {"name": t.resource_path if t.resource_path != "" else "(made in code)",
						"size": "%dx%d" % [t.get_width(), t.get_height()],
						"mb": img.get_data().size() / 1048576.0 if img else 0.0, "used_by": key}
	return {"objects": _top(objects.values(), "draws"), "triangles": _top(objects.values(), "triangles"),
		"textures": _top(textures.values(), "mb")}


func _top(items: Array, by: String) -> Array:
	items.sort_custom(func(a, b): return a[by] > b[by])
	return items.slice(0, 10)


func _write() -> void:
	var res := {
		"ok": failed == "",
		"error": failed,
		"scene": scene_path,
		"godot": Engine.get_version_info().get("string", ""),
		"headless": DisplayServer.get_name() == "headless",
		"renderer": RenderingServer.get_current_rendering_method(),
		"load_ms": load_ms,
	}
	if failed == "":
		var s := _stats(frame_ms)
		var hitches := 0
		for f in frame_ms:
			if f > maxf(s["p50"] * 2.0, 33.3):
				hitches += 1
		res["frames"] = frame_ms.size()
		res["frame_ms"] = s
		res["fps_avg"] = 1000.0 / s["avg"] if s["avg"] > 0.0 else 0.0
		res["hitches"] = hitches
		var m := {}
		for k in acc:
			m[k] = _stats(acc[k])
		res["monitors"] = m
		res["heavy"] = _inventory()
	var f := FileAccess.open(out_path, FileAccess.WRITE)
	if f:
		f.store_string(JSON.stringify(res))
