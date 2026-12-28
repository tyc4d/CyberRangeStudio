import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useAuth } from "../lib/auth";
import { api, type ApiError, type FlagResult, type LabView } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { ApiNotice, Busy, Empty, Notice, PageHead } from "../components/ui";
import { getLocale, joinList, useT, type MsgKey } from "../i18n";

// The student's own lab: start it, run commands in it from the in-browser terminal, stop it.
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
function Terminal({ enabled }: { enabled: boolean }) {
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
        <h3 className="lab-step">{t("lab.term.title")}</h3>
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

function ReadyPanel({ lab, onStop, stopping }: { lab: LabView; onStop: () => void; stopping: boolean }) {
  const t = useT();
  const targets = lab.target_hint?.targets ?? [];
  return (
    <div className="card lab-card">
      <h2>{t("lab.ready.title")}</h2>
      <p className="muted">{t("lab.ready.expires", { time: fmtTime(lab.expires_at) })}</p>

      <Terminal enabled={lab.terminal_ready === true && !stopping} />

      <h3 className="lab-step">{t("lab.step.targets")}</h3>
      <p>{targets.length ? t("lab.targets", { list: joinList(targets) }) : t("lab.targetsNone")}</p>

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
  if (!mine) return ex.error ? <ApiNotice error={ex.error} what={t("flag.what")} onRetry={() => void ex.reload()} /> : null;

  const solved = last?.solved ?? mine.solved;
  const attempts = last?.attempts ?? mine.attempts;
  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const v = value.trim();
    if (!v) return;
    const r = await submit.run(v);
    if (r) { setLast(r); if (r.correct) setValue(""); }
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
      {solved ? (
        <Notice kind="info" title={t("flag.solvedTitle")}>{t("flag.solvedBody", { n: attempts })}</Notice>
      ) : (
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
        : <ApiNotice error={err} what={t("flag.submit")} />)}
      <p className="muted" data-testid="flag-attempts">{t("flag.attempts", { n: attempts })}</p>
    </div>
  );
}

export function StudentPage() {
  const t = useT();
  const { user } = useAuth();
  const lab = useLoad(() => api.student.lab(), []);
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
    body = <ReadyPanel lab={view} onStop={() => void onStop()} stopping={stop.busy} />;
  }

  return (
    <div className="page student-page">
      <PageHead title={t("student.title")} desc={t("student.welcome", { name: user?.username ?? "" })} />
      <ApiNotice error={lab.error} what={t("lab.what")} onRetry={() => void lab.reload()} />
      <ActionError error={start.error} what={t("lab.start")} />
      <ActionError error={stop.error} what={t("lab.stop")} />
      {body}
      {/* Phase 5: flag box (exercise catalog + scoring). */}
      <section className="lab-flag-slot" data-slot="flag"><FlagBox /></section>
    </div>
  );
}
