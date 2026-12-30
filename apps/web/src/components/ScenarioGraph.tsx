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

/** How a host's deployed version, entry point and ports were arrived at, and whether it can be deployed at all.
 *  The desktop card, the phone row and the detail panel all show these same marks. */
function BasisMarks({ h }: { h: HostX }) {
  const moved = (h.services ?? []).map((s) => ({ s, sx: s as { stated_port?: number; port_basis?: string } }))
    .filter(({ sx }) => sx.port_basis === "substitute_default" && typeof sx.stated_port === "number");
  return (
    <>
      {h.substitute_origin === "machine" && <AutoTag />}
      {(h as Versioned).version_basis && <><BasisTag of={h as Versioned} />{(h as Versioned).deployed_version && <span className="mono muted" style={{ fontSize: 12 }}>{(h as Versioned).deployed_version}</span>}</>}
      {h.exposure_basis === "inferred_entry_point" && <span className="tag sub" title={t("tp.entry.hint")}>{t("tp.entry")}</span>}
      {moved.map(({ s: svc, sx }, i) => <span key={i} className="tag sub">{t("tp.portMoved", { stated: sx.stated_port, port: svc.port })}</span>)}
      {h.deployable === false && <span className="tag" style={{ color: "var(--err-ink)" }} title={t("tp.notDeployable.hint")}>{t("tp.notDeployable")}</span>}
    </>
  );
}

interface ZoneData { net?: EnvNetwork; w: number; h: number; zoneKey: string; collapsed: boolean; count: number; tones: Tone[]; inside: { allowed: number; blocked: number }; onToggle: (key: string) => void }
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
      {/* Paths with both ends inside a collapsed segment have no line to show. They are counted here, so a path
          that still has to be reviewed is never simply gone. */}
      {data.collapsed && (data.inside.allowed > 0 || data.inside.blocked > 0) && (
        <div className="tzone-inside" data-testid="sg-zone-inside">{t("sg.inside", { allowed: data.inside.allowed, blocked: data.inside.blocked })}</div>
      )}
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

function HostNode({ data, selected }: NodeProps<{ host: EnvHost; state?: Overlay }>) {
  const h = data.host as HostX;
  const Icon = hostIcon(h);
  const st = planStatus(h);
  return (
    <div className="thost-wrap">
      <Handle type="target" position={Position.Left} id="l" className="thandle" isConnectable={false} />
      <article className={`thost ${selected ? "is-selected" : ""}`} data-testid="sg-host" style={data.state ? { borderLeft: `4px solid ${TONE_COLOR[data.state.tone]}` } : undefined}>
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

function PlannedEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, style, markerEnd, label, data }: EdgeProps<{ draw?: boolean; tone?: string; color?: string; track?: number }>) {
  // Lines between the same two boxes each get their own track (curvature and label height), so a blocked path
  // never lies on top of an allowed one.
  const track = data?.track ?? 0;
  const [d, lx, ly0] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, curvature: 0.25 + track * 0.3 });
  const ly = ly0 + track * 18;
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

type Path = Conn | BlockedPath;
/** A page's result for one allowed connection or blocked path. The page finds it from the path itself (its two
 *  hosts, port and protocol), never from the path's position in a list. */
export type EdgeState = (kind: "allowed" | "blocked", path: Path) => Overlay | undefined;
interface Build {
  plan: PlanX; allowRules: number; drawOnce: boolean; collapsed: Set<string>; onToggle: (key: string) => void;
  hostState?: (h: HostX) => Overlay | undefined;
  edgeState?: EdgeState;
}
const portText = (c: Path) => (c.port ? `${c.protocol ?? "tcp"}/${c.port}` : "");

function buildGraph({ plan, allowRules, drawOnce, collapsed, onToggle, hostState, edgeState }: Build): { nodes: Node[]; edges: Edge[] } {
  const nets = plan.networks ?? [];
  const hosts = plan.hosts ?? [];
  const netIds = new Set(nets.map((n) => n.id));
  const allowed = plan.connections ?? [], blocked = plan.verify_blocked ?? [];
  const paths = [...allowed, ...blocked].map((c) => ({ from: c.from_host, to: c.to_host }));
  // Each host sits in the zone of its first known network; any further networks are drawn as thin links to those zones.
  const home = (h: EnvHost) => h.networks?.find((n) => netIds.has(n)) ?? "";
  const zones: { key: string; net?: EnvNetwork; hosts: EnvHost[] }[] = [...nets]
    .sort((a, b) => Number(a.internal !== false) - Number(b.internal !== false)) // the exposed side first, nearest the outside
    .map((n) => ({ key: n.id, net: n, hosts: hosts.filter((h) => home(h) === n.id) }));
  const loose = hosts.filter((h) => home(h) === "");
  if (loose.length) zones.push({ key: "", hosts: loose });
  const zoneOf = new Map(hosts.map((h) => [h.id, home(h)]));
  const hostIds = new Set(hosts.map((h) => h.id));
  const shut = (hostId: string) => collapsed.has(zoneOf.get(hostId) ?? "");
  // Where a line to or from a host ends: the host, or its zone box when the zone is collapsed.
  const end = (hostId: string) => (shut(hostId) ? `zone:${zoneOf.get(hostId) ?? ""}` : `host:${hostId}`);
  const known = (c: Path) => hostIds.has(c.from_host) && hostIds.has(c.to_host);
  const insideOf = (key: string) => {
    const within = (c: Path) => known(c) && zoneOf.get(c.from_host) === key && zoneOf.get(c.to_host) === key;
    return { allowed: allowed.filter(within).length, blocked: blocked.filter(within).length };
  };

  const nodes: Node[] = [];
  const children: Node[] = [];
  let y = 0;
  zones.forEach((z) => {
    const zid = `zone:${z.key}`;
    const isShut = collapsed.has(z.key);
    const tones = [...new Set(z.hosts.map((h) => hostState?.(h as HostX)?.tone).filter((x): x is Tone => !!x))];
    const inside = insideOf(z.key);
    const common = { net: z.net, zoneKey: z.key, collapsed: isShut, count: z.hosts.length, tones, inside, onToggle };
    if (isShut) {
      const hgt = ZONE_HEAD + 8 + (inside.allowed || inside.blocked ? 24 : 0);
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
      id: `host:${h.id}`, type: "host", data: { host: h, state: hostState?.(h as HostX) }, parentNode: zid, extent: "parent",
      position: { x: at[h.id].x + ZONE_PAD, y: at[h.id].y + ZONE_HEAD },
    }));
    y += hgt + ZONE_GAP;
  });
  const midY = Math.max(0, (y - ZONE_GAP) / 2 - 60);
  nodes.push({ id: "gw", type: "gateway", data: { allow: allowRules }, position: { x: 300, y: midY }, selectable: false });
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
  // A host on a second segment keeps its thin link to that segment; when its own segment is collapsed the link
  // starts at the collapsed box, once per pair of segments.
  const memberSeen = new Set<string>();
  hosts.forEach((h) => h.networks?.forEach((nid) => {
    if (!netIds.has(nid) || nid === home(h)) return;
    const source = end(h.id), id = `m:${source}:${nid}`;
    if (memberSeen.has(id)) return;
    memberSeen.add(id);
    edges.push({ id, source, sourceHandle: "r", target: `zone:${nid}`, targetHandle: "l", type: "planned", style: { ...wire, strokeWidth: 1, strokeDasharray: "2 4" }, zIndex: 1 });
  }));

  // Lines between the same two boxes are given separate tracks, in the order they are added.
  const tracks = new Map<string, number>();
  const trackOf = (source: string, target: string) => { const k = `${source}>${target}`; const n = tracks.get(k) ?? 0; tracks.set(k, n + 1); return n; };
  // With a collapsed box at either end, the single paths between two boxes are summarised: one line for the allowed
  // ones and one for the blocked ones, each saying how many it stands for. Nothing is dropped.
  const summary = new Map<string, { source: string; target: string; kind: "allowed" | "blocked"; items: Path[] }>();
  const draw = (kind: "allowed" | "blocked", c: Path, i: number) => {
    if (!known(c)) return;
    const source = end(c.from_host), target = end(c.to_host);
    if (source === target) return; // both ends inside one collapsed segment: counted on the box itself
    if (shut(c.from_host) || shut(c.to_host)) {
      const key = `${kind}:${source}>${target}`;
      if (!summary.has(key)) summary.set(key, { source, target, kind, items: [] });
      summary.get(key)!.items.push(c);
      return;
    }
    const state = edgeState?.(kind, c);
    const base = kind === "blocked" ? `${t("tp.blocked")}${portText(c) ? ` ${portText(c)}` : ""}` : portText(c);
    const color = state ? TONE_COLOR[state.tone] : kind === "blocked" ? BARRIER : ROUTE;
    edges.push({
      id: `${kind === "blocked" ? "b" : "c"}:${i}`, source, sourceHandle: "r", target, targetHandle: "l",
      label: [base, state?.label].filter(Boolean).join(" · ") || undefined,
      // An allowed line is drawn once, right after the plan is produced, then static. It shows a planned rule, never traffic.
      type: "planned", data: { draw: kind === "allowed" && drawOnce, tone: kind === "blocked" ? "barrier" : "link", color: state ? color : undefined, track: trackOf(source, target) },
      className: kind === "allowed" && drawOnce ? "fresh" : undefined, zIndex: 1,
      style: kind === "blocked" ? { stroke: color, strokeWidth: 1.5, strokeDasharray: "3 5" } : { stroke: color, strokeWidth: 1.6 },
      markerEnd: kind === "allowed" ? { type: MarkerType.ArrowClosed, color, width: 16, height: 16 } : undefined,
    });
  };
  allowed.forEach((c, i) => draw("allowed", c, i));
  // Paths that must stay shut are drawn too, so the picture shows what is refused as well as what is opened.
  blocked.forEach((b, i) => draw("blocked", b, i));
  [...summary.values()].forEach((s, i) => {
    const color = s.kind === "blocked" ? BARRIER : ROUTE;
    edges.push({
      id: `s:${i}`, source: s.source, sourceHandle: "r", target: s.target, targetHandle: "l", type: "planned", zIndex: 1,
      label: t(s.kind === "blocked" ? "sg.sum.blocked" : "sg.sum.allowed", { n: s.items.length }),
      data: { tone: s.kind === "blocked" ? "barrier" : "link", track: trackOf(s.source, s.target) },
      style: s.kind === "blocked" ? { stroke: color, strokeWidth: 1.5, strokeDasharray: "3 5" } : { stroke: color, strokeWidth: 1.6 },
      markerEnd: s.kind === "allowed" ? { type: MarkerType.ArrowClosed, color, width: 16, height: 16 } : undefined,
    });
  });
  return { nodes, edges };
}

/** What the plan says about one host, plus whatever the page adds. Opened by selecting a host. */
function HostDetail({ plan, host, state, extra, onClose }: { plan: PlanX; host: HostX; state?: Overlay; extra?: ReactNode; onClose: () => void }) {
  const segName = new Map((plan.networks ?? []).map((n) => [n.id, n.segment || n.id]));
  const role = new Map((plan.hosts ?? []).map((h) => [h.id, h.role || h.id]));
  const line = (c: Path, other: string) => `${role.get(other) ?? other}${portText(c) ? ` ${portText(c)}` : ""}`;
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
        <dt>{t("sg.d.basis")}</dt><dd data-testid="sg-detail-basis" className="sg-marks"><BasisMarks h={host} />{!host.substitute_origin && !(host as Versioned).version_basis && host.exposure_basis !== "inferred_entry_point" && host.deployable !== false
          && !(host.services ?? []).some((x) => (x as { port_basis?: string }).port_basis === "substitute_default") && <span className="muted">{t("sg.d.none")}</span>}</dd>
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

/** The same plan for a phone, as full-size rows: segments that fold, hosts that open the detail panel, then the
 *  allowed connections and the blocked paths. A graph fitted to a phone is too small to read or to touch, so on a
 *  phone it is not drawn at all; nothing here is smaller than a finger. */
function PhoneOutline({ plan, allowRules, hostState, edgeState, selected, onSelect }: {
  plan: PlanX; allowRules: number; hostState?: (h: HostX) => Overlay | undefined; edgeState?: EdgeState; selected: string | null; onSelect: (id: string | null) => void;
}) {
  const nets = plan.networks ?? [], hosts = plan.hosts ?? [];
  const netIds = new Set(nets.map((n) => n.id));
  const home = (h: EnvHost) => h.networks?.find((n) => netIds.has(n)) ?? "";
  const role = new Map(hosts.map((h) => [h.id, h.role || h.id]));
  const zones = [...nets.map((n) => ({ key: n.id, net: n as EnvNetwork | undefined })), ...(hosts.some((h) => home(h) === "") ? [{ key: "", net: undefined }] : [])];
  const row = (kind: "allowed" | "blocked", c: Path, i: number) => {
    const state = edgeState?.(kind, c);
    return (
      <li key={`${kind}${i}`} data-testid={`sg-path-${kind}`}>
        <span>{role.get(c.from_host) ?? c.from_host} → {role.get(c.to_host) ?? c.to_host}{portText(c) ? <span className="mono"> {portText(c)}</span> : null}</span>
        {state && <span style={{ color: TONE_COLOR[state.tone] }}>{state.label}</span>}
      </li>
    );
  };
  return (
    <div className="sg-outline" data-testid="sg-outline">
      <div className="muted" style={{ fontSize: 14 }}>{t("tp.gw.sub", { n: allowRules })}</div>
      {zones.map((z) => {
        const mine = hosts.filter((h) => home(h) === z.key);
        return (
          <details key={z.key} open data-testid="sg-zone">
            <summary>
              <strong>{z.net ? z.net.segment ?? z.net.id : t("tp.noSeg")}</strong>
              {z.net && <span className="muted"> {z.net.internal ? t("tp.isolated") : t("tp.external")}</span>}
              <span className="muted" data-testid="sg-zone-count"> · {t("sg.hosts", { n: mine.length })}</span>
            </summary>
            {mine.map((h) => {
              const state = hostState?.(h as HostX);
              const more = (h.networks ?? []).filter((n) => netIds.has(n) && n !== z.key);
              return (
                <button key={h.id} data-testid="sg-host" aria-pressed={selected === h.id} onClick={() => onSelect(selected === h.id ? null : h.id)}>
                  <span className="sg-outline-host">
                    {h.role || h.id} <span className="tag" data-testid="sg-runtime">{t(runtimeKey(h))}</span>
                    {(h as HostX).substitute_for && <> <span className="tag sub" data-testid="host-substitute">{t("tp.sub", { orig: (h as HostX).substitute_for })}</span></>}
                    {" "}<BasisMarks h={h as HostX} />
                    {more.length > 0 && <span className="muted" style={{ display: "block", fontSize: 13 }}>{t("sg.alsoOn", { names: joinList(more.map((n) => nets.find((x) => x.id === n)?.segment ?? n)) })}</span>}
                  </span>
                  {state && <span data-testid="sg-host-state" style={{ color: TONE_COLOR[state.tone], flex: "none" }}>{state.label}</span>}
                </button>
              );
            })}
          </details>
        );
      })}
      {(plan.connections?.length ?? 0) > 0 && <><h4>{t("sg.ph.allowed")}</h4><ul>{plan.connections!.map((c, i) => row("allowed", c, i))}</ul></>}
      {(plan.verify_blocked?.length ?? 0) > 0 && <><h4>{t("sg.ph.blocked")}</h4><ul>{plan.verify_blocked!.map((c, i) => row("blocked", c, i))}</ul></>}
    </div>
  );
}

export interface ScenarioGraphProps {
  plan: PlanX;
  /** Changes when the plan changes, so the layout is rebuilt. Anything else (a state update) keeps the view. */
  planKey: string;
  /** How many allow rules the plan has, when the plan object given here does not carry its rules. */
  allowRules?: number;
  /** Draw the allowed lines once (right after planning). */
  drawOnce?: boolean;
  /** The page's own state per host (deployment state, validation result). Absent: only the plan is shown. */
  hostState?: (h: HostX) => Overlay | undefined;
  /** The page's own result for one allowed connection or one blocked path. */
  edgeState?: EdgeState;
  /** What the status colours mean on this page, in one sentence for the legend. */
  stateLegend?: string;
  /** More about the selected host, under the plan facts. */
  detail?: (h: HostX) => ReactNode;
}
export function ScenarioGraph({ plan, planKey, allowRules, drawOnce = false, hostState, edgeState, stateLegend, detail }: ScenarioGraphProps) {
  const { locale } = useI18n();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<string | null>(null);
  const [stamp, setStamp] = useState(0);
  const toggle = (key: string) => setCollapsed((s) => { const n = new Set(s); n.has(key) ? n.delete(key) : n.add(key); return n; });
  const phone = typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches;
  const rules = allowRules ?? (plan.access_rules ?? []).filter((r) => r.action === "allow").length;
  // Labels are translated and the state changes, so the graph is rebuilt when either does.
  const graph = useMemo(() => buildGraph({ plan, allowRules: rules, drawOnce, collapsed, onToggle: toggle, hostState, edgeState }),
    [plan, rules, drawOnce, collapsed, locale, hostState, edgeState]); // eslint-disable-line react-hooks/exhaustive-deps
  const hosts = plan.hosts ?? [];
  const zoneKeys = [...(plan.networks ?? []).map((n) => n.id), ...(hosts.some((h) => !(h.networks ?? []).some((n) => (plan.networks ?? []).some((x) => x.id === n))) ? [""] : [])];
  const allShut = zoneKeys.length > 0 && zoneKeys.every((k) => collapsed.has(k));
  const picked = selected ? (hosts.find((h) => h.id === selected) as HostX | undefined) : undefined;
  // The canvas is mounted once per plan, layout and language. A state update (a deployment state, a check result)
  // changes what the nodes and lines say, not where the viewer is looking: it is pushed into the mounted canvas,
  // keeping the pan, the zoom and any card the viewer has moved.
  const flow = useRef<ReactFlowInstance | null>(null);
  const structure = `${stamp}:${planKey}:${[...collapsed].sort().join(",")}:${locale}`;
  const mounted = useRef(structure);
  useEffect(() => {
    const instance = flow.current;
    if (!instance || mounted.current !== structure) { mounted.current = structure; return; }
    const at = new Map(instance.getNodes().map((n) => [n.id, n.position]));
    instance.setNodes(graph.nodes.map((n) => ({ ...n, position: at.get(n.id) ?? n.position })));
    instance.setEdges(graph.edges);
  }, [graph]); // eslint-disable-line react-hooks/exhaustive-deps
  // The detail panel takes room from the canvas (or gives it back). Fit the graph to its new size, once, without motion.
  const open = !!picked;
  const fitted = useRef(open);
  useEffect(() => {
    if (fitted.current === open) return;
    fitted.current = open;
    const id = window.setTimeout(() => flow.current?.fitView({ padding: 0.12, maxZoom: 1.1 }), 0);
    return () => window.clearTimeout(id);
  }, [open]);
  const tones = [...new Set(hosts.map((h) => hostState?.(h as HostX)).filter((x): x is Overlay => !!x).map((x) => `${x.tone}|${x.label}`))];
  const multiNet = hosts.some((h) => new Set(h.networks ?? []).size > 1);
  if (hosts.length === 0 && (plan.networks ?? []).length === 0) return <div className="canvas card-canvas topo" style={{ flex: "none" }}><Empty>{t("tp.emptyPlan")}</Empty></div>;
  return (
    <div className="sgraph" data-testid="scenario-graph">
      {/* The legend lists only what this graph really contains. On a phone the rows carry their own words. */}
      <div className="legend" data-testid="sg-legend">
        {!phone && (plan.connections?.length ?? 0) > 0 && <span><span className="line" style={{ borderTopColor: ROUTE }} />{t("sg.lg.allowed")}</span>}
        {!phone && (plan.verify_blocked?.length ?? 0) > 0 && <span><span className="line" style={{ borderTop: `2px dashed ${BARRIER}` }} />{t("sg.lg.blocked")}</span>}
        {multiNet && !phone && <span data-testid="multi-network-note"><span className="line" style={{ borderTop: `1px dashed ${EDGE}` }} />{t("sg.lg.member")}</span>}
        {!phone && tones.map((x) => { const [tone, label] = x.split("|"); return <span key={x}><i className="sg-dot" style={{ background: TONE_COLOR[tone as Tone] }} aria-hidden />{label}</span>; })}
        {stateLegend && !phone && <span>{stateLegend}</span>}
        {!phone && (
          <span style={{ marginLeft: "auto", display: "flex", gap: 6 }}>
            {zoneKeys.length > 0 && <button className="small" data-testid="sg-collapse-all" onClick={() => setCollapsed(allShut ? new Set() : new Set(zoneKeys))}>{allShut ? t("sg.expandAll") : t("sg.collapseAll")}</button>}
            <button className="small" onClick={() => setStamp((s) => s + 1)}>{t("tp.resetLayout")}</button>
          </span>
        )}
      </div>
      <div className={`sg-body ${picked ? "with-detail" : ""}`}>
        {phone ? <PhoneOutline plan={plan} allowRules={rules} hostState={hostState} edgeState={edgeState} selected={selected} onSelect={setSelected} /> : (
          <div className="canvas card-canvas topo" style={{ flex: "none" }}>
            <ReactFlow
              key={structure}
              defaultNodes={graph.nodes} defaultEdges={graph.edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
              nodesConnectable={false} deleteKeyCode={null} edgesFocusable={false}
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
        )}
        {picked && <HostDetail plan={plan} host={picked} state={hostState?.(picked)} extra={detail?.(picked)} onClose={() => setSelected(null)} />}
      </div>
      {/* Said only while there is a host card to select. */}
      {!phone && !picked && !allShut && <div className="muted" style={{ fontSize: 13 }}>{t("sg.pick")}</div>}
    </div>
  );
}
