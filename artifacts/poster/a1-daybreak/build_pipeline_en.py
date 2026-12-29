#!/usr/bin/env python3
"""English version of figure (a), the system pipeline, for the A1 poster.

Usage:  python3 docs/poster/a1/build_pipeline_en.py
Writes: docs/poster/a1/fig-a-pipeline-en.svg

Reuses the drawing helpers of ../figures/src/build_figures.py; only the wording differs.
Content is the same as the Chinese figure (traced to main, see poster-outline.md section 4).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "figures" / "src"))
import build_figures as bf  # noqa: E402
from build_figures import (rect, text, line, svg, NAVY, TEAL, TEAL_TINT, INK, GREY,  # noqa: E402
                           ORANGE, ORANGE_TINT, F16, F20)

FONT_EN = "'Noto Sans','Inter','Helvetica Neue',Arial,sans-serif"

STAGES = [
    ("M1", ["Threat report", "input"], False,
     ["Text, Markdown,", "STIX 2.1 or", "Attack Flow", "", "Splits the report", "into passages", "for quotes"],
     None),
    ("M1", ["Find", "attack steps"], False,
     ["The LLM finds", "steps, hosts,", "services, links", "and maps them", "to ATT&CK", "", "Code checks each", "quote: exact,", "strong, partial", "or none", "",
      "Order does not", "show dependency"],
     ["No quote match:", "status becomes", "inferred or", "insufficient,", "not a fact"]),
    ("M2", ["Find gaps", "and ask"], False,
     ["Finds missing", "hosts, versions,", "network, accounts", "and preconditions", "", "Writes each", "answer back with", "its source"],
     ["No answer:", "status stays", "accepted_unknown.", "The system does", "not invent data."]),
    ("M3", ["Approve", "attack flow"], True,
     ["The instructor", "reads and edits", "steps and links", "", "Each edit gets", "source = user", "", "The system keeps", "each version"],
     None),
    ("M4–5", ["Plan", "the lab"], False,
     ["Maps software to", "fixed image", "versions", "Version source:", "stated, assumed", "or substituted", "",
      "Network map:", "hosts, subnets,", "access rules", "Guessed entry", "needs approval", "Status per step"],
     ["No component:", "no deploy, and", "the reason shows.", "A substitute", "needs approval."]),
    ("M6", ["Write", "IaC files"], False,
     ["Docker Compose", "file with", "separate subnets", "", "Starts only after", "approval 2"],
     ["A blocker:", "no deploy file.", "The system lists", "each reason", "and fix."]),
    ("M7", ["Deploy in", "isolation"], False,
     ["Isolation test", "runs first: no", "host access, no", "internet. Only", "trusted", "cr-gateway", "has access", "",
      "Repeat runs give", "the same result", "", "Runs in a", "Proxmox worker VM"],
     ["Test fails:", "the system stops.", "", "The report lists", "each host that", "did not deploy."]),
    ("M8", ["Probe each", "technique"], False,
     ["Each probe links", "to one step by", "its ATT&CK ID", "", "Struts S2-045:", "the reply shows", "an OGNL result", "",
      "Log4Shell: LDAP", "callback inside", "the isolated lab", "", "Safe probe:", "no payload"],
     ["No probe:", "NOT_TESTED", "", "Substitute target:", "the result applies", "to the substitute", "only"]),
    ("", ["Fidelity", "report"], False,
     ["Three separate", "levels:", "env_build", "behavior_repro", "full_chain", "The lowest level", "sets the result", "",
      "Lists each", "substitute"],
     "OUTPUT"),
]


def build_pipeline_en():
    W = 554
    n = len(STAGES)
    gap = 6.0
    cw = (W - gap * (n - 1)) / n
    body = []

    ly = 6
    body.append(rect(0, ly - 4.5, 9, 6, fill=NAVY, rx=0.8))
    body.append(text(11, ly, ["Automatic step (M = module)"], size=F16))
    body.append(rect(100, ly - 4.5, 9, 6, fill="#FFFFFF", stroke=NAVY, sw=1.6, rx=0.8))
    body.append(text(111, ly, ["Instructor approval step"], size=F16))
    body.append(rect(182, ly - 4.5, 9, 6, fill=ORANGE_TINT, stroke=ORANGE, sw=0.7, dash="2,1.2", rx=0.8))
    body.append(text(193, ly, ["Downgrade: substitute / not tested / not reproducible"], size=F16))
    body.append(rect(390, ly - 4.5, 9, 6, fill=TEAL_TINT, rx=0.8))
    body.append(text(401, ly, ["What the code checks"], size=F16))

    top, nh = 20, 22
    dt, dh = top + nh + 4, 96
    gt, gh = dt + dh + 8, 54
    for i, (tag, name, gate, detail, down) in enumerate(STAGES):
        x = i * (cw + gap)
        cx = x + cw / 2
        if gate:
            body.append(rect(x, top, cw, nh, fill="#FFFFFF", stroke=NAVY, sw=1.6))
            body.append(text(cx, top + 8.6, name, size=F20, fill=NAVY, weight="700", anchor="middle", lh=1.15))
            body.append(rect(x + 2, top - 4.2, 30, 6.2, fill=NAVY, rx=0.6))
            body.append(text(x + 17, top + 0.4, ["Approval 1"], size=F16 * 0.9, fill="#FFFFFF", weight="700", anchor="middle"))
        else:
            fill = TEAL if tag == "" else NAVY
            body.append(rect(x, top, cw, nh, fill=fill))
            body.append(text(cx, top + 8.6, name, size=F20, fill="#FFFFFF", weight="700", anchor="middle", lh=1.15))
        if tag:
            body.append(text(x + cw - 1.5, top + nh + 3.7, [tag], size=F16 * 0.85, fill=GREY, anchor="end"))
        if i < n - 1:
            body.append(line(x + cw + 0.4, top + nh / 2, x + cw + gap - 0.6, top + nh / 2, sw=0.9, arrow="an"))
        body.append(rect(x, dt + 3, cw, dh, fill=TEAL_TINT, rx=0.8))
        body.append(text(x + 3.6, dt + 10.5, detail, size=F16, lh=1.2))
        if down == "OUTPUT":
            body.append(rect(x, gt, cw, gh, fill="#FFFFFF", stroke=TEAL, sw=1.4))
            body.append(text(x + 3.6, gt + 8, ["Reproduced", "Partial", "Not reproduced", "Not tested", "", "A running service", "is not proof"],
                             size=F16, lh=1.2))
            body.append(line(cx, dt + 3 + dh, cx, gt - 0.8, stroke=TEAL, sw=0.9))
        elif down:
            body.append(rect(x, gt, cw, gh, fill=ORANGE_TINT, stroke=ORANGE, sw=0.7, dash="2,1.2"))
            body.append(text(x + 3.6, gt + 8, down, size=F16, lh=1.2))
            body.append(line(cx, dt + 3 + dh, cx, gt - 0.8, stroke=ORANGE, sw=0.8, dash="1.6,1.2", arrow="ao"))

    xg = 5 * (cw + gap) - gap / 2
    body.append(rect(xg - 15, top - 6.6, 30, 6.2, fill=NAVY, rx=0.6))
    body.append(line(xg, top - 0.4, xg, top + nh / 2 - 1.5, sw=1.6))
    body.append(text(xg, top - 2.0, ["Approval 2"], size=F16 * 0.9, fill="#FFFFFF", weight="700", anchor="middle"))

    sy = gt + gh + 6
    body.append(rect(0, sy, W, 14, fill=NAVY, rx=0.8))
    body.append(text(6, sy + 9.2, ["Scenario IR: one shared data record (JSON Schema) for all modules. Each item has a source (llm / user / stix / program), a status (supported / inferred / absent / insufficient) and evidence links (evidence_refs)"], size=F16, fill="#FFFFFF"))
    out = svg(W, sy + 14, body, "CyberRange system pipeline")
    return out.replace(f'font-family="{bf.FONT}"', f'font-family="{FONT_EN}"', 1)


if __name__ == "__main__":
    p = HERE / "fig-a-pipeline-en.svg"
    p.write_text(build_pipeline_en(), encoding="utf-8")
    print("wrote", p)
