"""Conservative per-action fidelity classification for scenario planning."""
from __future__ import annotations

import re
from typing import Any

_WINDOWS = re.compile(r"\b(windows|iis|internet information services|active directory|\bad\b|gpo|group policy|winrm|registry)\b", re.I)
_AD = re.compile(r"\b(active directory|\bad ds\b|domain controller|kerberos|gpo|group policy|domain join)\b", re.I)
_HORIZON = re.compile(r"\b(vmware horizon|horizon (?:connection|agent|desktop|pool))\b", re.I)
_LOG4J = re.compile(r"\b(log4j|log4shell|cve-2021-44228)\b", re.I)
_VERSION = re.compile(r"\b(?:windows server|windows|log4j|horizon)\s*(?:version\s*)?([0-9]+(?:\.[0-9A-Za-z_-]+){0,3})\b", re.I)

_EXPLOIT_TECHNIQUES = ("T1190", "T1203", "T1210", "T1068", "T1212", "T1211")
_EXPLOIT_WORDS = re.compile(r"\b(?:exploit\w*|vulnerab\w*|zero-day|injection)\b", re.I)
# Wording that marks a step as attack behaviour (used only to REFUSE "reproducible" for Windows steps).
_ATTACK_WORDS = re.compile(
    r"cve-\d{4}-\d+|\b(?:rce|dump\w*|credential\w*|password\w*|hash\w*|lsass|privilege\w*|escalat\w*|lateral\w*|"
    r"persist\w*|payload\w*|shell\w*|inject\w*|bypass\w*|exfiltrat\w*|ransom\w*|malware|backdoor\w*|"
    r"brute\w*|phish\w*|attack\w*|compromis\w*|execut\w*)\b|漏洞|利用|權限|攻擊|竊取|橫向|提權|入侵|執行|後門|惡意", re.I)
# The only Windows behaviour the validator maps to a check: OS readiness and identity.
_WIN_READINESS = re.compile(
    r"\b(?:os|operating system|windows(?: server)?) (?:version|release|build|readiness)\b|\bhostname\b|"
    r"\bcomputer name\b|\bguest agent\b|\bboot(?:s|ed|ing)?\b|作業系統版本|系統版本|主機名稱|開機", re.I)


# Every word a pure readiness/identity step may contain. A step is "reproducible" only if ALL of its wording is
# in this vocabulary: one unknown word (disable, stop, defender, service, ...) makes the whole step needs_vm.
_READINESS_WORDS = frozenset("""
    read reads check checks confirm confirms verify verifies get gets query queries show shows report reports
    record records the a an of on and to in is its that from for via with then
    windows server 2019 vm host machine target guest agent answer answers responds respond ready readiness
    os operating system version release build hostname computer name boot boots booted booting
""".split())
_READINESS_PHRASES_ZH = ("作業系統版本", "系統版本", "主機名稱", "作業系統", "伺服器", "確認", "檢查", "讀取", "查看",
                         "回報", "開機", "完成", "主機", "版本", "名稱", "的", "與", "和", "及", "並")


def _attack_markers(action: dict[str, Any]) -> list[str]:
    """Every ATT&CK technique/tactic label an action carries, whatever field holds it.

    The contract allows attack_technique / attack_tactic and technique_id / tactic_id; list and plural forms
    are treated the same. Any field whose name mentions a technique or tactic counts, so a new alias cannot
    slip a labelled attack step past the readiness rule."""
    def values(value: Any) -> list[str]:
        if isinstance(value, dict):
            return [item for inner in value.values() for item in values(inner)]
        if isinstance(value, (list, tuple, set)):
            return [item for inner in value for item in values(inner)]
        text = "" if value is None or isinstance(value, bool) else str(value).strip()
        return [text] if text else []

    return [item for key, value in action.items()
            if "technique" in str(key).casefold() or "tactic" in str(key).casefold()
            for item in values(value)]


def _only_windows_readiness(described: str) -> bool:
    """True only when the step names an OS readiness/identity check and contains nothing else."""
    if not _WIN_READINESS.search(described):
        return False
    rest = described.casefold()
    for phrase in _READINESS_PHRASES_ZH:
        rest = rest.replace(phrase, " ")
    words = re.findall(r"[a-z0-9]+", rest)
    leftover = re.sub(r"[a-z0-9\s.,;:!?()\-_/'\"，。、；：（）「」]+", "", rest)
    return not leftover and all(word in _READINESS_WORDS for word in words)


def _all_text(action: dict[str, Any]) -> str:
    return " ".join(str(action.get(key, "")) for key in ("name", "description", "attack_technique", "attack_tactic"))

def classify_action(action: dict[str, Any], ir: dict[str, Any]) -> tuple[str, str]:
    """Return (reproducibility, reason) without claiming an attack was executed."""
    text = _all_text(action)
    versions = _VERSION.findall(text)
    hosts = {str(h.get("id")): h for h in ir.get("hosts", []) if isinstance(h, dict)}
    target = hosts.get(str(action.get("target_host_ref")), {})
    context = " ".join(str(target.get(k, "")) for k in ("os", "os_version", "name", "role"))
    _ref_ids = {str(r) for r in (target.get("service_refs") or [])}
    services = [s for s in ir.get("services", []) if isinstance(s, dict)
                and (not action.get("target_host_ref")
                     or s.get("host_ref") == action.get("target_host_ref")
                     or str(s.get("id")) in _ref_ids)]
    service_text = " ".join(" ".join(str(s.get(k, "")) for k in ("name", "version", "catalogue_component")) for s in services)
    combined = " ".join((text, context, service_text))

    if _HORIZON.search(combined):
        return "not_reproducible", "Catalogue has no Horizon/vSphere backend; ordinary VMs cannot substitute. Supply Horizon/vSphere versions, licensed test platform and connector details."
    if _AD.search(combined):
        if not re.search(r"\b(?:20\d\d|201[2-9]|202[0-9])\b", combined):
            return "needs_vm", "Requires an isolated, versioned Windows AD DC/member fixture; OS/AD versions and topology are missing. No version is assumed."
        return "needs_vm", "Requires an isolated Windows AD DC/member VM fixture and native health checks; this deployment environment has no VM backend/image configured."
    if _LOG4J.search(combined):
        if not versions or not re.search(r"\b(?:log4j\s*(?:2\.)?\d|2\.[0-9]+\.[0-9]+)\b", combined, re.I):
            return "not_reproducible", "No application fixture or explicit Log4j/JVM version is identified. Supply app, Log4j and JVM versions, configuration, and harmless validation step."
        return "needs_vm", "A pinned isolated vulnerable application fixture and harmless validator are not present in the catalogue/runtime."
    if _WINDOWS.search(combined):
        from app.planner.catalogue import component_by_id as _component_by_id

        def deployable_windows(service: dict[str, Any]) -> bool:
            component = _component_by_id(service.get("catalogue_component")) or {}
            return (component.get("runtime") == "vm" and component.get("os_family") == "windows"
                    and component.get("deployable") is True and bool(component.get("template_vmid"))
                    and service.get("lab_enabled") is not False and service.get("placement") != "conflict")

        win_vm = any(deployable_windows(service) for service in services)
        # Positive list only. The one thing the validator can check on the Windows VM is OS readiness and
        # identity (boot, guest agent, OS version, hostname). Anything that is an attack step - it carries an
        # ATT&CK technique or tactic, or attack wording - is never "reproducible" because a VM exists.
        described = " ".join(str(action.get(key) or "") for key in ("name", "description"))
        attack_step = bool(_attack_markers(action)
                           or _EXPLOIT_WORDS.search(described) or _ATTACK_WORDS.search(described))
        if win_vm and not attack_step and _only_windows_readiness(described):
            return "reproducible", ("A deployable Windows Server VM (isolated Proxmox template clone with the "
                                    "guest agent) lets a read-only OS readiness/identity check run for this "
                                    "step. This verifies OS-level Windows behavior only, not any exploit, "
                                    "Active Directory, Horizon, or vulnerability step.")
        if win_vm:
            return "needs_vm", ("A Windows Server VM can be deployed, but only its OS readiness and identity are "
                                "checked. This step is attack behaviour (or is not a readiness check) and has no "
                                "harmless validated fixture on Windows, so it is not reproduced.")
        if not versions and not target.get("os_version"):
            return "needs_vm", ("Requires Windows VM; the Windows release is not stated. Only Windows Server 2019 is "
                                "available in this lab; supply the release - no version is assumed.")
        return "needs_vm", ("Requires a Windows VM that this lab does not provide: only Windows Server 2019 is "
                            "available here, and it is not used in place of another Windows release.")

    # A deployable image makes the environment buildable. It makes an action reproducible only
    # when the action is about that software: using it, or exploiting a weakness it carries.
    from app.planner.catalogue import component_by_id
    # What the step says, including the verified source wording it cites: a report often names
    # the product in one sentence and describes its exploitation in the next.
    verified = {str(e.get("id")): str(e.get("quote") or "") for e in ir.get("evidence", []) or []
                if isinstance(e, dict) and e.get("quote_verified") is True}
    lowered = " ".join([text, *(verified.get(str(ref), "") for ref in action.get("evidence_refs", []) or [])]).casefold()
    exploiting = (str(action.get("attack_technique") or "").upper().startswith(_EXPLOIT_TECHNIQUES)
                  or bool(_EXPLOIT_WORDS.search(lowered)))
    weak_spots = [s for s in services if s.get("lab_enabled") is not False and s.get("placement") != "conflict"
                  and (s.get("cve") or (component_by_id(s.get("catalogue_component")) or {}).get("vulnerable"))]

    def concerns(service: dict[str, Any], component: dict[str, Any]) -> bool:
        labels = [str(service.get("name") or ""), str(service.get("matched_text") or ""), *component.get("aliases", [])]
        if any(label and re.search(rf"(?<![a-z0-9]){re.escape(label.casefold())}(?![a-z0-9])", lowered) for label in labels):
            return True
        cves = [*component.get("cves", []), *service.get("cve", [])]
        if any(str(cve).casefold() in lowered for cve in cves):
            return True
        # An exploitation step against a host whose only vulnerable service is this one.
        return exploiting and len(weak_spots) == 1 and weak_spots[0] is service

    disabled = [s for s in services if s.get("lab_enabled") is False and concerns(s, component_by_id(s.get("catalogue_component")) or {})]
    if disabled:
        return "not_reproducible", f"{disabled[0].get('name')} is not enabled in the lab by the user's choice; this step is not reproduced."

    buildable: list[str] = []
    for service in services:
        component_id = service.get("catalogue_component")
        component = component_by_id(component_id)
        if not component or service.get("placement") == "conflict" or service.get("lab_enabled") is False:
            continue
        if not concerns(service, component):
            if component.get("runtime") == "container":
                buildable.append(str(component.get("name", component_id)))
            continue
        if service.get("is_substitute"):
            return "substitute_only", f"Uses {component.get('name', component_id)} as a substitute; only limited service/protocol behavior is represented."
        if component.get("runtime") == "container" and (service.get("version") or component.get("digest")):
            basis = service.get("version_basis")
            caveat = (" The deployed release is assumed, not stated by the source." if basis == "assumed" else
                      " The deployed release differs from the one the source states." if basis == "substituted" else
                      " The deployed release was chosen by the user." if basis == "user_supplied" else "")
            return "reproducible", (f"Pinned catalogue component {component_id} provides the software this step acts on, "
                                    f"so a step-specific check can be run against it; this does not mean the step was executed.{caveat}")
    if target and not [s for s in services if s.get("catalogue_component") and s.get("lab_enabled") is not False]:
        return "not_reproducible", ("The target host has no deployable service, so it is left out of deployment; "
                                    "this step is not reproduced until a service or substitute is supplied for that host.")
    if buildable:
        return "not_reproducible", (f"The environment can be built ({', '.join(dict.fromkeys(buildable))}), but this step is not about that "
                                    "software and has no step-specific reproduction or validation; it remains untested.")
    if services:
        return "not_reproducible", "No pinned catalogue component and safe step-specific validation mapping is available. Supply the exact component/version and expected harmless evidence."
    return "not_reproducible", "Catalogue has no exact component/version and safe validation mapping for this action; provide the target software, version, and expected evidence."

def annotate_reproducibility(ir: dict[str, Any]) -> dict[str, Any]:
    actions = ir.get("actions", [])
    order = {"reproducible": 0, "substitute_only": 1, "needs_vm": 2, "not_reproducible": 3}
    for action in actions:
        status, reason = classify_action(action, ir)
        action["reproducibility"] = status
        action["reproducibility_reason"] = reason
    required = [action.get("reproducibility") for action in actions if action.get("required", True)]
    ir["fidelity"] = max(required, key=lambda value: order.get(value, 3)) if required else "not_reproducible"
    return ir
