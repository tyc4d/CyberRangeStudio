# ARTEX Round 2 — fixes after the Codex review

Review: `docs/artex-round2-review.md` (on d811ef3 and 9724a5a). Graph library is unchanged: reactflow 11.11.4,
already a dependency. No ARTEX code is used.

| # | Finding | Fix | Test |
|---|---|---|---|
| P1-1 | A logout answered after a 5 s gate time-out and the socket then still got `run_started` | No gate and no time-out path. A revoke (1) marks the socket revoked and takes it off the subscriber list, so no later send is allowed and no new event reaches it; (2) cancels its sender on the socket's own event loop, which also interrupts a send in flight; (3) waits for the socket to confirm that its sender has ended. The logout answers after that. | `test_a_logout_ends_a_send_that_is_in_flight_and_nothing_arrives_after_it` (the send of `run_started` is held open: the logout answers in under 2.5 s, the socket is gone on the server, the client gets 1008 and never the event), `test_a_revoke_cuts_the_socket_off_before_it_waits` |
| P1-2 | The Report graph put an old run's PASS on a host or line of today's plan | The validation report records its own topology (`topology`: hosts, segments, allowed connections, blocked paths, allow-rule count) and the protocol on each path check. The Report graph draws that record only. A line gets a result only from the one check with the same two hosts, port and protocol; position in a list is not used. If today's plan differs, a note says the graph is the range at the time of the run. A report with no recorded topology gets no graph and says why. | `test_report_records_the_topology_its_checks_ran_on`; browser check with a changed current plan (extra host, VM and connection are not on the graph; the note is shown) |
| P2-3 | At 390 px the graph was too small to read or touch; a phone e2e spec failed | On a phone no canvas is drawn. The same plan is shown as full-size rows: segments that fold, hosts that open the same detail panel, then the allowed connections and the blocked paths with their results in words. Nothing a finger operates is under 44 px. | Playwright `mobile-rwd` (all pass, including "controls are at least 44px on /deploy"); browser check |
| P2-4 | The Deploy graph showed 0 allow rules | The Deploy page passes the plan's allow-rule count; Topology and Deploy show the same number. | browser check |
| P2-5 | A collapsed segment hid the paths that cross it; parallel lines overlapped | Paths with both ends inside a collapsed segment are counted on its box. Paths to or from a collapsed box are summarised as one allowed line and one blocked line, each with its count. Lines between the same two boxes get separate tracks, so a blocked line does not cover an allowed one. A host's link to its second segment starts at the collapsed box. | browser check: after "collapse all" the counts on lines and boxes add up to every path of the plan, and no two summary labels share a position |
| P2-6 | A state update reset pan and zoom | The canvas is mounted per plan, layout and language. A state update is pushed into the mounted canvas, keeping pan, zoom and moved cards. | browser check: zoom in, let a status poll change a host's state, compare the viewport |
| P2-7 | A new plan of the same size could keep the old graph on Deploy | The Deploy graph's key is made from the plan's content, not its counts. | — (source change) |

Redundancy items of the review:

- The Report graph says once that a line colour is one check's result and not a chain result. The "today's plan
  with an old run" note is gone, because the graph no longer mixes them.
- On a phone the small host cards are gone; the rows are the one way in.
- In the Report graph's host panel each check is one line: its name opens its trace. Status, expected and
  observed stay in the level tables.
- The Deploy panel no longer says that hosts are listed by segment.
- "Select a host" is shown only while a host card exists.
- The unused `hostClass` prop, the `placement-host` class and the `.legend-dot` style are removed.

Verification: see the report to the Lead for this commit's numbers. The Playwright specs were run with the
review's wrapper (temporary ports, temporary data directory, fixed fake LLM; no Docker and no Proxmox).
