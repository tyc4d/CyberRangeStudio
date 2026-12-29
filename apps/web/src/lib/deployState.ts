// The deployment state of one plan host, as the runtime reported it. Used by every scenario graph that shows it.
import { t, type MsgKey } from "../i18n";
import type { Overlay, Tone } from "../components/ScenarioGraph";

export interface ContainerState { service?: string; name?: string; state?: string; status?: string; health?: string }

export function stateTone(state?: string): Tone {
  const value = (state ?? "").toLowerCase();
  if (/(fail|error|unhealthy|dead)/.test(value)) return "err";
  if (/(running|healthy|ready)/.test(value)) return "ok";
  if (/(partial|degraded|starting)/.test(value)) return "warn";
  return "muted";
}
const STATE_KEYS = ["running", "healthy", "partial", "stopped", "error", "starting", "not_created"];
export const stateLabel = (value: string): string => (STATE_KEYS.includes(value) ? t(`pl.st.${value}` as MsgKey) : value);

/** A host's own container state when the runtime lists one; "not deployed" when nothing of the plan exists; else
 *  "no data" (the runtime answered, but said nothing about this host). Never a guess from the overall state. */
export function hostDeployState(hostId: string, containers: ContainerState[], overall?: string): Overlay {
  const own = containers.find((c) => c.service === hostId)?.state;
  if (own) return { tone: stateTone(own), label: stateLabel(own) };
  if (overall === "not_created") return { tone: "muted", label: t("pl.st.not_created") };
  return { tone: "muted", label: t("pl.st.noData") };
}
