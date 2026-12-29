import { useEffect, useState, type FormEvent } from "react";
import { api, type Difficulty, type Exercise, type FlagSource, type ProgressRow } from "../lib/api";
import { useAction, useLoad } from "../lib/hooks";
import { ApiNotice, Busy, Empty, Notice, PageHead } from "../components/ui";
import { FlagStateBadge, PlanFlagText } from "../components/FlagState";
import { getLocale, useT, type MsgKey } from "../i18n";

// Instructor exercises (student-platform Phase 5): (a) mark a scenario as an exercise and set its flag,
// An approved plan with a flag placement creates a "planted" exercise by itself: the system plants a different flag in each lab,
// and the instructor can still switch to a typed flag or the exploit marker.
// (b) assign it to students, (c) see who solved what. Delete, revoke and reset ask for confirmation first. The API never sends a flag value back.

const DIFFICULTIES: Difficulty[] = ["easy", "medium", "hard"];

function fmtDateTime(epoch?: number | null): string {
  if (!epoch) return "—";
  return new Date(epoch * 1000).toLocaleString(getLocale() === "en" ? "en-US" : "zh-TW",
    { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function CatalogCard({ exercises, assignments, onSaved, onChanged }: {
  exercises: Exercise[]; assignments: ProgressRow[] | null; onSaved: () => void; onChanged: () => void;
}) {
  const t = useT();
  const scenarios = useLoad(() => api.listScenarios(), []);
  const [sid, setSid] = useState("");
  const [title, setTitle] = useState("");
  const [difficulty, setDifficulty] = useState<Difficulty>("medium");
  const [description, setDescription] = useState("");
  const [source, setSource] = useState<FlagSource>("value");
  const [flag, setFlag] = useState("");
  const [saved, setSaved] = useState(false);
  const existing = exercises.find((e) => e.scenario_id === sid);
  const markers = useLoad(() => api.exercises.markers(sid), [sid], !!sid);
  const marker = markers.data?.markers[0];
  const save = useAction(() => api.exercises.save(sid, {
    title: title.trim(), difficulty, description,
    ...(source === "marker" ? { seed_from_marker: true }
      : source === "planted" ? (existing?.flag_source === "planted" ? {} : { use_planted_flag: true })
      : flag.trim() ? { flag: flag.trim() } : {}),
  }));
  // The automatic flag can be chosen only when the approved plan says where it goes.
  const planFlag = existing?.plan_flag;
  const plantable = !!planFlag?.flag_placement && planFlag.approved;

  const [done, setDone] = useState("");
  const change = useAction((fn: () => Promise<unknown>) => fn().then(() => true));
  const onDelete = async (ex: Exercise) => {
    if (!window.confirm(t("ex.delete.confirm", { title: ex.title }))) return;
    setDone("");
    if (!(await change.run(() => api.exercises.remove(ex.scenario_id)))) return;
    setDone(t("ex.delete.done", { title: ex.title }));
    if (ex.scenario_id === sid) setSid("");
    onChanged();
  };
  const onRevokeAll = async (ex: Exercise) => {
    if (!window.confirm(t("ex.revokeAll.confirm", { title: ex.title }))) return;
    setDone("");
    if (!(await change.run(() => api.exercises.unassign(ex.scenario_id, { all: true })))) return;
    setDone(t("ex.revokeAll.done", { title: ex.title }));
    onChanged();
  };

  // Selecting a scenario loads its exercise into the form (or a blank form for a new one).
  useEffect(() => {
    setSaved(false);
    setFlag("");
    const ex = exercises.find((e) => e.scenario_id === sid);
    const name = scenarios.data?.find((s) => s.id === sid)?.name ?? "";
    setTitle(ex?.title ?? name);
    setDifficulty(ex?.difficulty ?? "medium");
    setDescription(ex?.description ?? "");
    setSource(ex?.flag_source ?? "value");
  }, [sid]); // eslint-disable-line

  const needsFlag = source === "value" && !flag.trim() && (!existing || existing.flag_source === "planted");
  const markerMissing = source === "marker" && !marker;
  const plantedMissing = source === "planted" && !plantable;
  const canSave = !!sid && !!title.trim() && !needsFlag && !markerMissing && !plantedMissing && !save.busy;
  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSaved(false);
    const r = await save.run();
    if (r) { setSaved(true); setFlag(""); onSaved(); }
  };

  return (
    <div className="card ex-card">
      <h2>{t("ex.catalog.title")}</h2>
      <p className="muted">{t("ex.catalog.desc")}</p>
      <ApiNotice error={scenarios.error} what={t("ex.scenarios")} onRetry={() => void scenarios.reload()} />
      <form className="ex-form" onSubmit={(e) => void onSubmit(e)}>
        <label>{t("ex.scenario")}
          <select value={sid} onChange={(e) => setSid(e.target.value)}>
            <option value="">{t("ex.scenarioPick")}</option>
            {(scenarios.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.name || s.id}</option>)}
          </select>
        </label>
        {sid && (<>
          {existing && <p className="muted">{t("ex.editing")}</p>}
          <label>{t("ex.titleField")}
            <input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
          </label>
          <label>{t("ex.difficulty")}
            <select value={difficulty} onChange={(e) => setDifficulty(e.target.value as Difficulty)}>
              {DIFFICULTIES.map((d) => <option key={d} value={d}>{t(`flag.difficulty.${d}` as MsgKey)}</option>)}
            </select>
          </label>
          <label>{t("ex.description")}
            <textarea rows={3} value={description} onChange={(e) => setDescription(e.target.value)} />
          </label>
          <fieldset className="ex-source">
            <legend>{t("ex.flagSource")}</legend>
            <label className="ex-radio"><input type="radio" name="flag-source" checked={source === "value"} onChange={() => setSource("value")} />{t("ex.source.value")}</label>
            <label className="ex-radio"><input type="radio" name="flag-source" checked={source === "marker"} onChange={() => setSource("marker")} />{t("ex.source.marker")}</label>
            {existing && (
              <label className="ex-radio"><input type="radio" name="flag-source" checked={source === "planted"} onChange={() => setSource("planted")} />{t("ex.source.planted")}</label>
            )}
          </fieldset>
          {source === "planted" ? (
            <Notice kind={plantable ? "info" : "warn"} title={t(plantable ? "ex.planted.title" : "ex.planted.unavailable")}>
              {plantable && <>{t("ex.planted.note")} </>}<PlanFlagText flag={planFlag} />
            </Notice>
          ) : source === "value" ? (
            <label>{t("ex.flag")}
              <input className="mono" value={flag} autoComplete="off" spellCheck={false} maxLength={512}
                placeholder={existing?.flag_set && existing.flag_source !== "planted" ? t("ex.flagKeep") : t("ex.flagPlaceholder")} onChange={(e) => setFlag(e.target.value)} />
            </label>
          ) : markers.loading ? <Busy label={t("ex.markerChecking")} /> : marker ? (
            <Notice kind={marker.validated ? "info" : "warn"} title={t("ex.marker.found")}>
              {marker.validated ? t("ex.marker.validated") : t("ex.marker.notValidated")}
            </Notice>
          ) : (
            <Notice kind="warn" title={t("ex.marker.none")}>{t("ex.marker.noneBody")}</Notice>
          )}
          <ApiNotice error={markers.error} what={t("ex.markerWhat")} />
          <div className="row">
            <button className="primary" type="submit" disabled={!canSave}>{existing ? t("ex.update") : t("ex.create")}</button>
            {needsFlag && <span className="muted">{t("ex.flagRequired")}</span>}
          </div>
        </>)}
      </form>
      <ApiNotice error={save.error} what={t("ex.save")} />
      {saved && <Notice kind="info">{t("ex.saved")}</Notice>}

      {exercises.length > 0 && (
        <table className="tbl ex-table">
          <thead><tr><th>{t("ex.titleField")}</th><th>{t("ex.difficulty")}</th><th>{t("ex.flagSource")}</th><th>{t("ex.assigned")}</th><th>{t("ex.actions")}</th></tr></thead>
          <tbody>
            {exercises.map((e) => {
              const names = assignments?.filter((a) => a.scenario_id === e.scenario_id).map((a) => a.username);
              return (
              <tr key={e.scenario_id} className={e.scenario_id === sid ? "sel" : ""}>
                <td data-label={t("ex.titleField")}>{e.title}</td>
                <td data-label={t("ex.difficulty")}>{t(`flag.difficulty.${e.difficulty}` as MsgKey)}</td>
                <td data-label={t("ex.flagSource")}>
                  {t(e.flag_source === "marker" ? "ex.source.marker" : e.flag_source === "planted" ? "ex.source.plantedShort" : "ex.source.value")}
                  {e.flag_source === "planted" && <div className="muted" style={{ fontSize: 13 }}><PlanFlagText flag={e.plan_flag} /></div>}
                </td>
                <td data-label={t("ex.assigned")} style={{ overflowWrap: "anywhere" }}>
                  {!names ? "—" : names.length === 0 ? <span className="muted">{t("ex.assigned.none")}</span> : names.join(", ")}
                </td>
                <td data-label={t("ex.actions")}>
                  <div className="row">
                    <button className="small" type="button" onClick={() => setSid(e.scenario_id)}>{t("ex.edit")}</button>
                    {!!names?.length && (
                      <button className="small" type="button" disabled={change.busy} onClick={() => void onRevokeAll(e)}>{t("ex.revokeAll")}</button>
                    )}
                    <button className="small danger" type="button" disabled={change.busy}
                      aria-label={t("ex.delete.label", { title: e.title })} onClick={() => void onDelete(e)}>{t("ex.delete")}</button>
                  </div>
                </td>
              </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <ApiNotice error={change.error} what={t("ex.change")} />
      {done && <Notice kind="info">{done}</Notice>}
    </div>
  );
}

function AssignCard({ exercises, onAssigned }: { exercises: Exercise[]; onAssigned: () => void }) {
  const t = useT();
  const students = useLoad(() => api.exercises.students(), []);
  const [selected, setSid] = useState("");
  const sid = exercises.some((e) => e.scenario_id === selected) ? selected : "";   // the exercise may be deleted
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [done, setDone] = useState(false);
  const assign = useAction(() => api.exercises.assign(sid, [...picked]));
  const toggle = (id: number) => {
    setDone(false);
    setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  };
  const onAssign = async () => {
    setDone(false);
    if (await assign.run()) { setDone(true); setPicked(new Set()); onAssigned(); }
  };
  const list = students.data?.students ?? [];

  return (
    <div className="card ex-card">
      <h2>{t("ex.assign.title")}</h2>
      {exercises.length === 0 ? <p className="muted">{t("ex.assign.noExercises")}</p> : (<>
        <label>{t("ex.assign.exercise")}
          <select value={sid} onChange={(e) => { setSid(e.target.value); setDone(false); }}>
            <option value="">{t("ex.assign.pick")}</option>
            {exercises.map((e) => <option key={e.scenario_id} value={e.scenario_id}>{e.title}</option>)}
          </select>
        </label>
        <ApiNotice error={students.error} what={t("ex.assign.students")} onRetry={() => void students.reload()} />
        {list.length === 0 && !students.loading ? <p className="muted">{t("ex.assign.noStudents")}</p> : (
          <fieldset className="ex-students">
            <legend>{t("ex.assign.students")}</legend>
            {list.map((s) => (
              <label key={s.id} className="ex-radio"><input type="checkbox" checked={picked.has(s.id)} onChange={() => toggle(s.id)} />{s.username}</label>
            ))}
          </fieldset>
        )}
        <div className="row">
          <button className="primary" disabled={!sid || picked.size === 0 || assign.busy} onClick={() => void onAssign()}>{t("ex.assign.button")}</button>
        </div>
        <ApiNotice error={assign.error} what={t("ex.assign.button")} />
        {done && <Notice kind="info">{t("ex.assign.done")}</Notice>}
      </>)}
    </div>
  );
}

function ProgressCard({ progress, onChanged }: {
  progress: ReturnType<typeof useLoad<{ progress: ProgressRow[] }>>; onChanged: () => void;
}) {
  const t = useT();
  const [done, setDone] = useState("");
  const change = useAction((fn: () => Promise<unknown>) => fn().then(() => true));
  const act = async (kind: "revoke" | "reset", r: ProgressRow) => {
    const vars = { student: r.username, title: r.title };
    if (!window.confirm(t(kind === "revoke" ? "ex.revoke.confirm" : "ex.reset.confirm", vars))) return;
    setDone("");
    const send = kind === "revoke" ? api.exercises.unassign : api.exercises.resetProgress;
    if (!(await change.run(() => send(r.scenario_id, { student_id: r.student_id })))) return;
    setDone(t(kind === "revoke" ? "ex.revoke.done" : "ex.reset.done", vars));
    onChanged();
  };
  const rows = progress.data?.progress ?? [];
  const solved = rows.filter((r) => r.solved).length;
  return (
    <div className="card ex-card">
      <div className="row ex-progress-head">
        <h2>{t("ex.progress.title")}</h2>
        <button className="small" onClick={() => void progress.reload()} disabled={progress.loading}>{t("ex.progress.refresh")}</button>
      </div>
      <ApiNotice error={progress.error} what={t("ex.progress.title")} onRetry={() => void progress.reload()} />
      {progress.loading && !progress.data ? <Busy label={t("ex.progress.loading")} /> : rows.length === 0 ? (
        <Empty>{t("ex.progress.empty")}</Empty>
      ) : (<>
        <p className="muted">{t("ex.progress.summary", { solved, total: rows.length })}</p>
        <table className="tbl ex-table" data-testid="progress-table">
          <thead><tr><th>{t("ex.progress.student")}</th><th>{t("ex.progress.exercise")}</th><th>{t("ex.progress.status")}</th><th>{t("ex.progress.flag")}</th><th>{t("ex.progress.attempts")}</th><th>{t("ex.progress.solvedAt")}</th><th>{t("ex.actions")}</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={`${r.student_id}-${r.scenario_id}`}>
                <td data-label={t("ex.progress.student")}>{r.username}</td>
                <td data-label={t("ex.progress.exercise")}>{r.title}</td>
                <td data-label={t("ex.progress.status")}>{r.solved
                  ? <span className="badge validated">{t("flag.solved")}</span>
                  : <span className="badge">{t("ex.progress.notSolved")}</span>}</td>
                <td data-label={t("ex.progress.flag")}>{r.flag_state ? <FlagStateBadge state={r.flag_state} /> : <span className="muted">{t("ex.progress.flagOwn")}</span>}</td>
                <td data-label={t("ex.progress.attempts")}>{r.attempts}</td>
                <td data-label={t("ex.progress.solvedAt")}>{fmtDateTime(r.solved_at)}</td>
                <td data-label={t("ex.actions")}>
                  <div className="row">
                    <button className="small" type="button" disabled={change.busy || r.attempts === 0}
                      aria-label={t("ex.reset.label", { student: r.username, title: r.title })} onClick={() => void act("reset", r)}>{t("ex.reset")}</button>
                    <button className="small danger" type="button" disabled={change.busy}
                      aria-label={t("ex.revoke.label", { student: r.username, title: r.title })} onClick={() => void act("revoke", r)}>{t("ex.revoke")}</button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </>)}
      <ApiNotice error={change.error} what={t("ex.change")} />
      {done && <Notice kind="info">{done}</Notice>}
    </div>
  );
}

export function ExercisesPage() {
  const t = useT();
  const list = useLoad(() => api.exercises.list(), []);
  const progress = useLoad(() => api.exercises.progress(), []);
  const refresh = () => { void list.reload(true); void progress.reload(true); };
  const exercises = list.data?.exercises ?? [];
  return (
    <div className="page exercises-page">
      <PageHead title={t("ex.title")} desc={t("ex.desc")} />
      <ApiNotice error={list.error} what={t("ex.title")} onRetry={() => void list.reload()} />
      <CatalogCard exercises={exercises} assignments={progress.data?.progress ?? null} onSaved={refresh} onChanged={refresh} />
      <AssignCard exercises={exercises} onAssigned={refresh} />
      <ProgressCard progress={progress} onChanged={refresh} />
    </div>
  );
}
