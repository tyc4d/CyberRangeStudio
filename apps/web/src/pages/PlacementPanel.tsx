import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { EnvConnection, EnvHost, EnvNetwork } from "@contracts";
import { joinList, t } from "../i18n";
import "./PlacementPanel.css";

type ContainerState = {
  service?: string;
  name?: string;
  state?: string;
  status?: string;
  health?: string;
};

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

function stateClass(state?: string): string {
  if (!state) return "status-NOT_TESTED";
  const value = (state ?? "").toLowerCase();
  if (/(fail|error|unhealthy|dead)/.test(value)) return "status-FAIL";
  if (/(running|healthy|ready)/.test(value)) return "status-PASS";
  if (/(partial|degraded)/.test(value)) return "status-PARTIAL";
  return "status-NOT_TESTED";
}

const STATE_KEYS = ["running", "healthy", "partial", "stopped", "error", "starting", "not_created"] as const;
function displayState(value?: string, loading = false, failed = false): string {
  if (!value) return loading ? t("pl.st.loading") : failed ? t("pl.st.failed") : t("pl.st.unknown");
  return (STATE_KEYS as readonly string[]).includes(value) ? t(`pl.st.${value as (typeof STATE_KEYS)[number]}`) : value;
}

function hostStateLabel(containerState: string | undefined, deploymentState: string | undefined,
                        loading: boolean, failed: boolean): string {
  if (containerState) return displayState(containerState);
  if (deploymentState === "not_created") return t("pl.st.not_created");
  if (loading) return t("pl.st.loading");
  if (failed || deploymentState === "error") return t("pl.st.failed");
  return t("pl.st.noData");
}

function SegmentLabel({ network }: { network: EnvNetwork }) {
  const category = network.internal === true ? "internal" : network.internal === false ? "external" : "unknown";
  return <span className={`placement-segment is-${category}`}>{t(`pl.seg.${category}`)}</span>;
}

/** Isolation as a short safety state. Shown only when the runtime reports it; never inferred. */
function IsolationChip({ known, nicCount }: { known: boolean; nicCount?: number }) {
  if (!known) return null;
  const s = nicCount === 0 ? "ok" : nicCount === undefined ? "pending" : "bad";
  const cls = s === "ok" ? "status-PASS" : s === "bad" ? "status-FAIL" : "status-NOT_TESTED";
  return (
    <span className="placement-live-state" title={t(`pl.iso.${s}.hint`)} data-testid="isolation-state">
      <span className={`placement-dot ${cls}`} />{t(`pl.iso.${s}`)}
    </span>
  );
}

export function PlacementPanel({
  hosts,
  networks,
  containers,
  connections = [],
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
  target?: PlacementTarget;
  actual?: ActualPlacement;
  backend?: string;
  state?: string;
  statusLoading: boolean;
  statusError: boolean;
}) {
  const [selectedHostId, setSelectedHostId] = useState(hosts[0]?.id ?? "");
  // Draw the planned host-to-host connections as topology-style edges over the map, measured from the
  // real card positions so they track any layout. Endpoints hop to the card border nearest the peer.
  const mapRef = useRef<HTMLDivElement | null>(null);
  const cardRefs = useRef<Map<string, HTMLElement>>(new Map());
  const [edges, setEdges] = useState<{ id: string; d: string; mx: number; my: number; label: string; cls: string }[]>([]);
  useLayoutEffect(() => {
    const compute = () => {
      const map = mapRef.current;
      if (!map) { setEdges([]); return; }
      const base = map.getBoundingClientRect();
      const out: { id: string; d: string; mx: number; my: number; label: string; cls: string }[] = [];
      connections.forEach((c, i) => {
        const a = cardRefs.current.get(c.from_host);
        const b = cardRefs.current.get(c.to_host);
        if (!a || !b) return;
        const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
        const aCy = ar.top + ar.height / 2 - base.top, bCy = br.top + br.height / 2 - base.top;
        const leftToRight = ar.left + ar.width / 2 <= br.left + br.width / 2;
        const x1 = (leftToRight ? ar.right : ar.left) - base.left;
        const x2 = (leftToRight ? br.left : br.right) - base.left;
        const mx = (x1 + x2) / 2;
        const d = `M ${x1} ${aCy} C ${mx} ${aCy}, ${mx} ${bCy}, ${x2} ${bCy}`;
        const toState = containers.find((ct) => ct.service === c.to_host)?.state;
        out.push({ id: `${c.from_host}-${c.to_host}-${i}`, d, mx, my: (aCy + bCy) / 2,
          label: c.port ? `${c.port}/${c.protocol ?? "tcp"}` : "", cls: stateClass(toState) });
      });
      setEdges(out);
    };
    compute();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(compute) : null;
    if (ro && mapRef.current) ro.observe(mapRef.current);
    window.addEventListener("resize", compute);
    const settle = window.setTimeout(compute, 80);
    return () => { ro?.disconnect(); window.removeEventListener("resize", compute); clearTimeout(settle); };
  }, [connections, hosts, containers, selectedHostId]);
  useEffect(() => {
    if (!hosts.some((host) => host.id === selectedHostId)) setSelectedHostId(hosts[0]?.id ?? "");
  }, [hosts, selectedHostId]);

  const networksById = useMemo(() => new Map(networks.map((network) => [network.id, network])), [networks]);
  const servicesByHost = useMemo(() => new Map(containers.filter((container) => container.service)
    .map((container) => [container.service!, container])), [containers]);
  const selectedHost = hosts.find((host) => host.id === selectedHostId);
  const selectedContainer = selectedHost ? servicesByHost.get(selectedHost.id) : undefined;
  const selectedHostState = selectedContainer?.state ?? (state === "not_created" ? "not_created" : undefined);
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

  const grouped = networks.map((network) => ({
    network,
    hosts: hosts.filter((host) => host.networks?.includes(network.id)),
  }));
  const knownNetworkIds = new Set(networks.map((network) => network.id));
  const unresolvedNetworkIds = [...new Set(hosts.flatMap((host) => host.networks ?? []).filter((id) => !knownNetworkIds.has(id)))];
  unresolvedNetworkIds.forEach((id) => grouped.push({
    network: { id, segment: t("pl.seg.unresolved") },
    hosts: hosts.filter((host) => host.networks?.includes(id)),
  }));
  const withoutSegment = hosts.filter((host) => !host.networks?.length);
  if (withoutSegment.length) grouped.push({ network: { id: "__unspecified__", segment: t("pl.seg.none"), internal: false }, hosts: withoutSegment });

  return (
    <section className="placement-panel card flush" aria-label={t("pl.aria")}>
      <header className="placement-panel__header">
        <div>
          <h2>{t("pl.title")}</h2>
          <p>{t("pl.desc")}</p>
        </div>
        <div className="placement-chips">
          <span className="placement-live-state">
            <span className={`placement-dot ${stateClass(state)}`} />
            <span>{displayState(state, statusLoading, statusError)}</span>
          </span>
          <IsolationChip known={isProxmox} nicCount={worker?.nic_count} />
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

      <div className="placement-workspace">
        <main className="placement-map" ref={mapRef}>
          {edges.length > 0 && (
            <svg className="placement-edges" aria-hidden="true">
              <defs>
                <marker id="pm-arrow" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" orient="auto">
                  <path d="M0,0 L10,5 L0,10 z" fill="#8f8cff" />
                </marker>
              </defs>
              {edges.map((e) => (
                <g key={e.id}>
                  <path d={e.d} className={`placement-edge ${e.cls}`} markerEnd="url(#pm-arrow)" />
                  {e.label && (
                    <g transform={`translate(${e.mx},${e.my})`}>
                      <rect x={-24} y={-9} width={48} height={18} rx={9} className="placement-edge-chipbg" />
                      <text className="placement-edge-chip" textAnchor="middle" dominantBaseline="central">{e.label}</text>
                    </g>
                  )}
                </g>
              ))}
            </svg>
          )}
          {hosts.length === 0 ? <div className="placement-empty">{t("pl.noHosts")}</div> : (
            <div className="placement-zones">
              {grouped.map(({ network, hosts: zoneHosts }) => (
                <section key={network.id} className="placement-zone">
                  <header className="placement-zone__header">
                    <div>
                      <span className="placement-zone__kicker">{t("pl.zone")}</span>
                      <h4>{network.segment || network.id}</h4>
                    </div>
                    {network.id !== "__unspecified__" && <SegmentLabel network={network} />}
                  </header>
                  <div className="placement-zone__hosts">
                    {zoneHosts.length === 0 ? <div className="placement-zone__empty">{t("pl.zoneEmpty")}</div> : zoneHosts.map((host) => {
                      const container = servicesByHost.get(host.id);
                      const hostState = container?.state ?? (state === "not_created" ? "not_created" : undefined);
                      const hostLabel = hostStateLabel(container?.state, state, statusLoading, statusError);
                      return (
                        <button key={host.id} type="button"
                          ref={(el) => { if (el) cardRefs.current.set(host.id, el); else cardRefs.current.delete(host.id); }}
                          className={`placement-host ${selectedHostId === host.id ? "is-selected" : ""}`}
                          onClick={() => setSelectedHostId(host.id)} aria-pressed={selectedHostId === host.id}>
                          <span className={`placement-host__status ${stateClass(hostState)}`} />
                          <span className="placement-host__body">
                            <strong>{host.role || host.id}</strong>
                            <span className="placement-host__service">{host.services?.map((service) => service.name).join(" · ") || host.image_hint || t("pl.noService")}</span>
                          </span>
                          <span className={`placement-host__state ${stateClass(hostState)}`}>{hostLabel}</span>
                        </button>
                      );
                    })}
                  </div>
                </section>
              ))}
            </div>
          )}
        </main>

        <aside className="placement-inspector" aria-live="polite">
          <h3 className="placement-inspector__title">{t("pl.details")}</h3>
          {!selectedHost ? <div className="placement-empty">{t("pl.pick")}</div> : (
            <>
              <div className="placement-inspector__identity">
                <span className={`placement-host__status ${stateClass(selectedHostState)}`} />
                <div><h4>{selectedHost.role || selectedHost.id}</h4><code>{selectedHost.id}</code></div>
              </div>
              <dl className="placement-details">
                <dt>{t("pl.d.state")}</dt><dd className={stateClass(selectedHostState)}>{hostStateLabel(selectedContainer?.state, state, statusLoading, statusError)}</dd>
                <dt>{t("pl.d.runtime")}</dt><dd>{selectedHost.runtime === "vm" ? t("pl.d.vm") : selectedHost.runtime === "container" ? t("pl.d.container") : t("pl.d.unset")}</dd>
                <dt>{t("pl.d.image")}</dt><dd>{selectedHost.image_hint ?? selectedHost.guest?.image_ref ?? t("pl.d.unset")}</dd>
                <dt>{t("pl.d.zone")}</dt><dd>{selectedHost.networks?.length
                  ? joinList(selectedHost.networks.map((id) => networksById.get(id)?.segment || id))
                  : t("pl.d.unset")}</dd>
                {selectedContainer?.health && <><dt>{t("pl.d.health")}</dt><dd>{selectedContainer.health}</dd></>}
                {selectedHost.guest?.os_family && <><dt>{t("pl.d.os")}</dt><dd>{[selectedHost.guest.os_family, selectedHost.guest.os_release].filter(Boolean).join(" ")}</dd></>}
              </dl>
              <div className="placement-services">
                <h5>{t("pl.d.services")}</h5>
                {selectedHost.services?.length
                  ? selectedHost.services.map((service, index) => <div key={`${service.name}-${index}`} className="placement-service-row">
                    <span>{service.name}</span><code>{service.protocol ?? "tcp"}/{service.port}</code>
                  </div>)
                  : <span className="muted">{t("pl.d.noServices")}</span>}
              </div>
            </>
          )}
        </aside>
      </div>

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
