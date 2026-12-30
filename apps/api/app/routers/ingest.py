"""CTI analysis and user supplementation endpoints (modules 1 and 2)."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

from cr_contracts import iter_errors
from app.auth import STAFF_ONLY
from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app import config, progress, store
from app.cti import web_lookup
from app.cti.answers import AUTOMATIC, MACHINE, WEB, retract_machine_answer, set_field_origin, snapshot
from app.cti.analysis import AnalysisError, analyze_source
from app.cti.missing import refresh_missing_items
from app.cti.parser import SourceParseError, parse_source

# Upload cap for the extract endpoint. Big enough for a long advisory PDF, small
# enough that a stray upload cannot exhaust memory.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024


# Instructor only: these routes read and write the source report and its quotes.
router = APIRouter(prefix="/api/ingest", tags=["ingest"], dependencies=STAFF_ONLY)


class AnalyzeRequest(BaseModel):
    input_kind: Literal["text", "markdown", "stix2.1"]
    content: str
    method: Literal["single_pass", "staged", "staged_review"] = "single_pass"
    name: str | None = None
    # Token from /extract for an uploaded PDF; binds the original file to the new scenario.
    upload_token: str | None = None
    # A word the caller makes up, to read the stages of this analysis with GET /analyze/progress/{id}.
    progress_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")


class SupplementRequest(BaseModel):
    text: str = Field(min_length=1)
    # Target is optional: a supplement may resolve a specific missing item or be a free-form note.
    # Accept both field names the frontend may send.
    missing_item_id: str | None = None
    targets_missing_item: str | None = None
    # Allowed resolution statuses when a target is given.
    status: str | None = None
    host_id: str | None = None
    service_id: str | None = None
    field: str | None = None
    value: str | int | None = None
    # Where the answer comes from: a person, the one-click fill (a guess, shown as one), or a value a
    # web lookup found. For "web" the text must be a value this server found; its citations are used.
    origin: Literal["user", "machine", "web"] = "user"
    # The one-click fill sets this, so it can never replace an answer given in the meantime.
    only_if_open: bool = False

    def target_id(self) -> str | None:
        return self.missing_item_id or self.targets_missing_item


_ANALYSIS_STAGES = {"single_pass": ["analyze"], "staged": ["extract", "synthesis"],
                    "staged_review": ["extract", "synthesis", "review"]}


def _progress_key(progress_id: str) -> str:
    """The record key of one analysis. An id that cannot be recorded is refused, never dropped."""
    key = f"analysis:{progress_id}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", progress_id) or not progress.valid_key(key):
        raise HTTPException(status_code=422, detail="progress_id must be 8 to 64 letters, digits, '_' or '-'")
    return key


@router.get("/analyze/progress/{progress_id}")
def analyze_progress(progress_id: str):
    """The stages an analysis reached, by the id the caller gave it. Fixed words only."""
    return progress.read(_progress_key(progress_id))


@router.post("/analyze")
def analyze(request: AnalyzeRequest):
    key = _progress_key(request.progress_id) if request.progress_id else None
    with progress.track(key, ["parse", *_ANALYSIS_STAGES[request.method], "context", "build", "check", "store"]):
        return _analyze(request)


def _analyze(request: AnalyzeRequest):
    progress.stage("parse")
    try:
        units, parsed_source = parse_source(request.input_kind, request.content)
    except SourceParseError as exc:
        progress.fail("source_unreadable")
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    scenario_name = (request.name or "").strip() or "Untitled scenario"
    try:
        ir = analyze_source(
            input_kind=request.input_kind,
            content=request.content,
            source_name=request.name,
            units=units,
            parsed_source=parsed_source,
            method=request.method,
            name=scenario_name,
        )
    except AnalysisError as exc:
        progress.fail("analysis_refused")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        # Preserve the LLM/budget exception so a caller can retry or diagnose it.
        progress.fail("model_call_failed")
        raise HTTPException(status_code=502, detail=f"CTI analysis failed: {type(exc).__name__}: {exc}") from exc

    progress.stage("check")
    ir["id"] = store.new_id()
    errors = iter_errors("scenario-ir", ir)
    if errors:
        progress.fail("result_not_valid")
        raise HTTPException(status_code=502, detail={"message": "Generated Scenario IR failed contract validation.", "errors": errors})
    progress.stage("store")
    saved = store.create(ir)
    saved_errors = iter_errors("scenario-ir", saved)
    if saved_errors:
        progress.fail("stored_result_not_valid")
        raise HTTPException(status_code=500, detail={"message": "Stored Scenario IR failed contract validation.", "errors": saved_errors})
    # Keep the original report verbatim so the Import page can show it back for review.
    store.set_source(saved["id"], request.input_kind, request.content, request.name)
    if request.upload_token:
        # Best effort: the analysis already succeeded, so a missing/expired upload
        # only means the scenario has no PDF to view.
        try:
            pending = store.pop_pending_file(request.upload_token)
            if pending is not None:
                store.set_source_file(saved["id"], pending["filename"], pending["content_type"], pending["data"])
        except Exception:
            pass
    return saved


def _extract_pdf_text(data: bytes) -> str:
    """Extract text from a PDF with poppler's pdftotext. Never executes the file."""
    if shutil.which("pdftotext") is None:
        raise HTTPException(status_code=501, detail="伺服器未安裝 pdftotext（poppler-utils），無法解析 PDF。請改貼上文字或上傳 .txt/.md。")
    with tempfile.TemporaryDirectory(prefix="cr-extract-") as tmp:
        src = Path(tmp) / "in.pdf"
        src.write_bytes(data)
        try:
            proc = subprocess.run(
                # Preserve Poppler's text flows and blocks so adjacent PDF columns
                # do not get interleaved, while retaining wrapped word punctuation.
                ["pdftotext", "-bbox-layout", str(src), "-"],
                capture_output=True, timeout=60, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(status_code=502, detail="PDF 解析逾時。") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace")[:300] or "pdftotext 解析失敗。"
        raise HTTPException(status_code=422, detail=f"無法解析這個 PDF：{detail}")

    try:
        document = ET.fromstring(proc.stdout)
    except ET.ParseError as exc:
        raise HTTPException(status_code=422, detail="無法解析這個 PDF：Poppler 回傳的版面文字無效。") from exc

    def local_name(element: ET.Element) -> str:
        return element.tag.rsplit("}", 1)[-1]

    def children(element: ET.Element, name: str) -> list[ET.Element]:
        return [child for child in element if local_name(child) == name]

    # -bbox-layout returns text in flows and blocks. Keep lines in each block
    # together, and separate flows so adjacent table columns stay in reading
    # order instead of being interleaved by their shared y positions.
    pages: list[str] = []
    for page in (element for element in document.iter() if local_name(element) == "page"):
        flows: list[str] = []
        for flow in children(page, "flow"):
            blocks: list[str] = []
            for block in children(flow, "block"):
                lines: list[str] = []
                for line in children(block, "line"):
                    words = ["".join(word.itertext()) for word in children(line, "word")]
                    if words:
                        lines.append(" ".join(words))
                if lines:
                    blocks.append(" ".join(lines))
            if blocks:
                flows.append("\n".join(blocks))
        if flows:
            pages.append("\n\n".join(flows))
    return "\n\n".join(pages)


@router.post("/extract")
async def extract(file: UploadFile = File(...)):
    """Extract readable text from an uploaded file (PDF via pdftotext; text/XML as-is).

    Returns the text for review on the Import page; it does NOT analyze anything.
    The caller reviews/edits the text, then submits it through POST /analyze as usual.
    For a PDF the original bytes are held as a pending upload and an `upload_token` is
    returned; passing it to /analyze binds the PDF to the scenario for the viewer.
    """
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="檔案是空的。")
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"檔案超過 {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB 上限。")

    name = (file.filename or "upload").rsplit("/", 1)[-1]
    lower = name.lower()
    is_pdf = lower.endswith(".pdf") or data[:5] == b"%PDF-"
    if is_pdf:
        content = _extract_pdf_text(data)
        input_kind = "text"
    else:
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=422, detail="這個檔案不是 PDF，也不是 UTF-8 文字，無法解析。") from exc
        input_kind = "stix2.1" if lower.endswith(".json") else "markdown" if lower.endswith((".md", ".markdown")) else "text"

    if not content.strip():
        raise HTTPException(status_code=422, detail="解析後沒有取得任何文字（PDF 可能是掃描影像，沒有文字層）。")
    result = {
        "input_kind": input_kind,
        "content": content,
        "source_name": name.rsplit(".", 1)[0],
        "filename": name,
        "chars": len(content),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if is_pdf:
        # Keeping the original is best effort; text extraction already succeeded.
        try:
            token = uuid.uuid4().hex
            store.set_pending_file(token, name, "application/pdf", data)
            result["upload_token"] = token
        except Exception:
            pass
    return result


_HOST_FIELDS = {"name", "role", "os", "os_version", "network_placement"}
_SERVICE_FIELDS = {"name", "version", "port", "os", "os_version", "configuration"}
# An answer that the lab will not run this service at all.
_NOT_ENABLED_RE = re.compile(
    r"不啟用|不要啟用|不部署|不開啟|停用|關閉|不重現|未重現|"
    r"\b(?:do\s+not|don'?t|will\s+not|won'?t|not)\s+(?:enable|deploy|run|start|reproduce)\b|\bdisabled?\b", re.IGNORECASE)
# A free-text answer longer than this is an explanation, not a field value.
_MAX_FIELD_VALUE_CHARS = 120
# Statements of not knowing, and hedged guesses. Neither is a value to build a lab from.
_UNKNOWN_ANSWER_RE = re.compile(
    r"不確定|不知道|不清楚|不曉得|未知|無法確認|無從得知|沒有資料|待確認|待查|"
    r"\b(?:unknown|not\s+sure|unsure|no\s+idea|don'?t\s+know|do\s+not\s+know|not\s+known|n/?a|tbd|tbc|unclear|"
    r"cannot\s+(?:confirm|tell)|can'?t\s+(?:confirm|tell))\b", re.IGNORECASE)
_NON_ANSWER_RE = re.compile(
    _UNKNOWN_ANSWER_RE.pattern + r"|可能|也許|或許|大概|應該是|好像|猜|[?？]|"
    r"\b(?:maybe|perhaps|probably|possibly|might\s+be|i\s+(?:think|guess)|not\s+certain)\b", re.IGNORECASE)


def _write_back(ir: dict, collection: str, entity_id: str, field: str, value, *, strict: bool,
                origin: str = "user", citations: list[dict] | None = None) -> tuple[bool, str]:
    """Write one user-supplied value into a host/service field, with per-field provenance.

    Only the supplied field becomes user-sourced: the record's own source and
    epistemic_status describe what the report said and are left as they were.
    ``strict`` raises HTTP errors (explicit structured request); otherwise a value that
    cannot be applied is reported back as a reason and the IR is left unchanged.
    """
    def fail(status: int, detail: str) -> tuple[bool, str]:
        if strict:
            raise HTTPException(status_code=status, detail=detail)
        return False, detail

    if collection not in {"hosts", "services"}:
        return fail(422, "Unsupported supplement target.")
    entity = next((item for item in ir.get(collection, []) if item.get("id") == entity_id), None)
    if entity is None:
        return fail(404, "Service not found." if collection == "services" else "Host not found.")
    if field not in (_SERVICE_FIELDS if collection == "services" else _HOST_FIELDS):
        return fail(422, "Unsupported service field." if collection == "services" else "Unsupported host field.")
    if isinstance(value, str):
        value = value.strip()
        if field == "configuration":
            # Free text by nature. What matters to planning is whether the service runs at all.
            entity["configuration"] = value
            entity.setdefault("field_sources", {})["configuration"] = "user"
            set_field_origin(entity, "configuration", origin, citations)
            if _NOT_ENABLED_RE.search(value):
                entity["lab_enabled"] = False
                entity["field_sources"]["lab_enabled"] = "user"
                set_field_origin(entity, "lab_enabled", origin, citations)
            else:
                entity.pop("lab_enabled", None)
                set_field_origin(entity, "lab_enabled", "user")
            return True, ""
        if not strict and (len(value) > _MAX_FIELD_VALUE_CHARS or "\n" in value):
            return False, "回答是一段說明而不是單一欄位值，已保留為補充文字，未寫入欄位。"
        if not strict and _NON_ANSWER_RE.search(value):
            return False, "回答表示不確定或未知，不是可用的欄位值，未寫入欄位。"
    if field == "port":
        try:
            value = int(value)
        except (TypeError, ValueError):
            return fail(422, "port must be an integer.")
        if not 1 <= value <= 65535:
            return fail(422, "port must be between 1 and 65535.")
    if field in {"os", "os_version"}:
        os_name = str(value if field == "os" else entity.get("os", "")).casefold()
        version = str(value if field == "os_version" else entity.get("os_version", "")).casefold()
        if ("windows" in os_name and any(token in version for token in ("alpine", "ubuntu", "debian", "linux"))) or (
            any(token in os_name for token in ("linux", "alpine", "ubuntu", "debian")) and "windows" in version
        ):
            return fail(422, "OS and OS version are inconsistent.")
    entity[field] = value
    entity.setdefault("field_sources", {})[field] = "user"
    set_field_origin(entity, field, origin, citations)
    return True, ""


def _write_answer(ir: dict, item: dict | None, where: dict, value, *, strict: bool, origin: str,
                  citations: list[dict] | None = None) -> tuple[bool, str]:
    """Write an answer into the field ``where`` names, and note on the item where it went."""
    collection, entity_id, field = str(where.get("collection")), str(where.get("id")), str(where.get("field"))
    entity = next((entry for entry in ir.get(collection, []) or [] if entry.get("id") == entity_id), None)
    before = snapshot(entity, (field, "lab_enabled") if field == "configuration" else (field,)) if entity else None
    applied, reason = _write_back(ir, collection, entity_id, field, value, strict=strict, origin=origin,
                                  citations=citations)
    if applied and item is not None:
        item["applied_to"] = {"collection": collection, "id": entity_id, "field": field}
        if origin in AUTOMATIC and before:
            item["machine_replaced"] = before
    return applied, reason


@router.post("/{scenario_id}/supplement")
def supplement(scenario_id: str, request: SupplementRequest):
    ir = store.get(scenario_id)
    if ir is None:
        raise HTTPException(status_code=404, detail="Scenario not found.")
    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Supplement text must not be empty.")
    target_id = request.target_id()
    missing_items = ir.get("missing_items", [])
    target = next((item for item in missing_items if item.get("id") == target_id), None)
    if target_id and target is None:
        raise HTTPException(status_code=404, detail="Missing item not found.")

    citations: list[dict] | None = None
    if request.origin == WEB:
        found = web_lookup.suggestion_for(target, text)
        if found is None:
            raise HTTPException(status_code=422, detail="A web answer must be a value that a web lookup found for this item.")
        if request.field or request.value is not None:
            raise HTTPException(status_code=422, detail="A web answer cannot set another field or value.")
        citations = found["citations"]
    if request.only_if_open and target is not None and target.get("status") != "open":
        raise HTTPException(status_code=409, detail="This item already has an answer.")
    if request.origin == MACHINE:
        if target is None:
            raise HTTPException(status_code=422, detail="A machine-filled answer must target a missing item.")
        if target.get("status") != "open" and target.get("resolution_origin") not in AUTOMATIC:
            raise HTTPException(status_code=409, detail="This item already has an answer. A machine-filled answer does not replace it.")
    if target is not None:
        # A new answer replaces a machine-filled one completely, also when the new answer is "unknown".
        retract_machine_answer(ir, target)

    supplement_id = "supplement-" + uuid.uuid4().hex[:12]
    ir.setdefault("supplements", []).append({
        "id": supplement_id,
        "text": text,
        **({"targets_missing_item": target_id} if target_id else {}),
        "source": "user",
        "origin": request.origin,
        **({"citations": citations} if citations else {}),
    })
    if target is not None:
        _allowed = {"user_supplied", "substitute_chosen", "accepted_unknown"}
        target["status"] = request.status if request.status in _allowed else "user_supplied"
        target["resolution"] = text
        target["resolution_source"] = "user"
        target["resolution_origin"] = request.origin
        target.pop("resolution_citations", None)
        if citations:
            target["resolution_citations"] = citations

    # Structured answers can be written directly to one selected entity. When
    # resolving a host-scoped missing item, its host_ref also selects the host.
    host_id = request.host_id or (target.get("host_ref") if target else None)
    if request.field or request.value is not None:
        if not request.field or request.value is None:
            raise HTTPException(status_code=422, detail="field and value must be provided together.")
        if request.service_id:
            collection, entity_id = "services", request.service_id
        elif host_id:
            collection, entity_id = "hosts", host_id
        else:
            raise HTTPException(status_code=422, detail="host_id or service_id is required for a structured supplement.")
        _write_answer(ir, target, {"collection": collection, "id": entity_id, "field": request.field}, request.value,
                      strict=True, origin=request.origin)
    elif target is not None and isinstance(target.get("target"), dict) and target["status"] != "accepted_unknown":
        # The question itself says where its answer belongs; without this the answer would
        # only live in the resolution text and the planning modules would never see it.
        where = target["target"]
        applied, reason = _write_answer(ir, target, where, text, strict=False, origin=request.origin,
                                        citations=citations)
        if applied:
            target.pop("write_back", None)
        else:
            target["write_back"] = reason
            if _UNKNOWN_ANSWER_RE.search(text):
                # "I don't know" is a decision to leave it unknown, not a supplied value.
                target["status"] = "accepted_unknown"
            elif _NON_ANSWER_RE.search(text):
                # A hedged guess settles nothing: keep the note, leave the question open.
                target["status"] = "open"

    return _save_answers(scenario_id, ir, {MACHINE: "machine supplement", WEB: "web supplement"}.get(request.origin, "user supplement"))


@router.post("/{scenario_id}/web-suggestions")
def web_suggestions(scenario_id: str):
    """Look up open gaps that a public source can answer. Saves suggestions only; it answers nothing.

    Off unless CR_WEB_SEARCH is set. A failed lookup leaves the item as it was.
    """
    ir = store.get(scenario_id)
    if ir is None:
        raise HTTPException(status_code=404, detail="Scenario not found.")
    if not config.WEB_SEARCH:
        return {"enabled": False, "checked": 0, "found": 0, "failed": 0, "remaining": 0}
    results, summary = web_lookup.run(ir)
    if results:
        # The searches take time: put the findings on the scenario as it is now, not as it was.
        ir = store.get(scenario_id)
        if ir is None:
            raise HTTPException(status_code=404, detail="Scenario not found.")
        web_lookup.attach(ir, results)
        errors = iter_errors("scenario-ir", ir)
        if errors:
            raise HTTPException(status_code=500, detail={"message": "Scenario IR failed contract validation.", "errors": errors})
        # No new version: nothing the plan is built from has changed, so an approval stays valid.
        ir = store.update(scenario_id, ir, note="web suggestions")
    return {"enabled": True, **summary, "scenario": ir}


@router.post("/{scenario_id}/supplement/{item_id}/reopen")
def reopen_machine_answer(scenario_id: str, item_id: str):
    """Take back a machine-filled answer: undo what it wrote and set the item to open again."""
    ir = store.get(scenario_id)
    if ir is None:
        raise HTTPException(status_code=404, detail="Scenario not found.")
    target = next((item for item in ir.get("missing_items", []) if item.get("id") == item_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Missing item not found.")
    if target.get("resolution_origin") not in AUTOMATIC:
        raise HTTPException(status_code=409, detail="Only a machine-filled or web answer can be set back to open.")
    retract_machine_answer(ir, target)
    return _save_answers(scenario_id, ir, "machine supplement taken back")


def _save_answers(scenario_id: str, ir: dict, note: str):
    ir["missing_items"] = refresh_missing_items(ir)
    errors = iter_errors("scenario-ir", ir)
    if errors:
        raise HTTPException(status_code=500, detail={"message": "Supplemented Scenario IR failed contract validation.", "errors": errors})
    return store.update(scenario_id, ir, note=note, bump_version=True)
