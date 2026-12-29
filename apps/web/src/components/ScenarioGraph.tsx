// One scenario graph for the three places that draw the planned range: Topology (the plan), Deploy (what is
// running) and Report (what a validation run found). It always shows the same things from the plan: network
// segments, hosts, VM or container, the connections the plan allows and the paths it requires blocked. A page adds
// its own state on top (deployment state, check results) as a second, labelled status.
//
// What a line means never changes: a solid line is a connection the plan ALLOWS, a dashed red line is a path the
// plan requires BLOCKED. A coloured line carries the result of that one connection or segmentation check, and the
// legend says so. No line means an attack step, a dependency or a chain result; those are on the Flow and PoC pages.
//
// Layout is automatic (segments stacked, hosts layered left to right along their paths). A segment can be
// collapsed to one box; its lines then end at the box. Nothing here animates except the one-time line draw the
// Topology page asks for right after planning, and nothing loops.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import ReactFlow, { Background, BackgroundVariant, Controls, EdgeLabelRenderer, getBezierPath, Handle, MarkerType, Position, type Edge, type EdgeProps, type Node, type NodeProps, type ReactFlowInstance } from "reactflow";
import "reactflow/dist/style.css";
import { ChevronDown, ChevronRight, Crosshair, Database, Globe, Lock, Monitor, Server, Shield, X } from "lucide-react";
import type { EnvHost, EnvNetwork } from "@contracts";
import { joinList, t, useI18n, type MsgKey } from "../i18n";
import { BARRIER, EDGE, GRID, ROUTE, TONE_COLOR, type Tone } from "../lib/palette";
import type { BlockedPath, PlanX } from "../lib/plan";
import { layeredLayout } from "../lib/layout";
import { BasisTag, SUBSTITUTE_BASIS, substituteBasis, type Versioned } from "./VersionBasis";
import { AutoTag, Empty } from "./ui";

/** Plan-host fields the backend writes that the shared TS type may not list yet. `ip` is shown only when the plan really carries one. */
export type HostX = EnvHost & { exposure_basis?: string; deployable?: boolean; substitute_for?: string; substitute_basis?: string; substitute_origin?: string; ip?: string };

export type { Tone };
/** A page's own state for a host or a line: a colour and the words for it. Never shown without the words. */
export interface Overlay { tone: Tone; label: string }
type Conn = { from_host: string; to_host: string; port?: number; protocol?: string; reason?: string };

const ROLE_ICONS: [RegExp, typeof Server][] = [
  [/\b(attack(er)?|kali|red[- ]?team)\b/i, Crosshair],
  [/\b(db|database)\b|sql|mongo|redis|postgres|maria|oracle/i, Database],
];
const hostIcon = (h: EnvHost) => (ROLE_ICONS.find(([re]) => re.test(`${h.role} ${h.image_hint ?? ""}`))?.[1]) ?? (h.runtime === "vm" ? Monitor : Server);
const runtimeKey = (h: EnvHost): MsgKey => (h.runtime === "vm" || h.component_mode === "vm" ? "sg.vm" : "sg.container");

/** What the PLAN says about a host: can it be deployed, and as what. Never whether anything is running. */
export function planStatus(h: HostX): { cls: "ok" | "sub" | "no" | "unknown"; title: string } {
  if (h.deployable === false || h.component_mode === "unsupported") return { cls: "no", title: t("tp.st.no") };
  if (h.substitute_for || h.component_mode === "substitute") return { cls: "sub", title: t("tp.st.sub") };
  if (h.component_mode === "real" || h.component_mode === "vm" || h.deployable === true) return { cls: "ok", title: t("tp.st.ok") };
  return { cls: "unknown", title: t("tp.st.unknown") };
}

interface ZoneData { net?: EnvNetwork; w: number; h: number; zoneKey: string; collapsed: boolean; count: number; tones: Tone[]; onToggle: (key: string) => void }
function ZoneNode({ data }: NodeProps<ZoneData>) {
  const n = data.net;
  const Chevron = data.collapsed ? ChevronRight : ChevronDown;
  return (
    <div className={`tzone ${n && !n.internal ? "external" : ""} ${data.collapsed ? "collapsed" : ""}`} style={{ width: data.w, height: data.h }} data-testid="sg-zone">
      <Handle type="target" position={Position.Left} id="l" className="thandle" isConnectable={false} />
      <Handle type="source" position={Position.Right} id="r" className="thandle" isConnectable={false} />
      <div className="tzone-chip">
        <button className="tzone-toggle nodrag nopan" aria-expanded={!data.collapsed} data-testid="sg-zone-toggle"
          aria-label={t(data.collapsed ? "sg.expand" : "sg.collapse", { name: n ? n.segment ?? n.id : t("tp.noSeg") })}
          onClick={(e) => { e.stopPropagation(); data.onToggle(data.zoneKey); }}><Chevron size={15} /></button>
        <strong>{n ? n.id : t("tp.noSeg")}</strong>
        {n && <span>{n.internal ? t("tp.isolated") : t("tp.external")}</span>}
        {data.collapsed && <span data-testid="sg-zone-count">{t("sg.hosts", { n: data.count })}</span>}
        {data.collapsed && data.tones.map((tone, i) => <i key={i} className="sg-dot" style={{ background: TONE_COLOR[tone] }} aria-hidden />)}
      </div>
    </div>
  );
}

/** The planned access boundary: every zone hangs off it, because the plan's access rules decide what crosses between them. */
function GatewayNode({ data }: NodeProps<{ allow: number }>) {
  return (
    <div className="tcore gw">
      <Handle type="target" position={Position.Left} id="l" className="thandle" isConnectable={false} />
      <div className="tcore-disc"><Shield size={26} strokeWidth={2.2} /></div>
      <div className="tcore-label">{t("tp.gw")}</div>
      <div className="tcore-sub">{t("tp.gw.sub", { n: data.allow })}</div>
      <Handle type="source" position={Position.Right} id="r" className="thandle" isConnectable={false} />
    </div>
  );
}
/** Shown only when the plan has a network that is not isolated. */
function OutsideNode() {
  return (
    <div className="tcore outside">
      <div className="tcore-disc"><Globe size={26} strokeWidth={1.8} /></div>
      <div className="tcore-label">{t("tp.outside")}</div>
      <Handle type="source" position={Position.Right} id="r" className="thandle" isConnectable={false} />
    </div>
  );
}

function HostNode({ data, selected }: NodeProps<{ host: EnvHost; state?: Overlay; hostClass?: string }>) {
  const h = data.host as HostX;
  const Icon = hostIcon(h);
  const st = planStatus(h);
  return (
    <div className="thost-wrap">
      <Handle type="target" position={Position.Left} id="l" className="thandle" isConnectable={false} />
      <article className={`thost ${data.hostClass ?? ""} ${selected ? "is-selected" : ""}`} data-testid="sg-host" style={data.state ? { borderLeft: `4px solid ${TONE_COLOR[data.state.tone]}` } : undefined}>
        <div className="thost-icon"><Icon size={20} strokeWidth={2} /><span className={`tdot ${st.cls}`} title={st.title} aria-label={st.title} role="img" /></div>
        <div className="thost-body">
          <div className="thost-name">{h.role}<span className="thost-id">({h.id})</span></div>
          {/* A page's own state for this host, in words and in its colour. */}
          {data.state && <div className="sg-state" data-testid="sg-host-state" style={{ color: TONE_COLOR[data.state.tone] }}><i className="sg-dot" style={{ background: TONE_COLOR[data.state.tone] }} aria-hidden />{data.state.label}</div>}
          {h.ip && <span className="tip"><Lock size={11} strokeWidth={2.4} />{h.ip}</span>}
          {h.image_hint && <div className="mono thost-img">{h.image_hint}</div>}
          <div className="meta">
            <span className="tag" data-testid="sg-runtime">{t(runtimeKey(h))}</span>
            {h.services?.map((s, i) => {
              const sx = s as { stated_port?: number; port_basis?: string };
              const moved = sx.port_basis === "substitute_default" && typeof sx.stated_port === "number";
              return <span key={i} className={`tag ${moved ? "sub" : ""}`} title={moved ? t("tp.portMoved", { stated: sx.stated_port, port: s.port }) : s.protocol ?? "tcp"}>{s.name}:{s.port}{moved && t("tp.portWas", { stated: sx.stated_port })}</span>;
            })}
            {h.substitute_for && (
              <span className="tag sub" data-testid="host-substitute" title={t("tp.subTitle", { explain: SUBSTITUTE_BASIS[substituteBasis(h)]?.explain ?? "", orig: h.substitute_for })}>
                {t("tp.sub", { orig: h.substitute_for })}
              </span>
            )}
            {h.substitute_origin === "machine" && <AutoTag />}
            {(h as Versioned).version_basis && <><BasisTag of={h as Versioned} />{(h as Versioned).deployed_version && <span className="mono muted" style={{ fontSize: 11 }}>{(h as Versioned).deployed_version}</span>}</>}
            {h.exposure_basis === "inferred_entry_point" && <span className="tag sub" title={t("tp.entry.hint")}>{t("tp.entry")}</span>}
            {h.deployable === false && <span className="tag" style={{ color: "var(--err-ink)" }} title={t("tp.notDeployable.hint")}>{t("tp.notDeployable")}</span>}
          </div>
        </div>
      </article>
      <Handle type="source" position={Position.Right} id="r" className="thandle" isConnectable={false} />
    </div>
  );
}
const nodeTypes = { zone: ZoneNode, gateway: GatewayNode, outside: OutsideNode, host: HostNode };

function PlannedEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, style, markerEnd, label, data }: EdgeProps<{ draw?: boolean; tone?: string; color?: string }>) {
  const [d, lx, ly] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition });
  return (
    <>
      <path id={id} d={d} fill="none" className="react-flow__edge-path" style={style} markerEnd={markerEnd} pathLength={data?.draw ? 1 : undefined} />
      {label && (
        <EdgeLabelRenderer>
          <div className={`edge-label topo ${data?.tone ?? ""}`} style={{ transform: `translate(-50%, -50%) translate(${lx}px, ${ly}px)`, color: data?.color }}>{label}</div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}
const edgeTypes = { planned: PlannedEdge };

const CARD_W = 270, COL_W = 380, CARD_GAP = 22, ZONE_PAD = 24, ZONE_HEAD = 46, ZONE_GAP = 60, ZONE_X = 560, COLLAPSED_W = 300;
/** Rough rendered height of a host card, so stacked cards never overlap. Over-estimating only adds space. */
function cardHeight(h: EnvHost, withState: boolean): number {
  const hx = h as HostX;
  const lines = (text: string, perLine: number) => Math.max(1, Math.ceil([...text].reduce((n, ch) => n + (ch.charCodeAt(0) > 0x2e80 ? 2 : 1), 0) / perLine));
  const tags = ["xxxxxx", ...(h.services ?? []).map((s) => `${s.name}:${s.port}`), hx.substitute_for ? `xxxxxxxxxx ${hx.substitute_for}` : "", hx.substitute_origin ? "xxxxxxxxxx" : "", hx.exposure_basis ? "xxxxxxxxxx" : "", hx.deployable === false ? "xxxxxx" : "", (h as Versioned).version_basis ? "xxxxxxxxxxxx" : ""].filter(Boolean);
  return 24 + lines(`${h.role}(${h.id})`, 24) * 19 + (withState ? 22 : 0) + (hx.ip ? 26 : 0) + (h.image_hint ? lines(h.image_hint, 32) * 17 + 3 : 0) + lines(tags.join("  "), 30) * 26 + 8;
}

interface Build {
  plan: PlanX; drawOnce: boolean; collapsed: Set<string>; onToggle: (key: string) => void; hostClass?: string;
  hostState?: (h: HostX) => Overlay | undefined;
  edgeState?: (kind: "allowed" | "blocked", index: number) => Overlay | undefined;
}
function buildGraph({ plan, drawOnce, collapsed, onToggle, hostClass, hostState, edgeState }: Build): { nodes: Node[]; edges: Edge[] } {
  const nets = plan.networks ?? [];
  const hosts = plan.hosts ?? [];
  const netIds = new Set(nets.map((n) => n.id));
  const paths = [...(plan.connections ?? []), ...(plan.verify_blocked ?? [])].map((c) => ({ from: c.from_host, to: c.to_host }));
  // Each host sits in the zone of its first known network; any further networks are drawn as thin links to those zones.
  const home = (h: EnvHost) => h.networks?.find((n) => netIds.has(n)) ?? "";
  const zones: { key: string; net?: EnvNetwork; hosts: EnvHost[] }[] = [...nets]
    .sort((a, b) => Number(a.internal !== false) - Number(b.internal !== false)) // the exposed side first, nearest the outside
    .map((n) => ({ key: n.id, net: n, hosts: hosts.filter((h) => home(h) === n.id) }));
  const loose = hosts.filter((h) => home(h) === "");
  if (loose.length) zones.push({ key: "", hosts: loose });
  const zoneOf = new Map(hosts.map((h) => [h.id, home(h)]));
  // Where a line to or from a host ends: the host, or its zone box when the zone is collapsed.
  const end = (hostId: string) => (collapsed.has(zoneOf.get(hostId) ?? "") ? `zone:${zoneOf.get(hostId) ?? ""}` : `host:${hostId}`);

  const nodes: Node[] = [];
  const children: Node[] = [];
  let y = 0;
  zones.forEach((z) => {
    const zid = `zone:${z.key}`;
    const shut = collapsed.has(z.key);
    const tones = [...new Set(z.hosts.map((h) => hostState?.(h as HostX)?.tone).filter((x): x is Tone => !!x))];
    const common = { net: z.net, zoneKey: z.key, collapsed: shut, count: z.hosts.length, tones, onToggle };
    if (shut) {
      const hgt = ZONE_HEAD + 8;
      nodes.push({ id: zid, type: "zone", data: { ...common, w: COLLAPSED_W, h: hgt }, position: { x: ZONE_X, y }, style: { width: COLLAPSED_W, height: hgt }, selectable: false, zIndex: -1 });
      y += hgt + ZONE_GAP;
      return;
    }
    // Within a zone, hosts flow left to right along their paths (opened and blocked alike); each column stacks by card height.
    const pos = layeredLayout(z.hosts.map((h) => h.id), paths, COL_W, 1);
    const colY = new Map<number, number>();
    const at: Record<string, { x: number; y: number }> = {};
    z.hosts.forEach((h) => {
      const x = pos[h.id].x, top = colY.get(x) ?? 0;
      at[h.id] = { x, y: top };
      colY.set(x, top + cardHeight(h, !!hostState?.(h as HostX)) + CARD_GAP);
    });
    const w = (z.hosts.length ? Math.max(...z.hosts.map((h) => at[h.id].x)) : 0) + CARD_W + ZONE_PAD * 2;
    const hgt = Math.max(90, (colY.size ? Math.max(...colY.values()) - CARD_GAP : 0) + ZONE_HEAD + ZONE_PAD);
    nodes.push({ id: zid, type: "zone", data: { ...common, w, h: hgt }, position: { x: ZONE_X, y }, style: { width: w, height: hgt }, selectable: false, zIndex: -1 });
    z.hosts.forEach((h) => children.push({
      id: `host:${h.id}`, type: "host", data: { host: h, state: hostState?.(h as HostX), hostClass }, parentNode: zid, extent: "parent",
      position: { x: at[h.id].x + ZONE_PAD, y: at[h.id].y + ZONE_HEAD },
    }));
    y += hgt + ZONE_GAP;
  });
  const midY = Math.max(0, (y - ZONE_GAP) / 2 - 60);
  const allow = (plan.access_rules ?? []).filter((r) => r.action === "allow").length;
  nodes.push({ id: "gw", type: "gateway", data: { allow }, position: { x: 300, y: midY }, selectable: false });
  const hasOutside = nets.some((n) => n.internal === false);
  if (hasOutside) nodes.push({ id: "outside", type: "outside", data: {}, position: { x: 30, y: midY }, selectable: false });
  nodes.push(...children); // parents must precede their children

  const wire = { stroke: EDGE, strokeWidth: 1.4 };
  const edges: Edge[] = [];
  if (hasOutside) edges.push({ id: "o:gw", source: "outside", sourceHandle: "r", target: "gw", targetHandle: "l", type: "planned", style: wire });
  zones.forEach((z) => z.net && edges.push({
    id: `z:${z.key}`, source: "gw", sourceHandle: "r", target: `zone:${z.key}`, targetHandle: "l",
    type: "planned", label: z.net.segment ?? t("tp.noSeg"), data: { tone: "wire" }, style: wire,
  }));
  hosts.forEach((h) => h.networks?.forEach((nid) => {
    if (!netIds.has(nid) || nid === home(h) || collapsed.has(home(h))) return;
    edges.push({
      id: `m:${nid}:${h.id}`, source: `host:${h.id}`, sourceHandle: "r", target: `zone:${nid}`, targetHandle: "l",
      type: "planned", style: { ...wire, strokeWidth: 1, strokeDasharray: "2 4" }, zIndex: 1,
    });
  }));
  const hostIds = new Set(hosts.map((h) => h.id));
  const draw = (kind: "allowed" | "blocked", c: Conn | BlockedPath, i: number) => {
    if (!hostIds.has(c.from_host) || !hostIds.has(c.to_host)) return;
    const source = end(c.from_host), target = end(c.to_host);
    if (source === target) return; // both ends are inside one collapsed zone
    const state = edgeState?.(kind, i);
    const port = c.port ? `${c.protocol ?? "tcp"}/${c.port}` : "";
    const base = kind === "blocked" ? `${t("tp.blocked")}${port ? ` ${port}` : ""}` : port;
    const color = state ? TONE_COLOR[state.tone] : kind === "blocked" ? BARRIER : ROUTE;
    edges.push({
      id: `${kind === "blocked" ? "b" : "c"}:${i}`, source, sourceHandle: "r", target, targetHandle: "l",
      label: [base, state?.label].filter(Boolean).join(" · ") || undefined,
      // An allowed line is drawn once, right after the plan is produced, then static. It shows a planned rule, never traffic.
      type: "planned", data: { draw: kind === "allowed" && drawOnce, tone: kind === "blocked" ? "barrier" : "link", color: state ? color : undefined },
      className: kind === "allowed" && drawOnce ? "fresh" : undefined, zIndex: 1,
      style: kind === "blocked" ? { stroke: color, strokeWidth: 1.5, strokeDasharray: "3 5" } : { stroke: color, strokeWidth: 1.6 },
      markerEnd: kind === "allowed" ? { type: MarkerType.ArrowClosed, color, width: 16, height: 16 } : undefined,
    });
  };
  (plan.connections ?? []).forEach((c, i) => draw("allowed", c, i));
  // Paths that must stay shut are drawn too, so the picture shows what is refused as well as what is opened.
  (plan.verify_blocked ?? []).forEach((b, i) => draw("blocked", b, i));
  return { nodes, edges };
}

/** What the plan says about one host, plus whatever the page adds. Opened by selecting a host. */
function HostDetail({ plan, host, state, extra, onClose }: { plan: PlanX; host: HostX; state?: Overlay; extra?: ReactNode; onClose: () => void }) {
  const segName = new Map((plan.networks ?? []).map((n) => [n.id, n.segment || n.id]));
  const role = new Map((plan.hosts ?? []).map((h) => [h.id, h.role || h.id]));
  const line = (c: Conn | BlockedPath, other: string) => `${role.get(other) ?? other}${c.port ? ` ${c.protocol ?? "tcp"}/${c.port}` : ""}`;
  const inbound = (plan.connections ?? []).filter((c) => c.to_host === host.id), outbound = (plan.connections ?? []).filter((c) => c.from_host === host.id);
  const blocked = (plan.verify_blocked ?? []).filter((b) => b.to_host === host.id || b.from_host === host.id);
  const st = planStatus(host);
  return (
    <aside className="sg-detail" aria-label={t("sg.detail")} data-testid="sg-detail">
      <header>
        <div style={{ flex: 1, minWidth: 0 }}><h3>{host.role || host.id}</h3><code>{host.id}</code></div>
        <button className="quiet icon" aria-label={t("tr.close")} onClick={onClose}><X size={16} /></button>
      </header>
      <dl className="kv">
        {state && <><dt>{t("sg.d.state")}</dt><dd style={{ color: TONE_COLOR[state.tone] }}>{state.label}</dd></>}
        <dt>{t("sg.d.runtime")}</dt><dd data-testid="sg-detail-runtime">{t(runtimeKey(host))}</dd>
        <dt>{t("sg.d.component")}</dt><dd className="mono">{host.image_hint ?? host.guest?.image_ref ?? "—"}</dd>
        <dt>{t("sg.d.plan")}</dt><dd>{st.title}{host.substitute_for ? ` ${t("tp.sub", { orig: host.substitute_for })}` : ""}</dd>
        <dt>{t("sg.d.segments")}</dt><dd>{host.networks?.length ? joinList(host.networks.map((id) => segName.get(id) ?? id)) : "—"}</dd>
        <dt>{t("sg.d.services")}</dt><dd>{host.services?.length ? joinList(host.services.map((s) => `${s.name} ${s.protocol ?? "tcp"}/${s.port}`)) : "—"}</dd>
        <dt>{t("sg.d.in")}</dt><dd>{inbound.length ? joinList(inbound.map((c) => line(c, c.from_host))) : t("sg.d.none")}</dd>
        <dt>{t("sg.d.out")}</dt><dd>{outbound.length ? joinList(outbound.map((c) => line(c, c.to_host))) : t("sg.d.none")}</dd>
        <dt>{t("sg.d.blocked")}</dt><dd>{blocked.length ? joinList(blocked.map((b) => `${role.get(b.from_host) ?? b.from_host} → ${line(b, b.to_host)}`)) : t("sg.d.none")}</dd>
      </dl>
      {extra}
    </aside>
  );
}

export interface ScenarioGraphProps {
  plan: PlanX;
  /** Changes when the plan changes, so the layout is rebuilt. */
  planKey: string;
  /** Draw the allowed lines once (right after planning). */
  drawOnce?: boolean;
  /** The page's own state per host (deployment state, validation result). Absent: only the plan is shown. */
  hostState?: (h: HostX) => Overlay | undefined;
  /** The page's own result for one allowed connection or one blocked path, by its index in the plan. */
  edgeState?: (kind: "allowed" | "blocked", index: number) => Overlay | undefined;
  /** What the status colours mean on this page, in one sentence for the legend. */
  stateLegend?: string;
  /** More about the selected host, under the plan facts. */
  detail?: (h: HostX) => ReactNode;
  hostClass?: string;
}
export function ScenarioGraph({ plan, planKey, drawOnce = false, hostState, edgeState, stateLegend, detail, hostClass }: ScenarioGraphProps) {
  const { locale } = useI18n();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<string | null>(null);
  const [stamp, setStamp] = useState(0);
  const toggle = (key: string) => setCollapsed((s) => { const n = new Set(s); n.has(key) ? n.delete(key) : n.add(key); return n; });
  const phone = typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches;
  // Labels are translated and the state changes, so the graph is rebuilt when either does.
  const graph = useMemo(() => buildGraph({ plan, drawOnce, collapsed, onToggle: toggle, hostClass, hostState, edgeState }),
    [plan, drawOnce, collapsed, locale, hostState, edgeState, hostClass]); // eslint-disable-line react-hooks/exhaustive-deps
  const hosts = plan.hosts ?? [];
  // The canvas is rebuilt when a host's or a line's state changes, so what is drawn is never an older state.
  const stateKey = [
    ...hosts.map((h) => { const o = hostState?.(h as HostX); return o ? `${o.tone}${o.label}` : ""; }),
    ...(plan.connections ?? []).map((_, i) => edgeState?.("allowed", i)?.label ?? ""),
    ...(plan.verify_blocked ?? []).map((_, i) => edgeState?.("blocked", i)?.label ?? ""),
  ].join("|");
  const zoneKeys = [...(plan.networks ?? []).map((n) => n.id), ...(hosts.some((h) => !(h.networks ?? []).some((n) => (plan.networks ?? []).some((x) => x.id === n))) ? [""] : [])];
  const allShut = zoneKeys.length > 0 && zoneKeys.every((k) => collapsed.has(k));
  const picked = selected ? (hosts.find((h) => h.id === selected) as HostX | undefined) : undefined;
  // The detail panel takes room from the canvas (or gives it back). Fit the graph to its new size, once, without motion.
  const flow = useRef<ReactFlowInstance | null>(null);
  const open = !!picked;
  useEffect(() => {
    const id = window.setTimeout(() => flow.current?.fitView({ padding: 0.12, maxZoom: 1.1 }), 0);
    return () => window.clearTimeout(id);
  }, [open]);
  const tones = [...new Set(hosts.map((h) => hostState?.(h as HostX)).filter((x): x is Overlay => !!x).map((x) => `${x.tone}|${x.label}`))];
  const multiNet = hosts.some((h) => new Set(h.networks ?? []).size > 1);
  if (hosts.length === 0 && (plan.networks ?? []).length === 0) return <div className="canvas card-canvas topo" style={{ flex: "none" }}><Empty>{t("tp.emptyPlan")}</Empty></div>;
  return (
    <div className="sgraph" data-testid="scenario-graph">
      {/* The legend lists only what this graph really contains. */}
      <div className="legend" data-testid="sg-legend">
        {(plan.connections?.length ?? 0) > 0 && <span><span className="line" style={{ borderTopColor: ROUTE }} />{t("sg.lg.allowed")}</span>}
        {(plan.verify_blocked?.length ?? 0) > 0 && <span><span className="line" style={{ borderTop: `2px dashed ${BARRIER}` }} />{t("sg.lg.blocked")}</span>}
        {multiNet && <span data-testid="multi-network-note"><span className="line" style={{ borderTop: `1px dashed ${EDGE}` }} />{t("sg.lg.member")}</span>}
        {tones.map((x) => { const [tone, label] = x.split("|"); return <span key={x}><i className="sg-dot" style={{ background: TONE_COLOR[tone as Tone] }} aria-hidden />{label}</span>; })}
        {stateLegend && <span>{stateLegend}</span>}
        <span style={{ marginLeft: "auto", display: "flex", gap: 6 }}>
          {zoneKeys.length > 0 && <button className="small" data-testid="sg-collapse-all" onClick={() => setCollapsed(allShut ? new Set() : new Set(zoneKeys))}>{allShut ? t("sg.expandAll") : t("sg.collapseAll")}</button>}
          <button className="small" onClick={() => setStamp((s) => s + 1)}>{t("tp.resetLayout")}</button>
        </span>
      </div>
      <div className={`sg-body ${picked ? "with-detail" : ""}`}>
        <div className="canvas card-canvas topo" style={{ flex: "none" }}>
          <ReactFlow
            key={`${stamp}:${planKey}:${[...collapsed].sort().join(",")}:${locale}:${stateKey}`}
            defaultNodes={graph.nodes} defaultEdges={graph.edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
            nodesConnectable={false} deleteKeyCode={null}
            // Dragging changes nothing in the plan. On phones dragging is off, so the canvas pans and zooms
            // without small fake targets; a tap on a host still opens its details.
            nodesDraggable={!phone} edgesFocusable={false}
            onInit={(instance) => { flow.current = instance; }}
            onNodeClick={(_, node) => { if (node.type === "host") setSelected(node.id.slice(5)); }}
            onPaneClick={() => setSelected(null)}
            fitView fitViewOptions={{ padding: 0.12, maxZoom: 1.1 }} minZoom={0.15}
            proOptions={{ hideAttribution: true }}
          >
            <Background variant={BackgroundVariant.Dots} color={GRID} gap={22} size={1.4} style={{ background: "var(--bg-elev)" }} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
        {picked && <HostDetail plan={plan} host={picked} state={hostState?.(picked)} extra={detail?.(picked)} onClose={() => setSelected(null)} />}
      </div>
      {/* On a phone the whole graph fits the width, so its cards are small. The same hosts are listed here in
          full-size text; a host opens the same detail panel. Hidden on wider screens, where the cards are readable. */}
      <div className="sg-host-list" data-testid="sg-host-list">
        {hosts.map((h) => {
          const state = hostState?.(h as HostX);
          return (
            <button key={h.id} aria-pressed={selected === h.id} onClick={() => setSelected(selected === h.id ? null : h.id)}>
              <span style={{ flex: 1, minWidth: 0, textAlign: "left" }}>{h.role || h.id} <span className="tag">{t(runtimeKey(h))}</span></span>
              {state && <span style={{ color: TONE_COLOR[state.tone] }}>{state.label}</span>}
            </button>
          );
        })}
      </div>
      {!picked && <div className="muted sg-pick" style={{ fontSize: 13 }}>{t("sg.pick")}</div>}
    </div>
  );
}
