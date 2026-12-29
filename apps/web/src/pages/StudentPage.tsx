import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useAuth } from "../lib/auth";
import { api, type ApiError, type Difficulty, type FlagResult, type LabBrief, type LabTarget, type LabView } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { ApiNotice, Busy, Empty, Notice, PageHead } from "../components/ui";
import { getLocale, joinList, useT, type MsgKey } from "../i18n";

// The student's own lab: start it, run commands in it from the in-browser terminal, stop it.
// The mission briefing, attack box and target cards come from a separate request; the lab works without them.
// Phase 5: the flag box below the lab panel submits the flag for the student's assigned exercise.

const POLL_MS = 4000;
const WAITING = new Set(["queued", "provisioning", "stopping"]);

/** Error codes the lab API sends (detail.code) mapped to plain-language messages. */
const ERROR_KEYS: Record<string, MsgKey> = {
  no_assignment: "lab.err.no_assignment",
  not_assigned: "lab.err.no_assignment",
  service_unavailable: "lab.err.service_unavailable",
  capacity_full: "lab.err.capacity_full",
  not_ready: "lab.err.not_ready",
  farm_busy: "lab.err.farm_busy",
  isolation_failed: "lab.err.isolation_failed",
  provision_failed: "lab.err.provision_failed",
  lab_not_ready: "lab.err.lab_not_ready",
  bad_command: "lab.err.bad_command",
  exec_busy: "lab.err.exec_busy",
  lab_busy: "lab.err.lab_busy",
  exec_timeout: "lab.err.exec_timeout",
  exec_failed: "lab.err.exec_failed",
};
const codeOf = (e: ApiError | null): string | undefined => {
  const d = e?.data as { code?: unknown } | undefined;
  return typeof d?.code === "string" ? d.code : undefined;
};

function fmtTime(epoch?: number | null): string {
  if (!epoch) return "—";
  return new Date(epoch * 1000).toLocaleTimeString(getLocale() === "en" ? "en-US" : "zh-TW", { hour: "2-digit", minute: "2-digit" });
}

function ActionError({ error, what }: { error: ApiError | null; what: string }) {
  const t = useT();
  if (!error) return null;
  const key = ERROR_KEYS[codeOf(error) ?? ""];
  if (key) return <Notice kind="err" title={t("notice.failed", { what })}>{t(key)}</Notice>;
  return <ApiNotice error={error} what={what} />;
}

const TERM_MAX_ENTRIES = 200;     // scrollback entries kept in the page
const TERM_MAX_COMMAND = 4096;    // same limit as the server

interface TermEntry { id: number; command: string; stdout: string; stderr: string; exitcode: number | null; error?: string }

/** In-browser terminal: each command runs in the student's own lab through the server. */
function Terminal({ enabled, kali }: { enabled: boolean; kali: boolean }) {
  const t = useT();
  const [entries, setEntries] = useState<TermEntry[]>([]);
  const [value, setValue] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [histPos, setHistPos] = useState<number | null>(null);
  const run = useAction((command: string) => api.student.exec(command));
  const nextId = useRef(1);
  const scroller = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [entries]);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const command = value.trim();
    if (!command || run.busy || !enabled) return;
    setValue("");
    setHistPos(null);
    setHistory((h) => (h[h.length - 1] === command ? h : [...h, command].slice(-100)));
    const r = await run.run(command);
    const id = nextId.current++;
    const entry: TermEntry = r
      ? { id, command, stdout: r.stdout, stderr: r.stderr, exitcode: r.exitcode }
      : { id, command, stdout: "", stderr: "", exitcode: null, error: "failed" };
    setEntries((list) => [...list, entry].slice(-TERM_MAX_ENTRIES));
    input.current?.focus();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    if (!history.length) return;
    e.preventDefault();
    let pos = histPos ?? history.length;
    pos = e.key === "ArrowUp" ? Math.max(0, pos - 1) : Math.min(history.length, pos + 1);
    setHistPos(pos === history.length ? null : pos);
    setValue(pos === history.length ? "" : history[pos]);
  };

  return (
    <div className="lab-term" data-testid="lab-terminal">
      <div className="lab-term-head">
        <h3 className="lab-step">{kali ? `${t("brief.attacker")} · ${t("lab.term.title")}` : t("lab.term.title")}</h3>
        {entries.length > 0 && (
          <button type="button" className="small" onClick={() => setEntries([])}>{t("lab.term.clear")}</button>
        )}
      </div>
      <p className="muted">{t("lab.term.help")}</p>
      <div className="lab-term-screen" ref={scroller} role="log" aria-live="polite" aria-label={t("lab.term.output")}>
        {entries.length === 0 && <pre className="mono lab-term-empty">{t("lab.term.empty")}</pre>}
        {entries.map((en) => (
          <pre key={en.id} className="mono lab-term-entry">
            <span className="lab-term-cmd">$ {en.command}</span>{"\n"}
            {en.stdout}
            {en.stderr && <span className="lab-term-err">{en.stderr}</span>}
            {en.exitcode !== null && en.exitcode !== 0 && (
              <span className="lab-term-exit">{t("lab.term.exit", { code: en.exitcode })}</span>
            )}
            {en.error && <span className="lab-term-exit">{t("lab.term.failed")}</span>}
          </pre>
        ))}
        {run.busy && <div className="lab-term-busy"><Busy label={t("lab.term.running")} /></div>}
      </div>
      <form className="lab-term-form" onSubmit={(e) => void onSubmit(e)}>
        <span className="mono lab-term-prompt" aria-hidden="true">$</span>
        <input id="lab-term-input" ref={input} className="mono" aria-label={t("lab.term.label")} value={value} autoComplete="off" autoCapitalize="off"
          autoCorrect="off" spellCheck={false} maxLength={TERM_MAX_COMMAND} disabled={!enabled}
          placeholder={enabled ? t("lab.term.placeholder") : t("lab.term.notReady")}
          onChange={(e) => setValue(e.target.value)} onKeyDown={onKeyDown} />
        <button className="primary" type="submit" disabled={!enabled || run.busy || !value.trim()}>{t("lab.term.run")}</button>
      </form>
      {!enabled && <Notice kind="info">{t("lab.term.notReady")}</Notice>}
      <ActionError error={run.error} what={t("lab.term.run")} />
    </div>
  );
}

function DifficultyBadge({ level }: { level: Difficulty }) {
  const t = useT();
  const cls = { easy: "approved", medium: "pending", hard: "insufficient" }[level] ?? "";
  return <span className={`badge ${cls}`}>{t(`flag.difficulty.${level}` as MsgKey)}</span>;
}

const PROSE = { margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" } as const;
const MACHINE_NAME = { marginRight: "auto", minWidth: 0, overflowWrap: "anywhere", fontSize: 15, color: "var(--text)" } as const;
const TARGET_PILL: Record<LabTarget["status"], string> = { provisioning: "status-PARTIAL", up: "status-PASS", down: "status-FAIL" };

/** Scenario story and objective. The text comes from the API and is shown as received. */
function BriefingCard({ briefing }: { briefing: LabBrief["briefing"] }) {
  const t = useT();
  return (
    <section className="card lab-card" data-testid="lab-briefing">
      <div className="flag-head">
        <h2>{t("brief.title")}</h2>
        {briefing && <DifficultyBadge level={briefing.difficulty} />}
      </div>
      {briefing ? (
        <>
          <strong style={PROSE}>{briefing.title}</strong>
          <h3 className="lab-step">{t("brief.scenario")}</h3>
          <p style={PROSE}>{briefing.scenario}</p>
          <h3 className="lab-step">{t("brief.objective")}</h3>
          <p style={PROSE}>{briefing.objective}</p>
        </>
      ) : <Empty>{t("brief.none")}</Empty>}
    </section>
  );
}

function AttackerCard({ attacker, ready }: { attacker: LabBrief["attacker"]; ready: boolean }) {
  const t = useT();
  return (
    <div className="card lab-card" style={{ alignContent: "start" }} data-testid="lab-attacker">
      <div className="flag-head">
        <h3 style={MACHINE_NAME}>{t("brief.attacker")}</h3>
        <span className={`pill ${ready ? "status-PASS" : "status-NOT_TESTED"}`}>{t(ready ? "brief.attackerReady" : "brief.attackerWaiting")}</span>
      </div>
      {attacker.label && <div className="mono" style={PROSE}>{attacker.label}</div>}
      <p style={PROSE}>{t("brief.attackerAccess")}</p>
      {attacker.note && <p className="muted" style={PROSE}>{attacker.note}</p>}
    </div>
  );
}

function TargetCard({ target }: { target: LabTarget }) {
  const t = useT();
  return (
    <div className="card lab-card" style={{ alignContent: "start" }} data-testid="lab-target">
      <div className="flag-head">
        <h3 style={MACHINE_NAME}>{target.name}</h3>
        {target.difficulty && <DifficultyBadge level={target.difficulty} />}
        <span className={`pill ${TARGET_PILL[target.status] ?? "status-NOT_TESTED"}`}>{t(`brief.status.${target.status}` as MsgKey)}</span>
      </div>
      <p className="muted" style={PROSE}>{target.role}</p>
      <dl className="kv">
        <dt>{t("brief.ip")}</dt>
        <dd>{target.ip ? <strong className="mono">{target.ip}</strong> : <span className="muted">{t("brief.ipNone")}</span>}</dd>
      </dl>
      {target.ports.length ? (
        <table className="tbl" aria-label={`${target.name} · ${t("brief.ports")}`}>
          <thead><tr><th>{t("brief.port")}</th><th>{t("brief.proto")}</th><th>{t("brief.service")}</th></tr></thead>
          <tbody>
            {target.ports.map((p) => (
              <tr key={`${p.proto}-${p.port}`}>
                <td className="mono">{p.port}</td>
                <td className="mono">{p.proto}</td>
                <td style={{ overflowWrap: "anywhere" }}>{p.service}{p.version && <div className="muted">{p.version}</div>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="muted" style={PROSE}>{t("brief.portsNone")}</p>}
    </div>
  );
}

/** The student's attack box next to the machines it can attack. */
function Machines({ brief, ready }: { brief: LabBrief; ready: boolean }) {
  const t = useT();
  return (
    <section aria-label={t("brief.machines")}>
      <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 320px), 1fr))" }}>
        <AttackerCard attacker={brief.attacker} ready={ready} />
        {brief.targets.map((x) => <TargetCard key={x.id} target={x} />)}
        {brief.targets.length === 0 && <div className="card"><Empty>{t("brief.noTargets")}</Empty></div>}
      </div>
    </section>
  );
}

/** Kill-chain steps. Closed by default, because they give away the solution. */
function Hints({ hints }: { hints: NonNullable<LabBrief["hints"]> }) {
  const t = useT();
  return (
    <details className="card deploy-more" data-testid="lab-hints">
      <summary>{t("brief.hints")} <span className="muted">{t("brief.hintsNote")}</span></summary>
      <ol style={{ paddingLeft: 24 }}>
        {[...hints].sort((a, b) => a.step - b.step).map((h, i) => <li key={i} value={h.step} style={PROSE}>{h.text}</li>)}
      </ol>
    </details>
  );
}

function ReadyPanel({ lab, brief, onStop, stopping }: { lab: LabView; brief: LabBrief | null; onStop: () => void; stopping: boolean }) {
  const t = useT();
  const targets = lab.target_hint?.targets ?? [];
  return (
    <div className="card lab-card">
      <h2>{t("lab.ready.title")}</h2>
      <p className="muted">{t("lab.ready.expires", { time: fmtTime(lab.expires_at) })}</p>

      <Terminal enabled={lab.terminal_ready === true && !stopping} kali={brief?.attacker.kind === "kali"} />

      {/* The target cards replace this line when the brief has targets. */}
      {!brief?.targets.length && (
        <>
          <h3 className="lab-step">{t("lab.step.targets")}</h3>
          <p>{targets.length ? t("lab.targets", { list: joinList(targets) }) : t("lab.targetsNone")}</p>
        </>
      )}

      <div className="row lab-actions">
        <button className="danger" onClick={onStop} disabled={stopping}>{t("lab.stop")}</button>
      </div>
    </div>
  );
}

/** The student's assigned exercise and its flag box. Shows nothing until an exercise is assigned. */
function FlagBox() {
  const t = useT();
  const ex = useLoad(() => api.student.exercise(), []);
  const [value, setValue] = useState("");
  const [last, setLast] = useState<FlagResult | null>(null);
  const submit = useAction((v: string) => api.student.submitFlag(v));
  const mine = ex.data?.exercise;
  // What the server says now wins over the result of the last submission: when the exercise changed on the server
  // (a re-check of the lab's flag, another flag source, a reset of progress) the remembered result is dropped.
  const serverState = mine ? `${mine.scenario_id}:${mine.flag_state ?? ""}:${mine.solved}:${mine.attempts}` : "";
  useEffect(() => { setLast(null); }, [serverState]);
  // The lab can change without this page doing anything, so the exercise is read again regularly.
  useEffect(() => {
    const timer = window.setInterval(() => { void ex.reload(true); }, 15000);
    return () => window.clearInterval(timer);
  }, []); // eslint-disable-line
  if (!mine) return ex.error ? <ApiNotice error={ex.error} what={t("flag.what")} onRetry={() => void ex.reload()} /> : null;

  const solved = last?.solved ?? mine.solved;
  const attempts = last?.attempts ?? mine.attempts;
  // A planted exercise can be scored only while the caller's own lab holds a checked flag.
  const flagState = mine.flag_state;
  const waiting = !!flagState && flagState !== "planted";
  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const v = value.trim();
    if (!v) return;
    const r = await submit.run(v);
    if (r) { setLast(r); if (r.correct) setValue(""); } else void ex.reload(true);
  };
  const err = submit.error;
  const code = codeOf(err);
  const retry = (err?.data as { retry_after?: number } | undefined)?.retry_after;

  return (
    <div className="card flag-card" data-testid="flag-box">
      <div className="flag-head">
        <h2>{t("flag.title")}</h2>
        <span className="badge">{t(`flag.difficulty.${mine.difficulty}` as MsgKey)}</span>
        {solved && <span className="badge validated" data-testid="flag-solved">{t("flag.solved")}</span>}
      </div>
      <p><strong>{mine.title}</strong></p>
      {mine.description && <p className="muted flag-desc">{mine.description}</p>}
      {mine.objective && <p data-testid="flag-objective">{t(`flag.objective.${mine.objective.kind}` as MsgKey)}</p>}
      {!solved && waiting && (
        <Notice kind={flagState === "planned" || flagState === "planting" ? "info" : "warn"}>
          {t(flagState === "planned" ? "flag.state.planned" : flagState === "planting" ? "flag.state.planting" : "flag.state.notReady")}
          <div style={{ marginTop: 8 }}><button className="small" type="button" onClick={() => void ex.reload(true)} disabled={ex.loading}>{t("flag.state.recheck")}</button></div>
        </Notice>
      )}
      {solved ? (
        <Notice kind="info" title={t("flag.solvedTitle")}>{t("flag.solvedBody", { n: attempts })}</Notice>
      ) : waiting ? null : (
        <form className="flag-form" onSubmit={(e) => void onSubmit(e)}>
          <label htmlFor="flag-input" className="muted">{t("flag.label")}</label>
          <div className="flag-row">
            <input id="flag-input" className="mono" value={value} autoComplete="off" spellCheck={false} maxLength={512}
              placeholder={t("flag.placeholder")} onChange={(e) => setValue(e.target.value)} />
            <button className="primary" type="submit" disabled={submit.busy || !value.trim()}>{t("flag.submit")}</button>
          </div>
        </form>
      )}
      {!solved && last && !last.correct && <Notice kind="warn">{t("flag.wrong")}</Notice>}
      {err && (code === "rate_limited"
        ? <Notice kind="warn">{t("flag.rateLimited", { s: retry ?? 60 })}</Notice>
        : code === "no_exercise" ? <Notice kind="warn">{t("flag.noExercise")}</Notice>
        : code === "flag_not_ready" ? <Notice kind="warn">{t("flag.state.notReady")}</Notice>
        : <ApiNotice error={err} what={t("flag.submit")} />)}
      <p className="muted" data-testid="flag-attempts">{t("flag.attempts", { n: attempts })}</p>
    </div>
  );
}

export function StudentPage() {
  const t = useT();
  const { user } = useAuth();
  const lab = useLoad(() => api.student.lab(), []);
  const briefLoad = useLoad(() => api.student.getLabBrief(), []);
  const start = useAction(() => api.student.start());
  const stop = useAction(() => api.student.stop());
  const view = lab.data;
  const state = view?.state;

  // Poll while the lab is changing state; stop polling once it settles.
  useEffect(() => {
    if (!state || !WAITING.has(state)) return;
    const id = setInterval(() => void lab.reload(true), POLL_MS);
    return () => clearInterval(id);
  }, [state]); // eslint-disable-line

  // After a failed refresh the last brief can be out of date (old IPs or status), so do not show it.
  const brief = briefLoad.error ? null : briefLoad.data;

  // Target IPs and status change with the lab. The first known state needs no refresh: the brief loads on mount.
  const lastState = useRef(state);
  useEffect(() => {
    const changed = lastState.current !== undefined && lastState.current !== state;
    lastState.current = state;
    if (changed) void briefLoad.reload(true);
  }, [state]); // eslint-disable-line

  // A target can still be starting after the lab is ready.
  const targetsStarting = state === "ready" && !!brief?.targets.some((x) => x.status === "provisioning");
  useEffect(() => {
    if (!targetsStarting) return;
    const id = setInterval(() => void briefLoad.reload(true), POLL_MS);
    return () => clearInterval(id);
  }, [targetsStarting]); // eslint-disable-line

  const onStart = async () => { const v = await start.run(); if (v) lab.setData(v); };
  const onStop = async () => {
    if (!window.confirm(t("lab.stopConfirm"))) return;
    const v = await stop.run();
    if (v) lab.setData(v);
  };

  let body;
  if (!view) {
    body = lab.loading ? <Busy label={t("lab.loading")} /> : null;
  } else if (state === "none") {
    body = view.service_available ? (
      <Empty>
        <strong>{t("lab.none.title")}</strong>
        <div>{t("lab.none.body")}</div>
        <div className="lab-actions"><button className="primary" onClick={() => void onStart()} disabled={start.busy}>{t("lab.start")}</button></div>
      </Empty>
    ) : (
      <Notice kind="warn" title={t("lab.unavailable.title")}>{t("lab.unavailable.body")}</Notice>
    );
  } else if (state === "queued") {
    body = (
      <Notice kind="info" title={t("lab.queued.title")}
        action={<button className="small" onClick={() => void onStop()} disabled={stop.busy}>{t("lab.cancel")}</button>}>
        {t("lab.queued.body", { n: view.queue_position ?? 1 })}
      </Notice>
    );
  } else if (state === "provisioning") {
    body = (
      <div className="card lab-card">
        <Busy label={t("lab.provisioning")} />
        <p className="muted">{t("lab.provisioningBody")}</p>
        <div className="lab-actions"><button className="small" onClick={() => void onStop()} disabled={stop.busy}>{t("lab.cancel")}</button></div>
      </div>
    );
  } else if (state === "stopping") {
    body = (
      <div className="card lab-card">
        <Busy label={t("lab.stopping")} />
        {view.cleanup_pending && <p className="muted">{t("lab.cleanupPending")}</p>}
      </div>
    );
  } else if (state === "error") {
    body = (
      <Notice kind="err" title={t("lab.error.title")}
        action={<button className="small" onClick={() => void onStart()} disabled={start.busy}>{t("lab.startAgain")}</button>}>
        {t(ERROR_KEYS[view.error_code ?? ""] ?? "lab.err.provision_failed")}
      </Notice>
    );
  } else if (state === "ready") {
    body = <ReadyPanel lab={view} brief={brief} onStop={() => void onStop()} stopping={stop.busy} />;
  }

  const ready = state === "ready";
  const machines = brief && <Machines brief={brief} ready={ready && view?.terminal_ready === true && !stop.busy} />;

  return (
    <div className="page student-page">
      <PageHead title={t("student.title")} desc={t("student.welcome", { name: user?.username ?? "" })} />
      <ApiNotice error={lab.error} what={t("lab.what")} onRetry={() => void lab.reload()} />
      <ActionError error={start.error} what={t("lab.start")} />
      <ActionError error={stop.error} what={t("lab.stop")} />
      {brief ? <BriefingCard briefing={brief.briefing} />
        : briefLoad.loading ? <div className="card"><Busy label={t("brief.loading")} /></div>
        : (
          <div className="row muted" data-testid="lab-brief-unavailable">
            <span>{t("brief.unavailable")}</span>
            <button type="button" className="small" onClick={() => void briefLoad.reload()}>{t("brief.retry")}</button>
          </div>
        )}
      {/* Ready: target addresses go above the terminal. Before that, the start button comes first. */}
      {ready && machines}
      {body}
      {!ready && machines}
      {brief?.hints?.length ? <Hints hints={brief.hints} /> : null}
      {/* Phase 5: flag box (exercise catalog + scoring). */}
      {/* Keyed by the lab and its state: a new, stopped or restarted lab is a new flag round, so the box loads the
          exercise again and forgets the result of the last submission. */}
      <section className="lab-flag-slot" data-slot="flag"><FlagBox key={`${view?.lab_id ?? "none"}:${view?.state ?? "none"}`} /></section>
    </div>
  );
}
