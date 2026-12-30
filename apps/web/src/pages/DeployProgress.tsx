import { Check, Minus, X } from "lucide-react";
import { fmtTime } from "../components/ui";
import type { RunView, StageView } from "../lib/deployEvents";
import { t, type MsgKey } from "../i18n";

const LABEL: Record<string, MsgKey> = {
  preflight: "dp.stage.preflight", vm_clone: "dp.stage.vmClone", vm_stop: "dp.stage.vmStop", rollback: "dp.stage.rollback",
  vm_start: "dp.stage.vmStart", files: "dp.stage.files", compose_up: "dp.stage.services", isolation: "dp.stage.isolation",
  ready: "dp.stage.ready", flag: "dp.stage.flag", cleanup: "dp.stage.cleanup",
};
const STATE: Record<StageView["state"], MsgKey> = {
  waiting: "dp.stage.waiting", running: "dp.stage.running", ok: "dp.stage.ok", failed: "dp.stage.failed", skipped: "dp.stage.skipped",
};

function Mark({ s, live }: { s: StageView; live: boolean }) {
  if (s.state === "running" && live) return <span className="spinner" />;
  if (s.state === "ok") return <Check size={13} strokeWidth={3} />;
  if (s.state === "failed") return <X size={13} strokeWidth={3} />;
  if (s.state === "skipped") return <Minus size={13} strokeWidth={3} />;
  return null;
}

/** The stages of one deployment run, exactly as the server reported them. No percentage: the server does not know one. */
export function DeployProgress({ run, connected, elapsed, details = {} }: { run: RunView; connected: boolean; elapsed?: number; details?: Record<string, string> }) {
  const title: MsgKey = run.active ? (run.action === "up" ? "dp.busyUp" : "dp.run.resetting")
    : run.action === "up" ? "dp.run.lastUp" : "dp.run.lastReset";
  const result: MsgKey | null = run.active ? null : run.alreadyRunning ? "dp.run.already" : run.planned ? "dp.run.planned" : run.ok ? "dp.run.ok" : "dp.run.failed";
  const now = run.stages.find((s) => s.state === "running");
  return (
    <section className="card deploy-run" aria-labelledby="deploy-run-title" data-testid="deploy-progress" data-active={run.active}>
      <div className="row">
        <h2 id="deploy-run-title" style={{ margin: 0 }}>{t(title)}</h2>
        {result && <span className={run.ok ? run.planned ? "muted" : "status-PASS" : "status-FAIL"} data-testid="deploy-run-result">{t(result)}</span>}
        <span className="muted" style={{ marginLeft: "auto", fontSize: 13 }}>
          {run.active && elapsed !== undefined ? t("busy.elapsed", { n: elapsed }) : t("dp.run.startedAt", { time: fmtTime(run.startedAt) })}
        </span>
      </div>
      <ol className="deploy-steps">
        {run.stages.map((s) => (
          <li key={s.id} data-state={s.state} data-stage={s.id} aria-current={s.state === "running" ? "step" : undefined}>
            <span className="deploy-steps__mark" aria-hidden><Mark s={s} live={connected} /></span>
            <span className="deploy-steps__name">{LABEL[s.id] ? t(LABEL[s.id]) : s.id}</span>
            <span className="deploy-steps__state">{t(STATE[s.state])}{s.seconds !== undefined && s.seconds > 0 && ` · ${t("dp.stage.seconds", { n: s.seconds })}`}</span>
            {s.state === "failed" && details[s.id] && (
              <details className="tech-details"><summary>{t("notice.techDetails")}</summary><div className="mono muted" style={{ overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>{details[s.id]}</div></details>
            )}
          </li>
        ))}
      </ol>
      {run.active && !connected && <div className="muted" style={{ fontSize: 14 }}>{t("dp.run.offline")}</div>}
      {/* One short line for screen readers, instead of re-reading the whole list on each change. */}
      <span className="sr-only" role="status">{now ? `${LABEL[now.id] ? t(LABEL[now.id]) : now.id}: ${t(STATE.running)}` : result ? t(result) : ""}</span>
    </section>
  );
}
