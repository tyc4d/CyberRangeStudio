import { useMemo } from "react";
import { Link } from "react-router-dom";
import type { EnvConnection, EnvHost, EnvNetwork } from "@contracts";
import { t } from "../i18n";
import { ScenarioGraph, type HostX, type Overlay } from "../components/ScenarioGraph";
import { hostDeployState, stateLabel, stateTone, type ContainerState } from "../lib/deployState";
import type { BlockedPath, PlanX } from "../lib/plan";
import "./PlacementPanel.css";

type PlacementTarget = {
  provider?: string;
  node?: string;
  pool?: string;
  template_vmid?: number;
  worker_vmid_range?: string;
  worker_vcpus?: number;
  worker_memory_mib?: number;
  worker_disk_gib?: number;
};

type WorkerPlacement = {
  vmid?: number;
  name?: string;
  state?: string;
  vcpus?: number;
  memory_mib?: number;
  disk_gib?: number | null;
  nic_count?: number;
};

type ActualPlacement = PlacementTarget & { worker_vm?: WorkerPlacement };

const TONE_CLASS = { ok: "status-PASS", warn: "status-PARTIAL", err: "status-FAIL", muted: "status-NOT_TESTED" } as const;
const stateClass = (state?: string) => TONE_CLASS[stateTone(state)];

function displayState(value?: string, loading = false, failed = false): string {
  if (!value) return loading ? t("pl.st.loading") : failed ? t("pl.st.failed") : t("pl.st.unknown");
  return stateLabel(value);
}

const NO_CONNECTIONS: EnvConnection[] = [];
const NO_BLOCKED: BlockedPath[] = [];

export function PlacementPanel({
  hosts,
  networks,
  containers,
  connections = NO_CONNECTIONS,
  blocked = NO_BLOCKED,
  allowRules,
  target,
  actual,
  backend,
  state,
  statusLoading,
  statusError,
}: {
  hosts: EnvHost[];
  networks: EnvNetwork[];
  containers: ContainerState[];
  connections?: EnvConnection[];
  /** Paths the plan requires blocked, drawn like on the Topology page. */
  blocked?: BlockedPath[];
  /** How many allow rules the plan has (the access boundary on the graph shows this number). */
  allowRules?: number;
  target?: PlacementTarget;
  actual?: ActualPlacement;
  backend?: string;
  state?: string;
  statusLoading: boolean;
  statusError: boolean;
}) {
  const servicesByHost = useMemo(() => new Map(containers.filter((container) => container.service)
    .map((container) => [container.service!, container])), [containers]);
  // The same scenario graph as the Topology page, with what the runtime reports for each host on top of it.
  const plan = useMemo<PlanX>(() => ({ hosts, networks, connections, verify_blocked: blocked }), [hosts, networks, connections, blocked]);
  // The graph is rebuilt when the CONTENT of the plan changes (a renamed host, a moved service), not only its size.
  const planKey = useMemo(() => JSON.stringify([hosts, networks, connections, blocked]), [hosts, networks, connections, blocked]);
  const hostState = useMemo(() => (h: HostX): Overlay => {
    if (statusLoading && !containers.length && !state) return { tone: "muted", label: t("pl.st.loading") };
    if (statusError && !containers.length) return { tone: "muted", label: t("pl.st.failed") };
    return hostDeployState(h.id, containers, state);
  }, [containers, state, statusLoading, statusError]);
  const isProxmox = backend === "proxmox" || target?.provider === "Proxmox VE" || actual?.provider === "Proxmox VE";
  const isLocal = backend === "local-docker";
  const worker = actual?.worker_vm;
  const workerExists = worker?.vmid !== undefined;
  const info = workerExists ? actual : target;
  const nr = t("pl.tech.notReported");

  // Operator facts. Kept out of the main view: a user does not need them to read the range.
  const tech: [string, string][] = isProxmox ? [
    [t("pl.tech.platform"), info?.provider ?? "Proxmox VE"],
    [t("pl.tech.node"), info?.node ?? nr],
    [t("pl.tech.pool"), info?.pool ?? nr],
    [t("pl.tech.worker"), workerExists ? `${worker!.name ?? ""} · VMID ${worker!.vmid}` : `${t("pl.tech.notCreated")} · ${info?.worker_vmid_range ?? nr}`],
    [t("pl.tech.spec"), `${worker?.vcpus ?? info?.worker_vcpus ?? "—"} vCPU · ${worker?.memory_mib ?? info?.worker_memory_mib ?? "—"} MiB · ${worker?.disk_gib ?? info?.worker_disk_gib ?? "—"} GiB`],
    [t("pl.tech.nics"), worker?.nic_count !== undefined ? String(worker.nic_count) : nr],
  ] : isLocal ? [[t("pl.tech.platform"), t("pl.tech.local")]] : [];

  // Main-view location path. Without a worker, the last level says so plainly instead of showing a VMID range.
  const workerStep = workerExists
    ? { text: `${worker!.name || t("pl.tech.worker")} · VMID ${worker!.vmid}` }
    : { text: statusLoading ? t("pl.whereLoading") : state === "running" ? t("pl.whereUnknown") : t("pl.whereNotDeployed"), muted: true };
  const path: { text: string; muted?: boolean }[] = isProxmox ? [
    { text: info?.provider ?? "Proxmox VE" },
    { text: info?.node ?? t("pl.whereUnknown"), muted: !info?.node },
    { text: info?.pool ?? t("pl.whereUnknown"), muted: !info?.pool },
    workerStep,
  ] : isLocal ? [{ text: t("pl.whereLocal") }] : [];

  return (
    <section className="placement-panel card flush" aria-label={t("pl.aria")}>
      <header className="placement-panel__header">
        <div>
          <h2>{t("pl.title")}</h2>
        </div>
        <div className="placement-chips">
          <span className="placement-live-state">
            <span className={`placement-dot ${stateClass(state)}`} />
            <span>{displayState(state, statusLoading, statusError)}</span>
          </span>
        </div>
        <Link className="placement-edit-link" to="/topology">{t("pl.editTopology")}</Link>
      </header>

      {/* Where the range runs, as reported by the runtime: platform › node › pool › worker. Nothing is guessed. */}
      {(isProxmox || isLocal) && (
        <div className="placement-path" data-testid="placement-path" title={t("pl.where.hint")}>
          <span className="placement-path__label">{workerExists || isLocal ? t("pl.where") : t("pl.wherePlanned")}</span>
          <ol>
            {path.map((step, i) => <li key={i} className={step.muted ? "is-muted" : undefined}>{step.text}</li>)}
          </ol>
        </div>
      )}

      {hosts.length === 0 ? <div className="placement-empty">{t("pl.noHosts")}</div> : (
        <div style={{ padding: "0 16px 16px" }}>
          <ScenarioGraph plan={plan} planKey={planKey} allowRules={allowRules}
            hostState={hostState} stateLegend={t("sg.lg.deploy")}
            detail={(host) => {
              const container = servicesByHost.get(host.id);
              return (container?.health || host.guest?.os_family) ? (
                <dl className="kv">
                  {container?.health && <><dt>{t("pl.d.health")}</dt><dd>{container.health}</dd></>}
                  {host.guest?.os_family && <><dt>{t("pl.d.os")}</dt><dd>{[host.guest.os_family, host.guest.os_release].filter(Boolean).join(" ")}</dd></>}
                </dl>
              ) : null;
            }} />
        </div>
      )}

      {tech.length > 0 && (
        <details className="placement-tech" data-testid="placement-tech">
          <summary>{t("pl.tech")}</summary>
          <dl className="placement-details">
            {tech.map(([k, v]) => <div key={k} style={{ display: "contents" }}><dt>{k}</dt><dd className="mono">{v}</dd></div>)}
          </dl>
          {!workerExists && isProxmox && <p className="muted">{t("pl.tech.planned")}</p>}
        </details>
      )}
    </section>
  );
}
