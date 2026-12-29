import { t } from "../i18n";
import { RefIssuesNotice } from "../components/RefIssues";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { ScenarioIR } from "@contracts";
import { api } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import type { PlanX } from "../lib/plan";
import { hostDeployState } from "../lib/deployState";
import { useScenario } from "../lib/scenario";
import { ScenarioGraph, type HostX } from "../components/ScenarioGraph";
import { ApiNotice, Busy, Empty, fmtTime, NextStep, Notice, PageHead, ScenarioGate } from "../components/ui";

/** Chinese rendering of the planner's known note shapes; the original stays underneath. Unknown notes are shown unchanged. */
const NOTE_RULES: [RegExp, (m: RegExpMatchArray) => string][] = [
  [/^An attacker host was added as a lab scaffold because the IR did not define one\.$/, () => t("tp.n.attacker")],
  [/^No port is known for service (.+) \((.+)\); it remains unreachable by default\.$/, (m) => t("tp.n.noPort", { svc: m[1], host: m[2] })],
  [/^Host (.+) has services from multiple catalogue components; .*$/, (m) => t("tp.n.multi", { host: m[1] })],
  [/^Services without a resolved host association were left out of host service lists: (.+)\.$/, (m) => t("tp.n.unplaced", { list: m[1] })],
  [/^Connection (.+) to (.+) has no known destination port and was not allowed\.$/, (m) => t("tp.n.connNoPort", { from: m[1], to: m[2] })],
  [/^Actions for host (.+) do not identify one of its multiple services; no inbound service port was opened\.$/, (m) => t("tp.n.multiSvc", { host: m[1] })],
  [/^Confirmed dependency (.+) has no uniquely identified destination service port; default deny remains in effect\.$/, (m) => t("tp.n.depNoPort", { dep: m[1] })],
];
NOTE_RULES.push(
  [/^Host (.+) was placed on the external network as the inferred entry point \(basis: (.+)\); the source does not state its network placement\. Confirm or correct it\.$/, (m) => t("tp.n.entry", { host: m[1], basis: m[2] })],
  [/^No target host is stated or inferable as reachable from outside; .*$/, () => t("tp.n.noEntry")],
  [/^Host (.+) needs (.+), which the catalogue cannot deploy \((.+)\)\. It is not replaced by a stand-in\.$/, (m) => t("tp.n.cannotDeploy", { host: m[1], sw: m[2], why: m[3] })],
  [/^Host (.+) needs (.+) as a VM, which is not deployable yet \((.+)\)\.$/, (m) => t("tp.n.vm", { host: m[1], sw: m[2], why: m[3] })],
  [/^Action (.+) is stated to run from (.+) against (.+), but no destination service port is identified; the path stays denied\.$/, (m) => t("tp.n.actionNoPort", { action: m[1], from: m[2], to: m[3] })],
);
const noteText = (n: string): string | null => { for (const [re, f] of NOTE_RULES) { const m = n.match(re); if (m) return f(m); } return null; };

function Body({ ir }: { ir: ScenarioIR }) {
  const { absorb, reload } = useScenario();
  const nav = useNavigate();
  const plan = ir.environment_plan as PlanX | undefined;
  const approval = plan?.approval;
  const approved = approval?.approved === true;
  const blocked = plan?.verify_blocked ?? [];
  const [note, setNote] = useState("");
  const approve = useAction(async () => {
    await api.approveTopology(ir.id, note.trim() || undefined);
    sessionStorage.setItem("cr.justApproved", ir.id);
    await reload(); // the endpoint returns the plan, not the IR
    nav("/iac");
  });
  // The approval answer is acknowledged once, the first time the approved gate is shown after the click.
  const [justApproved] = useState(() => {
    const hit = approved && sessionStorage.getItem("cr.justApproved") === ir.id;
    if (hit) sessionStorage.removeItem("cr.justApproved");
    return hit;
  });
  const [ranOk, setRanOk] = useState(false);
  const run = useAction(async () => { setRanOk(false); await absorb(await api.planTopology(ir.id)); setRanOk(true); });
  // Whether anything of this plan is running now. Read once; the Deploy page is where it is watched live.
  const deploy = useLoad(() => api.deployStatus(ir.id), [ir.id]);
  const deployState = typeof deploy.data?.state === "string" ? (deploy.data.state as string) : undefined;
  const containers = Array.isArray(deploy.data?.containers) ? deploy.data.containers : [];
  // Shown only once the runtime has answered: before that the graph says nothing about deployment.
  const hostState = useMemo(() => (deployState ? (h: HostX) => hostDeployState(h.id, containers, deployState) : undefined),
    [deployState, deploy.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const hostRole = useMemo(() => new Map((plan?.hosts ?? []).map((h) => [h.id, h.role])), [plan]);
  const name = (id?: string) => (id ? hostRole.get(id) ?? id : t("tp.any"));
  const danglingConn = plan ? (plan.connections ?? []).filter((c) => !hostRole.has(c.from_host) || !hostRole.has(c.to_host)).length : 0;

  return (
    <div className="page">
      <PageHead title={t("tp.title")} desc={t("tp.desc")}>
        <button className={plan ? "" : "primary"} disabled={run.busy || approve.busy} onClick={() => run.run()}>{plan ? t("tp.replan") : t("tp.plan")}</button>
      </PageHead>

      {run.busy && <div className="card"><Busy label={t("tp.busy")} elapsed={run.elapsed} /></div>}
      <ApiNotice error={run.error} what={t("tp.what")} />
      {ranOk && !run.busy && (plan
        ? <Notice kind="info">{t("tp.done")}</Notice>
        : <Notice kind="warn" title={t("tp.empty.title")}>{t("tp.empty.body")}</Notice>)}

      {plan && <RefIssuesNotice ir={ir} context="topology" />}
      {plan && !(plan.connections?.length) && (
        <Notice kind="warn" title={t("tp.noConn.title")}>
          <div>{t("tp.noConn.body")}</div>
          <div>{t("tp.noConn.approve")}</div>
        </Notice>
      )}

      {!plan ? (
        <div className="card"><Empty>{t("tp.noPlan")}{!(ir.hosts?.length) && ` ${t("tp.noPlanDeps")}`}</Empty></div>
      ) : (
        <>
          <ScenarioGraph plan={plan} planKey={`${ir.updated_at ?? ""}:${ir.ir_version ?? ""}`} drawOnce={ranOk}
            hostState={hostState} stateLegend={hostState ? t("sg.lg.deploy") : undefined} />
          {danglingConn > 0 && <div className="status-PARTIAL" style={{ fontSize: 13 }}>{t("tp.dangling", { n: danglingConn })}</div>}

          <section className={`gate ${approved ? "approved" : "pending"} ${justApproved ? "just-approved" : ""}`} data-testid="topology-approval" aria-label={t("tp.gate.aria")}>
            <div className="gate-head">
              <h2>{t("tp.gate.title")}</h2>
              <span className={`badge ${approved ? "approved" : "pending"}`} data-testid="approval-state">{approved ? t("tp.approved") : t("tp.notApproved")}</span>
            </div>
            <div className="gate-cols">
              <div className="gate-col open" data-testid="open-paths">
                <h3>{t("tp.open", { n: plan.connections?.length ?? 0 })}</h3>
                {plan.connections?.length ? plan.connections.map((c, i) => (
                  <div className="path" key={i}>
                    <span>{name(c.from_host)}</span>
                    <span className="wire">{c.port ? `${c.protocol ?? "tcp"}/${c.port}` : t("tp.anyPort")}</span>
                    <span className="to">{name(c.to_host)}</span>
                    {c.reason && <span className="why">{c.reason}</span>}
                  </div>
                )) : <div className="muted" style={{ fontSize: 14 }}>{t("tp.noOpen")}</div>}
              </div>
              <div className="gate-col shut" data-testid="blocked-paths">
                <h3>{t("tp.shut", { n: blocked.length })}</h3>
                {blocked.length ? blocked.map((b, i) => (
                  <div className="path shut" key={i}>
                    <span>{name(b.from_host)}</span>
                    <span className="wire">{b.port ? `${b.protocol ?? "tcp"}/${b.port}` : t("tp.anyPort")}</span>
                    <span className="to">{name(b.to_host)}</span>
                    {b.reason && <span className="why">{b.reason}</span>}
                  </div>
                )) : <div className="muted" style={{ fontSize: 14 }}>{t("tp.noShut")}</div>}
                <div className="muted" style={{ fontSize: 13, marginTop: 10 }}>{t("tp.shutNote")}</div>
              </div>
            </div>
            <div className="gate-foot">
              {approved ? (
                <>
                  <div style={{ fontSize: 14 }}>
                    {t("tp.approvedBy", { who: approval?.approved_by ?? "—", when: fmtTime(approval?.approved_at) })}
                    {approval?.note ? <> {t("tp.approvedNote", { note: approval.note })}</> : null} {t("tp.approvedScope")}
                  </div>
                  <div className="row">
                    <Link to="/iac"><button className="small">{t("tp.toIac")}</button></Link>
                    <Link to="/deploy"><button className="small">{t("tp.toDeploy")}</button></Link>
                  </div>
                </>
              ) : (
                <>
                  <div style={{ fontSize: 14 }}>{t("tp.beforeApprove")}</div>
                  <div className="row approve-row">
                    <input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("tp.notePh")} disabled={approve.busy} aria-label={t("tp.note")} style={{ maxWidth: 420 }} />
                    <button className="primary" style={{ flex: "none" }} disabled={approve.busy || run.busy} onClick={() => approve.run()}>
                      {approve.busy ? <><span className="spinner" /> {t("tp.approving")}</> : t("tp.approve")}
                    </button>
                  </div>
                </>
              )}
              <ApiNotice error={approve.error} what={t("tp.approveWhat")} />
            </div>
          </section>

          <details className="card flush deploy-more" style={{ overflowX: "auto" }}>
              <summary>{t("tp.rules")} <span className="muted" style={{ fontSize: 13 }}>{plan.access_rules?.length ?? 0}</span></summary>
              {plan.access_rules?.length ? (
                <table className="tbl">
                  <thead><tr><th>{t("tp.col.action")}</th><th>{t("tp.col.from")}</th><th>{t("tp.col.to")}</th><th>{t("tp.col.port")}</th></tr></thead>
                  <tbody>
                    {plan.access_rules.map((r, i) => (
                      <tr key={i}>
                        <td className={r.action === "deny" ? "status-FAIL" : "status-PASS"}>{r.action === "deny" ? t("tp.deny") : r.action === "allow" ? t("tp.allow") : "—"}</td>
                        <td>{name(r.from)}</td><td>{name(r.to)}</td><td className="mono">{r.port ?? t("tp.any")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <Empty>{t("tp.noRules")}</Empty>}
            </details>

          {plan.notes?.length ? (
            <details className="card deploy-more" open={!(plan.connections?.length)}>
              <summary>{t("tp.notes")} <span className="muted" style={{ fontSize: 13 }}>{plan.notes.length}</span></summary>
              {/* Known planner notes are shown in the UI language. An unknown note is kept as the planner wrote it, because it may explain a closed path. */}
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 14 }}>{plan.notes.map((n, i) => <li key={i} lang={noteText(n) ? undefined : "en"}>{noteText(n) ?? n}</li>)}</ul>
            </details>
          ) : null}
        </>
      )}

      <NextStep prev={{ to: "/deps", label: t("stage.deps") }} next={{ to: "/iac", label: t("stage.iac") }} />
    </div>
  );
}

export function TopologyPage() {
  const { ir } = useScenario();
  return <ScenarioGate title={t("tp.title")}>{ir && <Body ir={ir} />}</ScenarioGate>;
}
