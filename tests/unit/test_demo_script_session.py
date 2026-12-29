"""scripts/e2e_demo.sh must send the instructor session on every call it makes (it is not run here: it needs Docker)."""
import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "e2e_demo.sh"


def test_every_call_in_the_demo_script_carries_the_session():
    text = SCRIPT.read_text(encoding="utf-8")
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    # It signs in before anything else, and wraps curl so that every later curl sends the session.
    login = text.index("/api/auth/login")
    wrapper = text.index('curl() { command curl -H "Authorization: Bearer $TOKEN" "$@"; }')
    assert login < wrapper
    first_work_call = min(m.start() for m in re.finditer(r"\$API/api/(?!auth/)", text))
    assert wrapper < first_work_call
    # The only raw `command curl` is the login itself.
    raw = [m.start() for m in re.finditer(r"command curl", text)]
    assert len(raw) == 2 and raw[0] < wrapper < raw[1] < first_work_call  # the login, then the wrapper's own body
    # Calls made from embedded Python (urllib) are not covered by the curl wrapper: each must set the header.
    requests = re.findall(r"urllib\.request\.Request\((?:.|\n)*?\)\n", text)
    assert requests, "the relation confirmation is expected to use urllib"
    for request in requests:
        assert '"Authorization":"Bearer "+os.environ["TOKEN"]' in request, request
    assert 'TOKEN="$TOKEN" python3 -' in text
    # A failed confirmation stops the script instead of going on with an unconfirmed topology.
    assert "sys.exit(1 if failed else 0)" in text and "|| { echo" in text


def test_the_demo_script_reads_the_scenario_from_its_own_output_directory():
    """Fifth review: with a custom OUT, the relation step must open the file this run wrote, not a fixed path."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert "docs/e2e-evidence/" not in text.split('OUT="${OUT:-$ROOT/docs/e2e-evidence}"', 1)[1]
    assert 'OUT="$(cd "$OUT" && pwd)"' in text and "export OUT" in text
    assert 'os.path.join(os.environ["OUT"],"_ir.json")' in text
    assert "if False" not in text


def test_the_relation_step_confirms_what_this_run_wrote(tmp_path):
    """Run only the embedded relation step against a local stub: it reads OUT/_ir.json and sends the session."""
    import http.server
    import json
    import os
    import threading

    text = SCRIPT.read_text(encoding="utf-8")
    block = text[text.index("<<'PY' ||"):]
    code = block[block.index("\n") + 1:block.index("\nPY\n")]
    seen = []

    class Stub(http.server.BaseHTTPRequestHandler):
        def do_PATCH(self):
            seen.append((self.path, self.headers.get("Authorization")))
            ok = self.headers.get("Authorization") == "Bearer qa-token"
            self.send_response(200 if ok else 401)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = tmp_path / "custom out"
        out.mkdir()
        (out / "_ir.json").write_text(json.dumps({"relations": [
            {"id": "r1", "kind": "dependency"}, {"id": "r2", "kind": "temporal"}]}))
        api = f"http://127.0.0.1:{server.server_address[1]}"
        run = lambda token: subprocess.run(
            ["python3", "-c", code, "s1", api], cwd=tmp_path,
            env={**os.environ, "OUT": str(out), "TOKEN": token}, capture_output=True, text=True)
        good = run("qa-token")
        assert good.returncode == 0, good.stderr
        assert seen == [("/api/scenario/s1/relations/r1", "Bearer qa-token")]   # only the dependency relation
        assert run("wrong").returncode == 1                                     # a refused confirmation stops the script
    finally:
        server.shutdown()
