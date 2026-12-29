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
