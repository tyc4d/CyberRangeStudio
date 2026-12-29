import { api, type FlagRound, type PlanFlag } from "../lib/api";
import { useLoad } from "../lib/hooks";
import { ApiNotice, Empty, Notice } from "./ui";
import { useT, type MsgKey } from "../i18n";
import type { FlagState } from "@contracts";

// Automatic exercise flag: where it goes (from the approved plan) and the state of each lab's flag.
// "Planted and checked" is shown only for a flag that the system read back from the lab. No flag value is shown here.

const REASONS = new Set(["placement_not_approved", "no_supported_placement", "vm_host_unsupported", "placement_rejected",
  "key_unavailable", "lab_context_rejected", "write_failed", "readback_failed", "readback_mismatch",
  "result_unknown_timeout", "result_unknown_interrupted", "state_not_recorded", "placement_not_deployed",
  "isolation_unconfirmed", "container_changed", "readback_truncated", "result_unknown_unresolved", "reset_not_completed"]);

export function FlagStateBadge({ state }: { state: FlagState }) {
  const t = useT();
  const cls = { planted: "approved", failed: "insufficient", unknown: "pending", unsupported: "absent", planned: "", planting: "" }[state];
  return <span className={`badge ${cls}`} data-flag-state={state}>{t(`fp.state.${state}` as MsgKey)}</span>;
}

/** Why a flag is not planted, in plain words. Unknown codes fall back to a general line. */
export function flagReason(t: ReturnType<typeof useT>, code?: string | null): string {
  return code ? t((REASONS.has(code) ? `fp.reason.${code}` : "fp.reason.other") as MsgKey) : "";
}

/** One line that says where the flag goes. Instructor pages only. */
export function PlanFlagText({ flag }: { flag: PlanFlag | null | undefined }) {
  const t = useT();
  if (!flag) return <span className="muted">{t("fp.place.noPlan")}</span>;
  const p = flag.flag_placement;
  if (!p) return <span className="muted">{flag.flag_placement_note || t("fp.place.none")}</span>;
  return (
    <span style={{ overflowWrap: "anywhere" }}>
      {p.kind === "file" ? t("fp.place.file", { path: p.path, host: p.host }) : t("fp.place.dbRow", { table: p.table, host: p.host })}
      {!flag.approved && <> · <span className="muted">{t("fp.place.notApproved")}</span></>}
    </span>
  );
}

function owner(t: ReturnType<typeof useT>, r: FlagRound): string {
  return r.owner_kind === "instructor" ? t("fp.rounds.instructor") : r.username || `#${r.owner_id}`;
}

/** Deploy page card: placement and the flag state of every lab of this scenario. Hidden when the scenario is not an exercise. */
export function FlagRoundsCard({ scenarioId, refreshKey }: { scenarioId: string; refreshKey?: unknown }) {
  const t = useT();
  const state = useLoad(() => api.exercises.flagState(scenarioId), [scenarioId, refreshKey]);
  if (state.error) return state.error.status === 404 ? null : <ApiNotice error={state.error} what={t("fp.title")} onRetry={() => void state.reload()} />;
  const data = state.data;
  if (!data || data.flag_source !== "planted") return null;
  const basis = data.plan_flag?.flag_placement?.basis;
  return (
    <div className="card" data-testid="flag-rounds">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2>{t("fp.title")}</h2>
        <button className="small" onClick={() => void state.reload()} disabled={state.loading}>{t("fp.refresh")}</button>
      </div>
      <p className="muted">{t("fp.desc")}</p>
      <p><strong>{t("fp.place.label")}</strong> <PlanFlagText flag={data.plan_flag} /></p>
      {basis && <p className="muted">{t(`fp.basis.${basis}` as MsgKey)}</p>}
      {data.rounds.length === 0 ? <Empty>{t("fp.rounds.empty")}</Empty> : (
        <table className="tbl ex-table">
          <thead><tr><th>{t("fp.rounds.owner")}</th><th>{t("fp.rounds.state")}</th><th>{t("fp.rounds.note")}</th></tr></thead>
          <tbody>
            {data.rounds.map((r) => (
              <tr key={r.round_id}>
                <td data-label={t("fp.rounds.owner")}>{owner(t, r)}</td>
                <td data-label={t("fp.rounds.state")}><FlagStateBadge state={r.state} /></td>
                <td data-label={t("fp.rounds.note")} className="muted">
                  {r.state === "planted" ? t("fp.acquisition.notRun") : flagReason(t, r.error_code)}
                  {r.placement_current === false && <> {t("fp.rounds.olderPlacement")}</>}
                  {!r.reset_supported && r.owner_kind === "student" && <> {t("fp.reset.unsupported")}</>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data.rounds.some((r) => r.state === "unknown") && <Notice kind="warn">{t("fp.unknownHelp")}</Notice>}
    </div>
  );
}
