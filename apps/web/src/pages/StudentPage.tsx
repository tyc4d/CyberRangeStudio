import { useEffect, useState } from "react";
import { useAuth } from "../lib/auth";
import { api, type ApiError, type LabView } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { ApiNotice, Busy, Empty, Notice, PageHead } from "../components/ui";
import { getLocale, joinList, useT, type MsgKey } from "../i18n";

// The student's own lab: start it, see how to connect with SSH, stop it.
// Phase 5 adds the flag box in the slot marked below. Scoring is not part of this page yet.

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
  key_unavailable: "lab.err.key_unavailable",
};
const codeOf = (e: ApiError | null): string | undefined => {
  const d = e?.data as { code?: unknown } | undefined;
  return typeof d?.code === "string" ? d.code : undefined;
};

function fmtTime(epoch?: number | null): string {
  if (!epoch) return "—";
  return new Date(epoch * 1000).toLocaleTimeString(getLocale() === "en" ? "en-US" : "zh-TW", { hour: "2-digit", minute: "2-digit" });
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const t = useT();
  const [done, setDone] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* clipboard blocked */ }
  };
  return <button className="small" onClick={copy} aria-label={label}>{done ? t("lab.copied") : t("lab.copy")}</button>;
}

function ActionError({ error, what }: { error: ApiError | null; what: string }) {
  const t = useT();
  if (!error) return null;
  const key = ERROR_KEYS[codeOf(error) ?? ""];
  if (key) return <Notice kind="err" title={t("notice.failed", { what })}>{t(key)}</Notice>;
  return <ApiNotice error={error} what={what} />;
}

function ReadyPanel({ lab, onStop, stopping }: { lab: LabView; onStop: () => void; stopping: boolean }) {
  const t = useT();
  const c = lab.connection!;
  const download = useAction(async () => {
    const { filename, text } = await api.student.key();
    const url = URL.createObjectURL(new Blob([text], { type: "application/octet-stream" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  const targets = lab.target_hint?.targets ?? [];
  return (
    <div className="card lab-card">
      <h2>{t("lab.ready.title")}</h2>
      <p className="muted">{t("lab.ready.expires", { time: fmtTime(lab.expires_at) })}</p>

      <h3 className="lab-step">{t("lab.step.key")}</h3>
      <div className="row">
        <button className="primary" onClick={() => void download.run()} disabled={!c.key_available || download.busy}>
          {t("lab.key.download")}
        </button>
        <span className="muted mono">{c.key_filename}</span>
      </div>
      {!c.key_available && <Notice kind="warn">{t("lab.key.lost")}</Notice>}
      <ActionError error={download.error} what={t("lab.key.download")} />
      <p className="muted">{t("lab.key.chmod", { file: c.key_filename })}</p>

      <h3 className="lab-step">{t("lab.step.connect")}</h3>
      <div className="lab-cmd">
        <pre className="mono">{c.ssh_command}</pre>
        <CopyButton text={c.ssh_command} label={t("lab.copyCommand")} />
      </div>
      <dl className="kv">
        <dt>{t("lab.gateway")}</dt><dd className="mono">{c.gateway_user}@{c.gateway_host}:{c.gateway_port}</dd>
        <dt>{t("lab.labHost")}</dt><dd className="mono">{c.username}@{c.host}:{c.port}</dd>
        {c.key_fingerprint && (<><dt>{t("lab.fingerprint")}</dt><dd className="mono">{c.key_fingerprint}</dd></>)}
      </dl>
      <details className="lab-config">
        <summary>{t("lab.sshConfig")}</summary>
        <p className="muted">{t("lab.sshConfigHelp", { file: c.key_filename })}</p>
        <div className="lab-cmd">
          <pre className="mono">{c.ssh_config}</pre>
          <CopyButton text={c.ssh_config} label={t("lab.copyConfig")} />
        </div>
      </details>

      <h3 className="lab-step">{t("lab.step.targets")}</h3>
      <p>{targets.length ? t("lab.targets", { list: joinList(targets) }) : t("lab.targetsNone")}</p>

      <div className="row lab-actions">
        <button className="danger" onClick={onStop} disabled={stopping}>{t("lab.stop")}</button>
      </div>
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
  } else if (state === "ready" && view.connection) {
    body = <ReadyPanel lab={view} onStop={() => void onStop()} stopping={stop.busy} />;
  }

  return (
    <div className="page student-page">
      <PageHead title={t("student.title")} desc={t("student.welcome", { name: user?.username ?? "" })} />
      <ApiNotice error={lab.error} what={t("lab.what")} onRetry={() => void lab.reload()} />
      <ActionError error={start.error} what={t("lab.start")} />
      <ActionError error={stop.error} what={t("lab.stop")} />
      {body}
      {/* Phase 5 slot: the flag box goes here (exercise catalog + scoring). Intentionally empty for now. */}
      <section className="lab-flag-slot" data-slot="flag" />
    </div>
  );
}
