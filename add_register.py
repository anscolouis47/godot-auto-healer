"""Run inside the project folder, after copying register.py there. Changes all files or none."""
import pathlib, re, shutil

def sub(text, pattern, repl, name):
    new, n = re.subn(pattern, lambda m: repl(m), text, flags=re.M)
    assert n == 1, f"{name}: code differs, nothing changed"
    return new

assert pathlib.Path("register.py").is_file(), "Copy register.py into this folder first"
files = {n: pathlib.Path(n).read_text(encoding="utf-8") for n in ("dashboard.py", "ui.html", "build.py")}
assert '"register"' not in files["dashboard.py"], "Already patched"

d = files["dashboard.py"]
d = sub(d, r'^    if name == "ping":\n', lambda m:
        '    if name == "register":\n'
        '        import register\n'
        '        return register.register(os.environ.get("GODOT_BIN", ""))\n' + m[0], "dashboard.py api")
d = sub(d, r'^if __name__ == "__main__":\n(?=[ \t]+main\(\))', lambda m:
        m[0] + '    if "--mcp" in sys.argv:  # Claude starts the packaged app this way\n'
        '        import runpy\n'
        '        runpy.run_module("server", run_name="__main__")\n'
        '        sys.exit()\n', "dashboard.py start")

button = '''<script>
$("mset").insertAdjacentHTML("afterend",'<p><button class="b" id="reg">Register with Claude</button> <span id="regmsg"></span></p>');
$("reg").onclick=async()=>{const d=await call("register").catch(()=>({}));$("regmsg").textContent=d.message||"Registration failed"};
</script>
'''
u = files["ui.html"]
u = u.replace("</body>", button + "</body>", 1) if "</body>" in u else u + button

b = sub(files["build.py"], r'"--hidden-import", "corefallback"', lambda m:
        m[0] + ', "--hidden-import", "server", "--hidden-import", "register"', "build.py")

new = {"dashboard.py": d, "ui.html": u, "build.py": b}
for n in ("dashboard.py", "build.py"):
    compile(new[n], n, "exec")
for n, text in new.items():
    shutil.copy(n, n + ".before-register")
    pathlib.Path(n).write_text(text, encoding="utf-8")
print("Patched: dashboard.py, ui.html, build.py")
