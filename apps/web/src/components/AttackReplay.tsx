import { useEffect, useMemo, useState } from "react";
import type { EnvHost, ScenarioIR, ValidationReport } from "@contracts";
import { t } from "../i18n";

/* The validation result drawn on the planned topology. A host's state is what the steps aimed at
 * it earned IN THE REPORT, by the host the report recorded for each step when it ran; today's
 * scenario is not used to place an old result. A host no recorded step targets is "not tested".
 * Hosts and lines are today's plan (the report keeps no topology), and the card says so. A report
 * with no step record is not drawn. It plays once, nothing loops, and nothing here is evidence:
 * the evidence is in each check's trace. */

type State = "reproduced" | "partial" | "failed" | "not_tested";
const STATE_VAR: Record<State, string> = {
  reproduced: "var(--ok)", partial: "var(--warn)", failed: "var(--err)", not_tested: "var(--muted)",
};
const STATE_LABEL: Record<State, string> = {
  reproduced: "rp.ar.reproduced", partial: "rp.ar.partial", failed: "rp.ar.failed", not_tested: "rp.ar.nottested",
};

interface PNode { id: string; role: string; col: 0 | 1 | 2; x: number; y: number; state: State; attacker: boolean; vuln: boolean; }

function isAttacker(h: EnvHost): boolean {
  return /attacker/i.test(h.role) || /attacker/i.test(h.image_hint || "");
}
function deployed(h: EnvHost): boolean {
  return h.component_mode === "real" || h.component_mode === "substitute" || h.component_mode === "vm";
}

function buildModel(ir: ScenarioIR, report: ValidationReport) {
  const plan = (ir as { environment_plan?: { hosts?: EnvHost[]; connections?: { from_host: string; to_host: string }[] } }).environment_plan;
  const hosts = plan?.hosts ?? [];
  if (hosts.length === 0) return null;
  const f = report.fidelity;
  // Which host each step was aimed at when the report was made. Without that record nothing is drawn.
  const recorded = report.steps;
  if (!f || !recorded) return null;
  const bucket = (id: string): State | null =>
    f.reproduced?.includes(id) ? "reproduced"
    : f.partial?.includes(id) ? "partial"
    : f.not_reproduced?.includes(id) ? "failed"
    : f.not_tested?.includes(id) ? "not_tested" : null;
  // Strongest evidence a host's own actions earned; a host with no action and no deployment is "not_tested".
  const RANK: State[] = ["reproduced", "partial", "failed", "not_tested"];
  const hostState = (hid: string): State => {
    const mine = recorded.filter((s) => s.host_ref === hid).map((s) => bucket(s.action_id)).filter(Boolean) as State[];
    for (const s of RANK) if (mine.includes(s)) return s;
    return "not_tested";
  };

  const attackers = hosts.filter(isAttacker);
  const targets = hosts.filter((h) => !isAttacker(h) && deployed(h));
  const dormant = hosts.filter((h) => !isAttacker(h) && !deployed(h));
  if (targets.length === 0) return null;

  const W = 960, colX = [150, 486, 812];
  const place = (list: EnvHost[], col: 0 | 1 | 2, attacker: boolean): PNode[] => {
    const n = Math.max(list.length, 1);
    const gap = 300 / (n + 1);
    return list.slice(0, 5).map((h, i) => ({
      id: h.id, role: h.role, col, x: colX[col], y: 70 + gap * (i + 1) + (n === 1 ? 70 : 0),
      state: attacker ? "reproduced" : hostState(h.id), attacker,
      vuln: !attacker && deployed(h) && /vuln|cve/i.test(h.image_hint || ""),
    }));
  };
  const nodes = [...place(attackers.length ? attackers : [{ id: "attacker", role: "attacker", networks: [] }], 0, true),
    ...place(targets, 1, false), ...place(dormant, 2, false)];
  const primary = nodes.find((n) => n.col === 1 && n.vuln) ?? nodes.find((n) => n.col === 1)!;
  // Only connections the plan declares, between hosts that are drawn. Dashed: the far end is not deployed.
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const seen = new Set<string>();
  const edges = (plan?.connections ?? []).flatMap((c) => {
    const from = byId.get(c.from_host), to = byId.get(c.to_host);
    const key = `${c.from_host}>${c.to_host}`;
    if (!from || !to || seen.has(key)) return [];
    seen.add(key);
    return [{ from, to, dashed: to.col === 2 || from.col === 2 }];
  });
  return { nodes, edges, primary, W };
}

export function AttackReplay({ ir, report }: { ir: ScenarioIR; report: ValidationReport }) {
  const model = useMemo(() => buildModel(ir, report), [ir, report]);
  const [phase, setPhase] = useState(0);
  const [run, setRun] = useState(0);

  useEffect(() => {
    if (!model) return;
    const prefersReduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduce) { setPhase(4); return; }
    const steps = [300, 1300, 600, 1600, 1400];
    const timers: number[] = [];
    let acc = 0;
    // Plays once and stops on the last phase. "Replay" starts it again by hand.
    [0, 1, 2, 3, 4].forEach((p, i) => { acc += steps[i]; timers.push(window.setTimeout(() => setPhase(p), acc)); });
    return () => timers.forEach(clearTimeout);
  }, [model, run]);

  if (!model) return null;
  const { nodes, edges, primary, W } = model;

  return (
    <div className="card ar">
      <div className="card-head"><h2>{t("rp.ar.title")}</h2>
        <div className="right"><button className="link" onClick={() => { setPhase(0); setRun((r) => r + 1); }}>↻ {t("rp.ar.replay")}</button></div>
      </div>
      <div className="ar-stage">
        <svg viewBox={`0 0 ${W} 420`} className="ar-svg" role="img" aria-label={t("rp.ar.title")}>
          {/* zones */}
          <rect className="ar-zone" x="20" y="24" width="300" height="372" rx="12" />
          <rect className="ar-zone sc" x="340" y="24" width={W - 360} height="372" rx="12" />
          <text className="ar-zlabel" x="40" y="48">{t("tp.external")}</text>
          <text className="ar-zlabel" x="360" y="48">{t("tp.isolated")}</text>
          <line className="ar-boundary" x1="330" y1="34" x2="330" y2="386" />
          {/* edges */}
          {edges.map((e, i) => {
            const active = (e.dashed && phase >= 3) || (!e.dashed && phase >= 1);
            return <line key={i} className={`ar-edge ${e.dashed ? "dash" : ""} ${active ? "on" : ""}`}
              x1={e.from.x} y1={e.from.y} x2={e.to.x} y2={e.to.y} />;
          })}
          {/* packets: one pass along each declared connection */}
          {phase >= 1 && edges.filter((e) => (e.dashed ? phase >= 3 : phase < 3)).map((e, i) => (
            <circle key={`${phase >= 3}-${i}`} className={`ar-packet run ${e.dashed ? "idle" : ""}`} r={e.dashed ? 5 : 6} cx={e.from.x} cy={e.from.y}
              style={{ ["--dx" as string]: `${e.to.x - e.from.x}px`, ["--dy" as string]: `${e.to.y - e.from.y}px` }} />
          ))}
          {/* nodes */}
          {nodes.map((n) => {
            const revealed = n.attacker || (n === primary ? phase >= 2 : n.col === 2 ? phase >= 4 : phase >= 2);
            const colour = n.attacker ? "var(--route)" : revealed ? STATE_VAR[n.state] : "var(--border)";
            const w = 168, h = 46;
            return (
              <g key={n.id} className={`ar-node ${revealed ? "rev" : ""}`} transform={`translate(${n.x - w / 2},${n.y - h / 2})`} style={{ ["--c" as string]: colour }}>
                {n.attacker && phase >= 0 && <rect className="ar-glow" x="-4" y="-4" width={w + 8} height={h + 8} rx="11" />}
                {n === primary && revealed && n.state !== "not_tested" && n.state !== "failed" && <rect className="ar-ripple" x="0" y="0" width={w} height={h} rx="9" style={{ transformOrigin: `${w / 2}px ${h / 2}px` }} />}
                <rect className="ar-box" width={w} height={h} rx="9" />
                <circle className="ar-dot" cx="16" cy={h / 2} r="4" />
                <text className="ar-role" x="30" y={h / 2 - 2}>{n.role.length > 24 ? n.role.slice(0, 23) + "…" : n.role}</text>
                {/* A role that already says "attacker" is not labelled a second time. */}
                <text className="ar-sub" x="30" y={h / 2 + 13}>{n.attacker ? (/attacker/i.test(n.role) ? "" : t("rp.ar.attacker")) : revealed ? t(STATE_LABEL[n.state] as Parameters<typeof t>[0]) : t("rp.ar.waiting")}</text>
              </g>
            );
          })}
        </svg>
        <div className="ar-cap">{t("rp.ar.note")}</div>
      </div>
      <div className="ar-legend">
        {(["reproduced", "partial", "failed", "not_tested"] as State[]).map((s) => (
          <span key={s} className="ar-leg"><i style={{ background: STATE_VAR[s] }} />{t(STATE_LABEL[s] as Parameters<typeof t>[0])}</span>
        ))}
      </div>
    </div>
  );
}
