from importlib.metadata import distributions
from pathlib import Path

out = []
for d in distributions():
    m = d.metadata
    out.append(f"\n{'='*70}\n{m['Name']} {d.version}\n")
    out.append(f"License: {m.get('License-Expression') or m.get('License') or 'see below'}\n")
    out += [f"{c}\n" for c in m.get_all("Classifier", []) if c.startswith("License")]
    for f in d.files or []:
        if f.suffix not in (".py", ".pyc") and any(k in f.name.upper() for k in ("LICENSE", "LICENCE", "COPYING", "NOTICE")):
            p = Path(f.locate())
            if p.is_file():
                out.append(p.read_text(encoding="utf-8", errors="replace"))
Path("licenses/THIRD-PARTY.txt").write_text("".join(out), encoding="utf-8")
