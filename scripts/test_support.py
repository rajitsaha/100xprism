"""Shared by the pair-loop tests: a stand-in `prism-ledger`, so results never depend on the real one."""
import json
import os
import sys
import tempfile

FAKE = """#!{python}
import json, sys
answer = json.load(open({answer!r}))
manifest = json.load(sys.stdin)
if sys.argv[1:] != ["run-cost"] or "stderr" in answer:
    sys.exit(answer.get("stderr", "unknown command"))
models = answer.get("models", {{}})
ids = [r.get("session_id") for r in manifest["rounds"]]
print(answer.get("raw") or json.dumps({{
    "total": answer.get("total", 0.0), "coder": 0.0, "reviewer": 0.0,
    "sessions": {{i: {{"model": models[i], "cost_usd": 0.0}} for i in ids if i in models}}}}))
"""


def fake_ledger(**answer):
    """Write a prism-ledger that gives `answer`, and return the PATH that finds it (and no other)."""
    bindir = tempfile.mkdtemp()
    data = os.path.join(bindir, "answer.json")
    with open(data, "w") as f:
        json.dump(answer, f)
    path = os.path.join(bindir, "prism-ledger")
    with open(path, "w") as f:
        f.write(FAKE.format(python=sys.executable, answer=data))
    os.chmod(path, 0o755)
    return f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"


NO_LEDGER = f"/usr/bin{os.pathsep}/bin"
