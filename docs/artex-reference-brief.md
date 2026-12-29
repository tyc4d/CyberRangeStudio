# ARTEX-inspired rework — brief (owner request 2026-12-30)

The owner asked CyberRange to follow ideas from ARTEX (github.com/BaaRai/ARTEX, commit 5f949de9, read-only
static study by Codex). ARTEX is AGPL-3.0: use it as a DESIGN reference only. Do not copy, port or vendor
any of its code, and do not add it as a dependency.

What ARTEX is not: its asset graph cannot generate our VMs, network segments, isolation or deployment, and
an edge in a graph never means a PoC chain passed.

## What to adopt (in this order, one round each)

Round 1 — Traceability. Every validation / PoC step and its result can be traced to the scenario host and
service it ran against, the source quote it comes from, and the actual evidence. One click shows what was
really tested and what happened. Keep "substitute target" and "original product" visibly different.

Round 2 — Graphs. Borrow the interaction ideas: automatic layout, status colours, node detail panel,
collapse/expand. Our scenario graph must also show clearly: VM vs container, network segments, allowed
connections (and blocked ones), and deployment state. Existing canvases: TopologyPage, FlowPage,
AttackReplay, PlacementPanel.

Round 3 — Step provenance and waiting. For each step record and show: why it exists, its preconditions,
and what the previous step produced. Keep three things apart everywhere: inferred from the report,
actually deployed, actually tested. In long flows show what is waiting, what blocks it and why it failed,
so the user can find the missing precondition or evidence.

## Rules that must not change
- Temporal order and dependency stay separate; never infer a dependency from time order.
- A full chain passes only through the existing required_predecessors, state hand-over and evidence
  checks; never from one success or from an edge in a graph.
- Honesty rules, isolation/ownership/approval guards, i18n (zh-TW + en), reduced motion, nothing loops.
- Remove redundancy while you are there: duplicated text, repeated explanations, panels that say the
  same thing twice. Fewer words, one place per fact.

ARTEX pointers (read on GitHub only): web/src/components/exploration-graph.tsx L252-358 (layout),
.../coverage-graph-tab.tsx L80-165 (asset graph), db/exploration.go L230-316 (nodes/edges/anchors),
agent/capability.go L204-238 and db/planner_progress.go L357-360 (gains/consumes, prerequisites).
