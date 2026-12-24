"""Run: python -m pytest test_server.py"""
import server as S


def test_rollback_ignores_bench_folder(tmp_path):
    root = tmp_path.resolve()
    (root / "x.gd").write_text("old")
    S.apply_changes(root, {root / "x.gd": "new"}, "20260101-000000")
    (root / S.BACKUP_DIR / "bench").mkdir()
    assert S.rollback_session(root)["restored"] == ["x.gd"]
    assert (root / "x.gd").read_text() == "old"


def test_only_bare_load_is_rewritten(tmp_path):
    (tmp_path / "x.gd").write_text(
        'func _process(d):\n\tResourceLoader.load("res://a.tres")\n\tload("res://b.tres")\n')
    new = next(iter(S.plan_script_changes(tmp_path)[0].values()))
    assert 'ResourceLoader.load("res://a.tres")' in new
    assert '\tpreload("res://b.tres")' in new


def test_compare_runs():
    run = lambda ms: {"ok": True, "frame_ms": {"avg": ms, "p95": ms}, "monitors": {}}
    assert S.compare_runs(run(20), run(15))["rows"][0]["change_pct"] == -25.0
    assert S.compare_runs({"ok": False, "error": "x"}, run(1))["rows"] == []


def test_resize_is_opt_in_and_keeps_vram_change(tmp_path):
    root = tmp_path.resolve()
    (root / "project.godot").write_text("textures/vram_compression/import_s3tc_bptc=true")
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (4096).to_bytes(4, "big") * 2
    (root / "a.png").write_bytes(png)
    (root / "a.png.import").write_text(
        'importer="texture"\nsource_file="res://a.png"\ncompress/mode=0\nprocess/size_limit=0\n')
    (root / "m.tres").write_text(
        '[gd_resource type="StandardMaterial3D"]\n[ext_resource type="Texture2D" path="res://a.png" id="1"]\n')
    assert S.fix(root, None, True, True, False, False)["diffs"][0]["diff"].count("size_limit=2048") == 0
    diff = S.fix(root, ["textures", "resize"], True, True, False, False)["diffs"][0]["diff"]
    assert "+compress/mode=2" in diff and "+process/size_limit=2048" in diff


def test_new_checks_warn_but_never_edit(tmp_path):
    root = tmp_path.resolve()
    (root / "project.godot").write_text("[rendering]\nanti_aliasing/quality/msaa_3d=3\n")
    scene = '[gd_scene format=3]\n[ext_resource type="PackedScene" path="res://tree.tscn" id="1_a"]\n'
    scene += "".join(f'[node name="L{i}" type="OmniLight3D" parent="."]\nshadow_enabled = true\n' for i in range(5))
    scene += "".join(f'[node name="T{i}" parent="." instance=ExtResource("1_a")]\n' for i in range(50))
    (root / "main.tscn").write_text(scene)
    cats = ["lighting", "settings", "instances"]
    found = S.audit(root, cats, 50)["findings"]
    assert {f["category"] for f in found} == set(cats)
    assert not any(f["fixable"] for f in found)
    assert S.fix(root, None, True, True, False, False)["files_to_change"] == []
    assert (root / "main.tscn").read_text() == scene
