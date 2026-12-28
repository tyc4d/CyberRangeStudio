"""Loopback stand-in for the LLM endpoint: answers every call with one fixed analysis of demo-intrusion.md.

Used only when CR_E2E_LLM=fixed (see start-api.sh), so the browser flow can run without a valid LLM credential. It
proves nothing about model quality: the backend still parses, cites, grades and plans for real, but the wording that
a model would extract is written down here. Every quote is copied from the report, or the backend would reject it.

usage: fixed-llm.py <port>
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


def cite(quote):
    return [{"quote": quote}]


RECON = "the attacker first sent HTTP requests to `victim-web` over TCP/80 to identify the internet-facing web application"
ACCESS = "the attacker exploited a publicly disclosed CVE in the web service and obtained command execution through a web shell"
DISCOVERY = "With the web-shell foothold on `victim-web`, the attacker enumerated the internal network and identified `db` as an internal database host"
COLLECTION = "Finally, the attacker used `victim-web` to connect to `db` over TCP/5432 and collect records."
ORDER = "this reconnaissance preceded the exploitation activity and selected the exposed service as the target"
NEEDED = "The web-shell foothold and discovery of `db` were prerequisites for this access because the database accepted connections only from the internal network."


def action(id_, name, host, technique, quote):
    return {"id": id_, "name": name, "target_host_ref": host, "attack_technique": technique,
            "epistemic_status": "supported", "evidence": cite(quote)}


def relation(id_, source, target, kind, quote):
    return {"id": id_, "from_action": source, "to_action": target, "kind": kind,
            "epistemic_status": "supported", "evidence": cite(quote)}


ANSWER = json.dumps({
    "actions": [
        action("a1", "Probe the web application over HTTP", "victim-web", "T1595", RECON),
        action("a2", "Exploit the web service and open a web shell", "victim-web", "T1190", ACCESS),
        action("a3", "Enumerate the internal network", "victim-web", "T1046", DISCOVERY),
        action("a4", "Collect records from the database", "db", "T1213", COLLECTION)],
    "relations": [
        relation("r1", "a1", "a2", "temporal", ORDER),
        relation("r2", "a2", "a3", "dependency", DISCOVERY),
        relation("r3", "a3", "a4", "dependency", NEEDED)],
    "target_context": {
        "hosts": [
            {"id": "victim-web", "role": "victim-web", "epistemic_status": "supported", "evidence": cite(RECON)},
            {"id": "db", "role": "db", "epistemic_status": "supported", "evidence": cite(DISCOVERY)}],
        "services": [
            {"id": "web", "name": "web service", "host_ref": "victim-web", "port": 80, "protocol": "tcp",
             "epistemic_status": "supported", "evidence": cite(RECON)},
            {"id": "database", "name": "database", "host_ref": "db", "port": 5432, "protocol": "tcp",
             "epistemic_status": "supported", "evidence": cite(COLLECTION)}]},
    "artifacts": [],
})
RESPONSE = json.dumps({
    "id": "resp_fixed", "object": "response", "created_at": 0, "status": "completed", "model": "fixed-answer",
    "output": [{"id": "msg_fixed", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": ANSWER, "annotations": []}]}],
    "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
    "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
              "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
}).encode()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(RESPONSE)))
        self.end_headers()
        self.wfile.write(RESPONSE)

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
