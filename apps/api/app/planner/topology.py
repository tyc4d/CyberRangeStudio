"""Deterministic least-access topology builder for a Scenario IR."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from cr_contracts import iter_errors

from app.cti.answers import MACHINE, machine_filled
from app.cti.missing import is_attacker_role, is_communication_description, literal_external_destinations
from app.flags.profiles import add_flag_objective
from app.planner.catalogue import component_by_id
from app.planner.synthetic_data import IDENTITY_DATASET, PII_DATASET, SEED_TABLES


def connections_digest(plan: dict[str, Any]) -> str:
    """Stable sha256 over a plan's connections, used to bind human approval to an exact ruleset."""
    connections = plan.get("connections", []) if isinstance(plan, dict) else []
    canonical = sorted(
        json.dumps(
            {"from_host": c.get("from_host"), "to_host": c.get("to_host"),
             "port": c.get("port"), "protocol": c.get("protocol", "tcp")},
            sort_keys=True,
        )
        for c in connections
    )
    return hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest()


def _host_id(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "target").casefold()).strip("_") or "target"


def _is_attacker(host: dict[str, Any]) -> bool:
    return is_attacker_role(host.get("role", ""))


def _role_contains(role: str, term: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(term.casefold())}(?![a-z0-9])", role.casefold()))


_EXPOSED_TERMS = ("exposed", "external", "internet", "internet-facing", "public", "public-facing", "web", "dmz", "對外")
_INTERNAL_TERMS = ("internal", "內部", "內網", "management", "isolated", "隔離")
_OUTBOUND_CUE_RE = re.compile(
    r"\b(?:outbound|outgoing)\b|對外|向外|外部網域|"
    r"發出.{0,16}(?:連線|connection)|"
    r"(?:connected|connects?|connection|request)\b.{0,40}\bto\b.{0,24}\b(?:external|remote|internet)\b",
    re.IGNORECASE,
)
_HTTP_PROTOCOL_RE = re.compile(r"\bhttps?\b", re.IGNORECASE)
_DOMAIN_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?![A-Za-z0-9_.-])"
)
_NO_HOST = frozenset({"", "unknown", "unspecified", "none", "null", "n/a"})
# Techniques whose target is, by definition, where the intrusion enters from outside.
_ENTRY_TECHNIQUES = ("T1190", "T1133", "T1189", "T1566", "T1195", "T1199")


def _source_clauses(text: str) -> list[str]:
    """Split evidence at sentence/clause boundaries while preserving FQDNs."""
    protected = _DOMAIN_VALUE_RE.sub(lambda match: match.group(0).replace(".", "\x00"), text)
    return [part.strip().replace("\x00", ".")
            for part in re.split(r"(?<=[.!?;；。！？])\s+|\n+", protected) if part.strip()]


def _source_states_internal(host: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]]) -> bool:
    """Read an internal-host phrase only from verified evidence naming this exact host."""
    name = str(host.get("name") or "").strip()
    if not name:
        return False
    # A dot or hyphen continues a hostname label; it cannot delimit a shorter host alias.
    name_re = re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", re.IGNORECASE)
    host_kind = r"(?:host|endpoint|server|machine|computer|workstation|desktop|pc|database|db|asset|node|system|主機|端點|伺服器|資料庫|工作站|電腦)"
    internal_re = r"(?:\binternal\b|內部|內網)"
    internal_before_host = re.compile(
        rf"{internal_re}(?:\s+(?:network|private|corporate|company|local|web))*\s*{host_kind}\s*[:#-]?\s*$",
        re.IGNORECASE,
    )
    name_followed_by_internal = re.compile(
        rf"^\s*(?:(?:is|was|,|:|[-(])\s*)?(?:an?\s+)?{internal_re}(?:\s+(?:{host_kind}|network|subnet|segment))?\b",
        re.IGNORECASE,
    )
    name_in_internal_network = re.compile(
        rf"^.{{0,40}}\b(?:in|within|on)\s+(?:the\s+)?{internal_re}\s+(?:network|subnet|segment)\b",
        re.IGNORECASE,
    )
    for ref in host.get("evidence_refs", []) or []:
        evidence = evidence_by_id.get(str(ref), {})
        quote = str(evidence.get("quote") or "")
        if evidence.get("quote_verified") is not True:
            continue
        for clause in _source_clauses(quote):
            for mention in name_re.finditer(clause):
                prefix, suffix = clause[:mention.start()], clause[mention.end():]
                if (internal_before_host.search(prefix)
                        or name_followed_by_internal.search(suffix)
                        or name_in_internal_network.search(suffix)):
                    return True
    return False


def _outbound_observations(ir: dict[str, Any], host: dict[str, Any]) -> list[tuple[str, str]]:
    """Return verified host-to-external HTTPS observations from the host's own clause."""
    name = str(host.get("name") or "").strip()
    if not name:
        return []
    name_re = re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", re.IGNORECASE)
    evidence_by_id = {
        str(item.get("id")): item for item in ir.get("evidence", [])
        if isinstance(item, dict) and item.get("id")
    }
    refs = set(str(ref) for ref in (host.get("evidence_refs") or []))
    for action in ir.get("actions", []):
        if not isinstance(action, dict):
            continue
        if host.get("id") in {action.get("source_host_ref"), action.get("target_host_ref")}:
            refs.update(str(ref) for ref in (action.get("evidence_refs") or []))
    observations: list[tuple[str, str]] = []
    known_hosts = [entry for entry in ir.get("hosts", []) if isinstance(entry, dict)]
    if not known_hosts:
        known_hosts = [host]

    def named_hosts(clause: str) -> set[str]:
        """Host ids explicitly named in a source clause, with hostname-safe boundaries."""
        matched: set[str] = set()
        for entry in known_hosts:
            if _is_attacker(entry):
                continue
            host_id = _host_id(entry.get("id") or entry.get("name") or entry.get("hostname"))
            names = {str(entry.get("id") or ""), str(entry.get("name") or ""),
                     str(entry.get("hostname") or "")}
            for value in names:
                value = value.strip()
                if len(value) < 2:
                    continue
                boundary_name = re.compile(
                    rf"(?<![A-Za-z0-9_.-]){re.escape(value)}(?![A-Za-z0-9_.-])", re.IGNORECASE)
                if boundary_name.search(clause):
                    matched.add(host_id)
                    break
        return matched

    for ref in refs:
        evidence = evidence_by_id.get(ref, {})
        if evidence.get("quote_verified") is not True:
            continue
        for clause in _source_clauses(str(evidence.get("quote") or "")):
            if not name_re.search(clause) or not _OUTBOUND_CUE_RE.search(clause) or not _HTTP_PROTOCOL_RE.search(clause):
                continue
            # A report about one host can mention another host as the network actor. When
            # both are named in the same clause, attribution is ambiguous without a parseable
            # subject relation, so leave the observation unattached.
            explicitly_named = named_hosts(clause)
            if explicitly_named != {_host_id(host.get("id") or host.get("name"))}:
                continue
            for domain in literal_external_destinations(clause):
                if name_re.fullmatch(domain):
                    continue
                candidate = (domain, "HTTPS")
                if candidate not in observations:
                    observations.append(candidate)
    return observations


def _stated_exposure(host: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]] | None = None) -> bool | None:
    """Exposure the IR states for this host: user placement, source evidence, then role."""
    field_sources = host.get("field_sources") if isinstance(host.get("field_sources"), dict) else {}
    if field_sources.get("network_placement") == "user":
        placement = str(host.get("network_placement") or "")
        if any(_role_contains(placement, term) or (not term.isascii() and term in placement)
               for term in _INTERNAL_TERMS):
            return False
        if any(_role_contains(placement, term) or (not term.isascii() and term in placement)
               for term in _EXPOSED_TERMS):
            return True
    if evidence_by_id and _source_states_internal(host, evidence_by_id):
        return False
    for text in (str(host.get("network_placement", "")), str(host.get("role", ""))):
        if not text.strip():
            continue
        if any(_role_contains(text, term) or (not term.isascii() and term in text) for term in _INTERNAL_TERMS):
            return False
        if any(_role_contains(text, term) or (not term.isascii() and term in text) for term in _EXPOSED_TERMS):
            return True
    return None


def _is_exposed(host: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]] | None = None) -> bool:
    if _is_attacker(host):
        return True
    if host.get("_inferred_entry"):
        return True
    return _stated_exposure(host, evidence_by_id) is True


def _entry_host_ids(ir: dict[str, Any], candidates: set[str]) -> tuple[list[str], str]:
    """Hosts the attack must enter through when the IR states no exposure for any host.

    Preference: targets of initial-access actions; otherwise the target of the earliest
    action that names a host. Returned with the basis so the plan can say it is inferred.
    """
    actions = [action for action in ir.get("actions", []) if isinstance(action, dict)]

    def target(action: dict[str, Any]) -> str | None:
        ref = action.get("target_host_ref")
        if not isinstance(ref, str) or ref.strip().casefold() in _NO_HOST:
            return None
        hid = _host_id(ref)
        return hid if hid in candidates else None

    initial = []
    for action in actions:
        tactic = str(action.get("attack_tactic") or action.get("tactic_id") or "").casefold()
        technique = str(action.get("attack_technique") or action.get("technique_id") or "").upper()
        if tactic in {"initial-access", "ta0001"} or technique.startswith(_ENTRY_TECHNIQUES):
            if target(action):
                initial.append((target(action), str(action.get("id"))))
    if initial:
        ids = list(dict.fromkeys(hid for hid, _ in initial))
        return ids, "initial-access action(s) " + ", ".join(aid for _, aid in initial)
    has_predecessor = {relation.get("to_action") for relation in ir.get("relations", []) if isinstance(relation, dict)}
    ordered = [a for a in actions if a.get("id") not in has_predecessor] + [a for a in actions if a.get("id") in has_predecessor]
    for action in ordered:
        if target(action):
            return [target(action)], f"earliest action with a named target ({action.get('id')})"
    return [], ""


def _substitute_port(service: dict[str, Any]) -> tuple[int, str] | None:
    """Where a substitute actually listens when it cannot serve the original service's port.

    A stand-in image only listens on its own ports. Declaring the original port (say 443 for
    a product replaced by nginx) would describe a deployment that cannot exist.
    """
    component = component_by_id(service.get("catalogue_component"))
    if not service.get("is_substitute") or not component or not component.get("default_ports"):
        return None
    try:
        stated = int(service.get("port"))
    except (TypeError, ValueError):
        return None
    protocol = str(service.get("protocol", "tcp")).casefold()
    if any(int(entry["port"]) == stated and str(entry.get("protocol", "tcp")) == protocol
           for entry in component["default_ports"]):
        return None
    entry = component["default_ports"][0]
    return int(entry["port"]), str(entry.get("protocol", "tcp"))


def _port_for(service: dict[str, Any]) -> tuple[int, str] | None:
    replaced = _substitute_port(service)
    if replaced:
        return replaced
    try:
        port = int(service.get("port"))
        if 1 <= port <= 65535:
            protocol = str(service.get("protocol", "tcp")).casefold()
            return port, protocol if protocol in {"tcp", "udp"} else "tcp"
    except (TypeError, ValueError):
        pass
    component = component_by_id(service.get("catalogue_component"))
    if component and component.get("default_ports"):
        entry = component["default_ports"][0]
        return int(entry["port"]), str(entry.get("protocol", "tcp"))
    name = str(service.get("name", "")).casefold()
    known_ports = {"http": (80, "tcp"), "https": (443, "tcp"), "ssh": (22, "tcp"),
                   "mysql": (3306, "tcp"), "postgres": (5432, "tcp"),
                   "postgresql": (5432, "tcp"), "redis": (6379, "tcp"), "dns": (53, "udp"),
                   "smb": (445, "tcp"),
                   # IANA-registered defaults for protocol services a report names without a port.
                   "rdp": (3389, "tcp"), "remote desktop": (3389, "tcp"), "ldap": (389, "tcp"),
                   "winrm": (5985, "tcp"), "mssql": (1433, "tcp"), "ftp": (21, "tcp"),
                   "smtp": (25, "tcp"), "telnet": (23, "tcp"), "vnc": (5900, "tcp"), "kerberos": (88, "tcp")}
    for label, result in known_ports.items():
        # Whole words only: "rdp" must not match inside "wordpress".
        if re.search(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])", name):
            return result
    return None


def _service_matches_action(service: dict[str, Any], action: dict[str, Any]) -> bool:
    text = " ".join(str(action.get(key, "")) for key in ("name", "description")).casefold()
    if not text:
        return False
    if any(str(cve).casefold() in text for cve in service.get("cve", [])):
        return True
    labels = [str(service.get("name", ""))]
    component = component_by_id(service.get("catalogue_component"))
    if component:
        labels.extend(component.get("aliases", []))
        for substitute in component.get("substitutes_for", []):
            labels.extend(substitute.get("names", []))
    return any(label and re.search(rf"(?<![\w]){re.escape(label.casefold())}(?![\w])", text)
               for label in labels)


def _required_services(services: list[dict[str, Any]], actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matched = [service for service in services
               if any(_service_matches_action(service, action) for action in actions)]
    if matched:
        return matched
    return services if len(services) == 1 else []


def _segmentation_expectations(hosts: list[dict[str, Any]], connections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Paths that must stay closed: an attacker-origin host must NOT reach an internal-only
    host's service port unless a connection was explicitly opened. Module 8 probes each of
    these and fails the report if any connects.
    """
    verify_blocked: list[dict[str, Any]] = []
    allowed = {(c["from_host"], c["to_host"], c.get("port")) for c in connections}
    for source in hosts:
        if "external" not in source.get("networks", []) and not _is_attacker({"role": source.get("role", "")}):
            continue
        for dest in hosts:
            if dest["id"] == source["id"]:
                continue
            if "external" in dest.get("networks", []):
                continue  # dest is itself exposed; segmentation is about internal-only hosts
            # Only assert a block where network isolation actually enforces it: hosts that
            # share a network are mutually reachable on every port (Docker does not filter
            # per-port between containers on the same network), so claiming such a pair is
            # "blocked" would be false. The connection/access rules are declarative intent;
            # real same-network micro-segmentation is a documented limitation, not verified here.
            if set(source.get("networks", [])) & set(dest.get("networks", [])):
                continue
            for svc in dest.get("services", []):
                port = svc.get("port")
                if (source["id"], dest["id"], port) in allowed:
                    continue
                verify_blocked.append({
                    "from_host": source["id"], "to_host": dest["id"], "port": port,
                    "protocol": svc.get("protocol", "tcp"),
                    "reason": f"{source['id']} shares no network with internal service {dest['id']}:{port} and must not reach it.",
                })
    return verify_blocked


def build_environment_plan(ir: dict[str, Any]) -> dict[str, Any]:
    """The faithful plan: only what the IR states, plus the attacker scaffold. Never composes."""
    hosts = [copy.deepcopy(host) for host in ir.get("hosts", []) if host.get("id")]
    seen = {_host_id(host["id"]) for host in hosts}
    hosts_by_id = {_host_id(host["id"]): host for host in hosts}
    evidence_by_id = {
        str(item.get("id")): item for item in ir.get("evidence", [])
        if isinstance(item, dict) and item.get("id")
    }
    target_hosts = [host for host in hosts if not _is_attacker(host)]
    if not target_hosts:
        target = {"id": "target", "role": "target", "service_refs": []}
        hosts.append(target)
        hosts_by_id["target"] = target
        target_hosts = [target]

    attacker_hosts = [host for host in hosts if _is_attacker(host)]
    notes: list[str] = []
    if not attacker_hosts and ir.get("actions"):
        attacker_id = "attacker"
        serial = 2
        while attacker_id in seen:
            attacker_id = f"attacker_{serial}"
            serial += 1
        attacker = {"id": attacker_id, "role": "attacker", "service_refs": []}
        hosts.append(attacker)
        hosts_by_id[attacker_id] = attacker
        attacker_hosts = [attacker]
        notes.append("An attacker host was added as a lab scaffold because the IR did not define one.")

    services = [item for item in ir.get("services", []) if item.get("id")]
    target_ids = {_host_id(host["id"]) for host in target_hosts}

    # Without any reachable target the attacker has no way in and the chain cannot start.
    # If the IR states no exposure, expose only the entry host and say that this is inferred.
    if ir.get("actions") and not any(_stated_exposure(host, evidence_by_id) is True for host in target_hosts):
        undecided = {hid for hid in target_ids if _stated_exposure(hosts_by_id[hid], evidence_by_id) is None}
        entry_ids, basis = _entry_host_ids(ir, undecided)
        for hid in entry_ids:
            hosts_by_id[hid]["_inferred_entry"] = True
            notes.append(f"Host {hid} was placed on the external network as the inferred entry point "
                         f"(basis: {basis}); the source does not state its network placement. Confirm or correct it.")
        if not entry_ids:
            notes.append("No target host is stated or inferable as reachable from outside; the attacker has no path "
                         "to any target until a host's network placement is supplied.")
    for host in target_hosts:
        for destination, protocol in _outbound_observations(ir, host):
            name = str(host.get("name") or host.get("id"))
            notes.append(
                f"Verified source evidence describes outbound {protocol} from {name} to {destination}. "
                "TCP/443 is only a default-port candidate; destination and port remain unconfirmed. "
                "No egress allow rule was added; use an isolated sinkhole if the behavior is required.")
    assigned: dict[str, list[dict[str, Any]]] = {hid: [] for hid in target_ids}
    unassigned: list[str] = []
    for service in services:
        refs = [hid for hid, host in hosts_by_id.items()
                if service.get("id") in host.get("service_refs", []) or _host_id(service.get("host_ref")) == hid]
        if not refs and len(target_ids) == 1:
            refs = list(target_ids)
        for hid in refs:
            if hid in assigned:
                assigned[hid].append(service)
        if not refs:
            unassigned.append(service["id"])

    environment_hosts: list[dict[str, Any]] = []
    _emitted: set[str] = set()
    for host in hosts:
        hid = _host_id(host["id"])
        if hid in _emitted:
            # Upstream may carry two host records that normalize to the same id
            # (e.g. "victim-web" and "victim_web"); emit each host once.
            continue
        _emitted.add(hid)
        entries = []
        switched_off = [service for service in assigned.get(hid, []) if service.get("lab_enabled") is False]
        if switched_off:
            # The user answered that the lab will not run these; no port, no path, not reproduced.
            assigned[hid] = [service for service in assigned[hid] if service.get("lab_enabled") is not False]
            automatic = any(machine_filled(service, "lab_enabled") for service in switched_off)
            notes.append(f"Host {hid}: not enabled in the lab by {'an automatic fill' if automatic else 'the user' + chr(39) + 's choice'}: "
                         + ", ".join(str(service.get("name")) for service in switched_off)
                         + ". Steps that rely on them are not reproduced.")
        unplaced = [service for service in assigned.get(hid, []) if service.get("placement") == "conflict"]
        if unplaced:
            # Module 4 found that these cannot share this host's single image.
            assigned[hid] = [service for service in assigned[hid] if service.get("placement") != "conflict"]
            notes.append(f"Host {hid} deploys one component; not deployed there: "
                         + ", ".join(f"{service.get('name')} ({service.get('catalogue_component')})" for service in unplaced)
                         + ". Move them to another host or remove them.")
        if hid in assigned:
            for service in assigned[hid]:
                port_proto = _port_for(service)
                if not port_proto:
                    notes.append(f"No port is known for service {service.get('name')} ({service.get('id')}); it remains unreachable by default.")
                    continue
                port, protocol = port_proto
                entry: dict[str, Any] = {"name": str(service.get("name", service["id"])), "port": port, "protocol": protocol}
                if _substitute_port(service):
                    component = component_by_id(service.get("catalogue_component")) or {}
                    entry.update({"stated_port": int(service["port"]), "port_basis": "substitute_default"})
                    notes.append(
                        f"Service {service.get('name')} on host {hid} is stated on port {service['port']}, but its substitute "
                        f"{component.get('name', service.get('catalogue_component'))} only listens on {port}. The lab uses "
                        f"{port}; this port is a substitution, not a fact from the source.")
                else:
                    component = component_by_id(service.get("catalogue_component"))
                    supported = {int(p["port"]) for p in (component or {}).get("default_ports", [])}
                    if component and component.get("image") and supported and port not in supported:
                        notes.append(
                            f"Service {service.get('name')} on host {hid} uses port {port}, which "
                            f"{component.get('name', component['id'])} does not listen on ({sorted(supported)}). "
                            "IaC generation will refuse this until the port or the component is changed.")
                entries.append(entry)
        network_refs = [] if _is_attacker(host) else ["scenario-internal"]
        if _is_exposed(host, evidence_by_id):
            network_refs.append("external")
        env_host: dict[str, Any] = {
            "id": hid,
            "role": str(host.get("role", "host")),
            "networks": network_refs,
            "services": entries,
        }
        if unplaced:
            env_host["unplaced_services"] = [
                {"name": str(service.get("name", service["id"])), "component": service.get("catalogue_component"),
                 "reason": "host already uses another component"} for service in unplaced]
        if host.get("_inferred_entry"):
            env_host["exposure_basis"] = "inferred_entry_point"
        elif not _is_attacker(host) and _stated_exposure(host, evidence_by_id) is not None:
            env_host["exposure_basis"] = "stated"
        component_ids = list(dict.fromkeys(service.get("catalogue_component") for service in assigned.get(hid, [])
                                           if service.get("catalogue_component")))
        if len(component_ids) > 1:
            notes.append(f"Host {hid} has services from multiple catalogue components; the plan schema has one image_hint, so inspect its image selection.")
        if _is_attacker(host):
            env_host["image_hint"] = "oss-attacker"
            env_host["component_mode"] = "real"
        else:
            for service in assigned.get(hid, []):
                if service.get("catalogue_component"):
                    env_host["image_hint"] = service["catalogue_component"]
                    if service.get("is_substitute"):
                        # The image is real software, but it stands in for what the source names.
                        env_host["substitute_for"] = str(service.get("name") or service.get("id"))
                        env_host["substitute_basis"] = str(service.get("substitute_basis") or "catalogue_substitute")
                        if machine_filled(service, "catalogue_component"):
                            env_host["substitute_origin"] = MACHINE  # picked by the one-click fill, not by a person
                    if service.get("version_basis") in {"assumed", "substituted"}:
                        # Real software, but not a release the source establishes.
                        env_host["version_basis"] = service["version_basis"]
                        env_host["deployed_version"] = service.get("deployed_version")
                    break
            # A host whose service maps to a real catalogue component is deployed as the
            # real open-source software; otherwise it falls back to a benign substitute.
            component = component_by_id(env_host.get("image_hint"))
            if component and component.get("runtime") not in (None, "container", "vm"):
                # The catalogue knows this software but cannot deploy it. Say so instead of
                # presenting it as a real or substitute component.
                env_host["runtime"] = str(component.get("runtime") or "unsupported")
                env_host["deployable"] = False
                env_host["not_deployed_reason"] = (
                    f"{component.get('name', component['id'])} 無法由元件目錄部署"
                    f"（{component.get('fidelity') or '沒有可部署的環境'}）；這台主機不會被部署，也不以替身頂替。")
                notes.append(f"Host {hid} needs {component.get('name', component['id'])}, which the catalogue cannot "
                             f"deploy ({component.get('fidelity') or 'no deployable fixture'}). It is not replaced by a stand-in.")
            elif component and component.get("runtime") == "vm":
                env_host["runtime"] = "vm"
                spec = component.get("vm_spec", {})
                env_host["guest"] = {
                    "os_family": component.get("os_family"), "os_release": component.get("os_release"),
                    "image_ref": component.get("image_ref"), "image_digest": component.get("image_digest"),
                    "cpu": spec.get("cpu"), "memory_mib": spec.get("memory_mib"), "disk_gib": spec.get("disk_gib"),
                }
                if component.get("deployable") is False:
                    # A VM the catalogue cannot build yet is neither "real" nor a substitute.
                    env_host["deployable"] = False
                    env_host["not_deployed_reason"] = (
                        f"{component.get('name', component['id'])} 需要尚未備妥的 VM 映像"
                        f"（{component.get('fidelity') or '沒有驗證過的映像'}）；這台主機不會被部署。")
                    notes.append(f"Host {hid} needs {component.get('name', component['id'])} as a VM, which is not "
                                 f"deployable yet ({component.get('fidelity') or 'no validated image'}).")
                else:
                    env_host["component_mode"] = "real"
            else:
                env_host["runtime"] = "container"
                env_host["component_mode"] = "real" if component and component.get("image") else "substitute"
                if not component:
                    # Nothing deployable is known for this machine. It stays in the plan as a
                    # described asset and is left out of deployment until a service is supplied.
                    named = [str(service.get("name")) for service in assigned.get(hid, [])]
                    env_host["deployable"] = False
                    env_host["not_deployed_reason"] = (
                        ("服務 " + "、".join(named) + " 在元件目錄中沒有可部署的對應；選定替代元件後這台主機才會納入部署。") if named else
                        "來源只描述了這台主機（或它存放的資料），沒有描述可部署的服務；補上服務後才會納入部署。")
                    env_host.pop("component_mode", None)
                    notes.append(f"Host {hid} is not deployed: no deployable service is known for it. "
                                 "Steps that act on it are not reproduced.")
        environment_hosts.append(env_host)

    if unassigned:
        notes.append("Services without a resolved host association were left out of host service lists: " + ", ".join(unassigned) + ".")

    connections: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = [{"from": "*", "to": "*", "action": "deny"}]
    action_by_id = {action.get("id"): action for action in ir.get("actions", [])}
    attacker_id = _host_id(attacker_hosts[0]["id"]) if attacker_hosts else None

    def add_connection(source_id: str, dest_id: str, port_proto: tuple[int, str] | None, reason: str) -> None:
        if source_id == dest_id:
            return
        connection: dict[str, Any] = {"from_host": source_id, "to_host": dest_id, "reason": reason}
        rule: dict[str, Any] = {"from": source_id, "to": dest_id, "action": "allow"}
        if port_proto:
            port, protocol = port_proto
            connection.update({"port": port, "protocol": protocol})
            rule["port"] = port
        else:
            notes.append(f"Connection {source_id} to {dest_id} has no known destination port and was not allowed.")
            return
        identity = (connection["from_host"], connection["to_host"], connection["port"], connection["protocol"])
        if any((item.get("from_host"), item.get("to_host"), item.get("port"), item.get("protocol")) == identity for item in connections):
            return
        connections.append(connection)
        rules.append(rule)

    # Permit the lab attacker to reach only mapped target service ports.
    if attacker_id:
        targeted_refs = {_host_id(action.get("target_host_ref")) for action in ir.get("actions", []) if action.get("target_host_ref")}
        exposed_targets = {hid for hid in target_ids if _is_exposed(hosts_by_id[hid], evidence_by_id)}
        reachable_targets = [hid for hid in exposed_targets if not targeted_refs or hid in targeted_refs]
        for hid in reachable_targets:
            related_actions = [action for action in ir.get("actions", [])
                               if not action.get("target_host_ref") or _host_id(action.get("target_host_ref")) == hid]
            action_label = ", ".join(str(action.get("id")) for action in related_actions) or "scenario service dependency"
            required_services = _required_services(assigned.get(hid, []), related_actions)
            if assigned.get(hid) and not required_services:
                notes.append(f"Actions for host {hid} do not identify one of its multiple services; no inbound service port was opened.")
            for service in required_services:
                port_proto = _port_for(service)
                if port_proto:
                    add_connection(attacker_id, hid, port_proto,
                                   f"Scenario action(s) {action_label} require access to {service.get('name')}.")

    # An action the source (or the user) states is launched from one host against another
    # needs that path. This is a stated fact about one step, not an inference from ordering.
    for action in ir.get("actions", []):
        origin, destination = action.get("source_host_ref"), action.get("target_host_ref")
        if not origin or not destination:
            continue
        if action.get("epistemic_status") != "supported" and action.get("source") != "user":
            continue
        source_id, dest_id = _host_id(origin), _host_id(destination)
        if source_id == dest_id or source_id not in hosts_by_id or dest_id not in hosts_by_id:
            continue
        stated_services = _required_services(assigned.get(dest_id, []), [action])
        ports = [entry for entry in (_port_for(service) for service in stated_services) if entry]
        if not ports:
            notes.append(f"Action {action.get('id')} is stated to run from {source_id} against {dest_id}, but no "
                         "destination service port is identified; the path stays denied.")
        for port_proto in ports:
            add_connection(source_id, dest_id, port_proto,
                           f"Action {action.get('id')} is stated to run from {source_id} against {dest_id}.")

    # Only explicit, confirmed dependency edges may add host-to-host paths. Temporal order alone never opens a connection.
    for relation in ir.get("relations", []):
        if relation.get("kind") != "dependency" or relation.get("confirmed", False) is not True:
            continue
        first = action_by_id.get(relation.get("from_action"), {})
        second = action_by_id.get(relation.get("to_action"), {})
        source_id = _host_id(first.get("target_host_ref")) if first.get("target_host_ref") else None
        dest_id = _host_id(second.get("target_host_ref")) if second.get("target_host_ref") else None
        if not source_id or not dest_id or source_id == dest_id:
            continue
        rationale = relation.get("rationale") or f"{first.get('id')} -> {second.get('id')}"
        reason = f"Confirmed dependency {relation.get('id')}: {rationale}"
        destination_services = _required_services(assigned.get(dest_id, []), [second])
        ports = [_port_for(service) for service in destination_services]
        ports = [entry for entry in ports if entry]
        if ports:
            for port_proto in ports:
                add_connection(source_id, dest_id, port_proto, reason)
        else:
            # An ambiguous destination service or missing port remains denied.
            notes.append(f"Confirmed dependency {relation.get('id')} has no uniquely identified destination service port; default deny remains in effect.")

    network_plan = [{"id": "scenario-internal", "segment": "scenario", "internal": True}]
    if any("external" in host["networks"] for host in environment_hosts):
        network_plan.append({"id": "external", "segment": "external", "internal": False})

    verify_blocked = _segmentation_expectations(environment_hosts, connections)

    plan: dict[str, Any] = {
        "hosts": environment_hosts,
        "networks": network_plan,
        "connections": connections,
        "access_rules": rules,
        "approval": {"approved": False},
    }
    ir_version = ir.get("ir_version")
    if isinstance(ir_version, int) and not isinstance(ir_version, bool) and ir_version >= 1:
        plan["based_on_ir_version"] = ir_version
    if verify_blocked:
        plan["verify_blocked"] = verify_blocked
    if notes:
        plan["notes"] = list(dict.fromkeys(notes))

    environment_errors = iter_errors("environment-plan", plan)
    if environment_errors:
        raise ValueError(f"Generated environment_plan failed validation: {environment_errors}")
    return plan


# --------------------------------------------------------------------------- composition
# The extractor and build_environment_plan stay faithful to the source. The pass below adds
# the supporting infrastructure a deployable application target implies. Everything it adds
# is tagged COMPOSED: a third tier beside supported/inferred, never an extracted fact.
COMPOSED = "composed"
COMPOSING_MODES = frozenset({"training", "kali-lab"})
PLAN_MODES = COMPOSING_MODES | {"analysis"}

_APP_SOFTWARE = frozenset({"nginx", "httpd", "tomcat", "wordpress", "struts2", "solr"})
_DATABASE_SOFTWARE = frozenset({"postgres", "mysql", "mariadb"})
_PII_RE = re.compile(
    r"\bPII\b|\bpersonally[- ]identifiable\b|\bpersonal (?:data|information|details|records?)\b|"
    r"\bsocial security numbers?\b|\bSSNs?\b|"
    r"\b(?:customer|consumer|patient|medical|health|citizen|employee|member) (?:data|records?|information)\b|"
    r"\b(?:credit|payment) card (?:data|numbers?|information)\b|個資|個人資料|身[分份]證(?:字號|號碼)|客戶資料|病歷", re.IGNORECASE)
_AUTH_RE = re.compile(
    r"\b(?:login|log-in|sign-in) (?:page|portal|form|service)\b|\bsingle sign-on\b|\bSSO\b|"
    r"\bauthentication (?:service|portal|system|bypass|form)\b|\b(?:user|customer|member) accounts?\b|"
    r"登入(?:頁|入口|系統|服務)|會員系統|身[分份]驗證", re.IGNORECASE)
_NEGATED_BEFORE_RE = re.compile(r"\b(?:no|not|never|without|neither|nor)\b|n't\b|沒有|並未|未曾|無", re.IGNORECASE)
_NEGATED_AFTER_RE = re.compile(r"^[^,;，；]{0,40}?\b(?:not|never)\b|^[^,;，；]{0,20}(?:並未|未被|沒有)", re.IGNORECASE)
_IDENTITY_ROLE_RE = re.compile(r"active directory|domain controller|\bldap\b|\bidentity\b|網域控制", re.IGNORECASE)
_DATA_STORE_RE = re.compile(r"\bdatabases?\b|\bdb\b|\bdata store\b|資料庫", re.IGNORECASE)
_EXFIL_TECHNIQUES = ("T1041", "T1048", "T1567", "T1020", "T1213", "T1005")
_EXFIL_TACTICS = frozenset({"exfiltration", "ta0010", "collection", "ta0009"})


def _states(pattern: re.Pattern[str], text: str) -> str | None:
    """The first term the text affirms; a term its own clause negates does not count."""
    for clause in _source_clauses(text):
        for match in pattern.finditer(clause):
            if (_NEGATED_BEFORE_RE.search(clause[max(0, match.start() - 40):match.start()])
                    or _NEGATED_AFTER_RE.search(clause[match.end():])):
                continue
            return match.group(0)
    return None


def _item_text(item: dict[str, Any]) -> str:
    return "\n".join(str(item[key]) for key in ("name", "role", "description") if item.get(key))


def _usable(items: Any) -> list[dict[str, Any]]:
    return [item for item in items or [] if isinstance(item, dict)
            and (item.get("source") == "user" or item.get("epistemic_status") not in {"absent", "insufficient"})]


def _verified_refs(ir: dict[str, Any], item: dict[str, Any]) -> list[str]:
    verified = {str(entry.get("id")) for entry in ir.get("evidence", []) or []
                if isinstance(entry, dict) and entry.get("quote_verified") is True}
    return [str(ref) for ref in item.get("evidence_refs", []) or [] if str(ref) in verified]


def _first_signal(ir: dict[str, Any], pattern: re.Pattern[str], items: list[dict[str, Any]]) -> tuple[str, list[str]] | None:
    """The first affirmed term and its evidence; an item with neither evidence nor a user behind it is ignored."""
    for item in items:
        refs = _verified_refs(ir, item)
        term = _states(pattern, _item_text(item)) if refs or item.get("source") == "user" else None
        if term:
            return term, refs
    return None


def _pii_signal(ir: dict[str, Any]) -> tuple[str, list[str]] | None:
    """The source wording that says personal data is involved, with its evidence, or None."""
    items = [item for key in ("actions", "hosts", "services", "assets") for item in _usable(ir.get(key))]
    items += [{"name": item.get("quote"), "evidence_refs": [item.get("id")]} for item in ir.get("evidence", []) or []
              if isinstance(item, dict)]
    items += [{"name": item.get("text"), "source": "user"} for item in ir.get("supplements", []) or []
              if isinstance(item, dict) and item.get("source") == "user" and not item.get("superseded")]
    return _first_signal(ir, _PII_RE, items)


def _application_evidence(ir: dict[str, Any], host: dict[str, Any]) -> tuple[str, list[str]] | None:
    """The source service that puts this image on this host, with its evidence.

    None when nothing verified and no user decision stands behind it: software that is only
    guessed to be on a host must not pull in further infrastructure. A service the analysis
    itself recorded may rest on its host's evidence; a planner guess needs its own.
    """
    records = [item for item in ir.get("hosts", []) or [] if _host_id(item.get("id")) == host["id"]]
    refs_by_host = {service_id for item in records for service_id in item.get("service_refs", []) or []}
    for service in ir.get("services", []) or []:
        if (service.get("catalogue_component") != host.get("image_hint")
                or not (service.get("id") in refs_by_host or _host_id(service.get("host_ref")) == host["id"])):
            continue
        refs = _verified_refs(ir, service)
        if service.get("source") != "program":
            refs = list(dict.fromkeys([*refs, *(ref for item in records for ref in _verified_refs(ir, item))]))
        if refs or service.get("source") == "user" or "user" in (service.get("field_sources") or {}).values():
            return str(service.get("id")), refs
    return None


def _auth_signal(ir: dict[str, Any], host_id: str) -> tuple[str, list[str]] | None:
    """Wording tied to this one application that says it has its own accounts or login."""
    items = [host for host in _usable(ir.get("hosts")) if _host_id(host.get("id")) == host_id]
    for key, ref in (("services", "host_ref"), ("actions", "target_host_ref")):
        items += [item for item in _usable(ir.get(key)) if item.get(ref) and _host_id(item[ref]) == host_id]
    return _first_signal(ir, _AUTH_RE, items)


def _deployed_software(host: dict[str, Any]) -> str | None:
    if host.get("deployable") is False or host.get("component_mode") != "real" or host.get("runtime") == "vm":
        return None
    return (component_by_id(host.get("image_hint")) or {}).get("software")


def _path_between(connections: list[dict[str, Any]], sources: list[str], goal: str) -> list[str]:
    """Shortest host path over the plan's allowed connections; empty when there is none."""
    queue, seen = [[source] for source in sources], set(sources)
    while queue:
        path = queue.pop(0)
        if path[-1] == goal:
            return path
        for connection in connections:
            following = connection["to_host"]
            if connection["from_host"] == path[-1] and following not in seen:
                seen.add(following)
                queue.append([*path, following])
    return []


def compose_environment_plan(ir: dict[str, Any], base_plan: dict[str, Any], *, mode: str = "training") -> dict[str, Any]:
    """Add the internal infrastructure implied by the plan's deployable application target.

    Strictly additive: hosts, services and connections from ``base_plan`` are not altered
    (an internal database it already deploys may gain a labelled synthetic ``seed_data``).
    Composed hosts sit only on the internal network, so they get no host port and no egress.
    ``mode="analysis"`` returns the faithful plan unchanged.
    """
    if mode not in PLAN_MODES:
        raise ValueError(f"unknown plan mode {mode!r}; expected one of {sorted(PLAN_MODES)}")
    plan = copy.deepcopy(base_plan)
    if mode not in COMPOSING_MODES:
        return plan

    hosts, connections = plan["hosts"], plan.setdefault("connections", [])
    rules = plan.setdefault("access_rules", [{"from": "*", "to": "*", "action": "deny"}])
    notes: list[str] = []
    composed_ids: list[str] = []
    pii = _pii_signal(ir)

    apps = [host for host in hosts if _deployed_software(host) in _APP_SOFTWARE and host.get("services")
            and _application_evidence(ir, host)]
    primary = next((host for host in apps if "external" in host.get("networks", [])), apps[0] if apps else None)
    if primary is None:
        if pii:
            plan.setdefault("notes", []).append(
                "Personal data is involved, but no application target can be deployed from verified evidence, so no "
                "supporting infrastructure was composed. Supply a deployable service for the application first.")
        return _with_flag_objective(plan, None)
    app_service, app_refs = _application_evidence(ir, primary) or ("", [])

    def add_host(name: str, role: str, component_id: str, rationale: str, signal_refs: list[str] = (),
                 **extra: Any) -> dict[str, Any]:
        taken = {host["id"] for host in hosts} | {_host_id(host.get("id")) for host in ir.get("hosts", []) or []}
        host_id, serial = name, 2
        while host_id in taken:
            host_id, serial = f"{name}_{serial}", serial + 1
        component = component_by_id(component_id) or {}
        port = component["default_ports"][0]
        host = {"id": host_id, "role": role, "networks": ["scenario-internal"], "image_hint": component_id,
                "runtime": "container", "component_mode": "real", "epistemic_status": COMPOSED, "rationale": rationale,
                # What the composition rests on. Not evidence that this host existed.
                "implied_by": {"host": primary["id"], "service": app_service,
                               "evidence_refs": list(dict.fromkeys([*app_refs, *signal_refs]))},
                "services": [{"name": component["name"], "port": int(port["port"]),
                              "protocol": str(port.get("protocol", "tcp")), "epistemic_status": COMPOSED,
                              "rationale": rationale}], **extra}
        hosts.append(host)
        composed_ids.append(host_id)
        notes.append(f"Composed host {host_id} ({component['name']}) is lab scaffolding, not a fact from the source: {rationale}")
        return host

    def connect(source: dict[str, Any], dest: dict[str, Any], rationale: str) -> None:
        port = dest["services"][0]["port"]
        if any(c["from_host"] == source["id"] and c["to_host"] == dest["id"] and c.get("port") == port for c in connections):
            return
        if dest["id"] not in composed_ids and _dependency_awaits_user(ir, source["id"], dest["id"]):
            notes.append(f"No path from {source['id']} to {dest['id']} was composed: the source's dependency between "
                         "them still needs confirmation.")
            return
        connections.append({"from_host": source["id"], "to_host": dest["id"], "port": port, "protocol": "tcp",
                            "reason": f"Composed: {rationale}", "epistemic_status": COMPOSED, "rationale": rationale})
        rules.append({"from": source["id"], "to": dest["id"], "port": port, "action": "allow",
                      "epistemic_status": COMPOSED})

    def internal_databases(software: Any) -> list[dict[str, Any]]:
        return [host for host in hosts if host is not primary and _deployed_software(host) in software
                and "external" not in host.get("networks", []) and host.get("services")
                and set(host.get("networks", [])) & set(primary["networks"])]

    # 1. A backing service without which the application image cannot work at all.
    wired: list[dict[str, Any]] = []
    for rule in (component_by_id(primary.get("image_hint")) or {}).get("wiring", []):
        if not rule.get("required"):
            continue
        backing = next(iter(internal_databases(set(rule["software"]))), None)
        rationale = f"{primary['id']} runs software that cannot work without a {' or '.join(rule['software'])} database."
        if backing is None:
            backing = add_host("composed_app_db", "internal application database", f"oss-{rule['software'][0]}", rationale)
        connect(primary, backing, rationale)
        wired.append(backing)

    # 2. Personal data has to live somewhere: an internal database the application uses.
    if pii:
        pii_term, pii_refs = pii
        rationale = f"the source says personal data is involved ({pii_term!r}), so {primary['id']} needs a store that holds it."
        existing = internal_databases(_DATABASE_SOFTWARE)
        store = next((host for host in wired if host in existing), existing[0] if existing else None)
        if store is None:
            described = [host["id"] for host in hosts if host.get("deployable") is False
                         and any(_DATA_STORE_RE.search(text) or _PII_RE.search(text)
                                 for text in [str(host.get("role", "")), *(str(s.get("name")) for s in host.get("services", []))])]
            extra = {"stands_in_for": described} if described else {}
            store = add_host("composed_pii_db", "internal database containing synthetic PII", "oss-postgres", rationale, pii_refs, **extra)
        connect(primary, store, rationale)
        store["seed_data"] = {"dataset": PII_DATASET, "synthetic": True, "epistemic_status": COMPOSED,
                              "rationale": "Invented records so that the objective has data to reach; no real person is described."}
        notes.append(f"Host {store['id']} is seeded with synthetic personal data only ({PII_DATASET}).")

        attackers = [host["id"] for host in hosts if _is_attacker(host)]
        path = _path_between(connections, attackers, store["id"])
        related = [str(action["id"]) for action in _usable(ir.get("actions")) if action.get("id") and (
            str(action.get("attack_technique") or action.get("technique_id") or "").upper().startswith(_EXFIL_TECHNIQUES)
            or str(action.get("attack_tactic") or action.get("tactic_id") or "").casefold() in _EXFIL_TACTICS
            or _states(_PII_RE, _item_text(action)))]
        plan["objectives"] = [{
            "id": "composed-exfil-pii", "kind": "exfiltration", "target_host": store["id"],
            "target_port": store["services"][0]["port"], "target_data": SEED_TABLES[PII_DATASET],
            "description": f"Reach {store['id']} through {primary['id']} and read the synthetic personal data.",
            "path": path, "reachable": bool(path), "related_actions": related,
            "epistemic_status": COMPOSED, "rationale": rationale}]
        if not path:
            notes.append(f"The exfiltration objective is not reachable: no allowed path leads from an attacker host to {store['id']}.")

    # 3. An application with its own accounts keeps them in an internal store.
    auth = _auth_signal(ir, primary["id"])
    known = [f"{host.get('name', '')} {host.get('role', '')}" for host in ir.get("hosts", []) or [] if isinstance(host, dict)]
    if auth and not wired and not any(_IDENTITY_ROLE_RE.search(text) for text in known):
        rationale = f"the source describes accounts or a login on {primary['id']} ({auth[0]!r}), so it needs an account store."
        accounts = add_host("composed_identity_db", "internal account store", "oss-postgres", rationale, auth[1],
                            seed_data={"dataset": IDENTITY_DATASET, "synthetic": True, "epistemic_status": COMPOSED,
                                       "rationale": "Invented accounts without credentials."})
        connect(primary, accounts, rationale)

    blocked = [{**entry, "epistemic_status": COMPOSED} for entry in _segmentation_expectations(hosts, connections)
               if entry["to_host"] in composed_ids]
    if blocked:
        plan["verify_blocked"] = [*plan.get("verify_blocked", []), *blocked]
    if notes:
        plan["notes"] = list(dict.fromkeys([*plan.get("notes", []), *notes]))
    return _with_flag_objective(plan, pii[1] if pii else None)


def _with_flag_objective(plan: dict[str, Any], pii_refs: list[str] | None) -> dict[str, Any]:
    """Every teaching plan names its one scoring objective and where its flag goes, before approval."""
    add_flag_objective(plan, pii_refs=pii_refs)
    errors = iter_errors("environment-plan", plan)
    if errors:
        raise ValueError(f"Composed environment_plan failed validation: {errors}")
    return plan


def _dependency_awaits_user(ir: dict[str, Any], source_id: str, dest_id: str) -> bool:
    """True when the IR has an unconfirmed dependency between two hosts: the user decides that path."""
    targets = {action.get("id"): _host_id(action["target_host_ref"]) for action in ir.get("actions", []) or []
               if action.get("target_host_ref")}
    return any(relation.get("kind") == "dependency" and relation.get("confirmed", False) is not True
               and targets.get(relation.get("from_action")) == source_id
               and targets.get(relation.get("to_action")) == dest_id
               for relation in ir.get("relations", []) or [])


def attach_environment_plan(ir: dict[str, Any], *, mode: str = "training") -> dict[str, Any]:
    """Attach the plan. Training and kali-lab scenarios are completed; analysis stays source-only."""
    result = copy.deepcopy(ir)
    plan = compose_environment_plan(result, build_environment_plan(result), mode=mode)
    result["environment_plan"] = plan
    errors = iter_errors("scenario-ir", result)
    if errors:
        raise ValueError(f"Scenario IR with environment_plan failed validation: {errors}")
    return result
