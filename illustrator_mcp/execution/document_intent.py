"""Pinned document intent shared by public document-bound calls (SR03)."""
from contextvars import ContextVar
import json
import uuid
from illustrator_mcp.document_session import DocumentCallContext

active: ContextVar[DocumentCallContext | None] = ContextVar("document_intent", default=None)
READ_TOOLS = {"illustrator_observe", "illustrator_get_document", "illustrator_query_items", "illustrator_preflight_check"}


def begin(tool, params, job=None):
    from illustrator_mcp.execution.client_session import current_session
    explicit = getattr(params, "expected_document_token", None)
    # Catalog tools behind illustrator_invoke_tool declare their own lifecycle kind.
    kind = (getattr(params, "lifecycle_kind", None) if tool == "illustrator_invoke_tool"
            else params.action if tool == "illustrator_document" else None)
    lifecycle = kind in ("create", "open", "activate", "list")
    read = tool in READ_TOOLS or bool(getattr(params, "read_only", False))
    return active.set(DocumentCallContext(target_token=explicit or current_session().document_pin,
        read_target_token=getattr(params, "target_document_token", None) if tool in {"illustrator_get_document", "illustrator_observe"} else None,
        guard_nonce=uuid.uuid4().hex,
        pin_transition=kind in ("create", "open", "activate"),
        explicit_target_policy="explicit" if explicit else "implicit", read=read, lifecycle=lifecycle,
        tool=tool, job=job))


async def prepare():
    state = active.get()
    if state is None or state.prepared:
        return None
    from illustrator_mcp.proxy_client import _execute_via_bridge
    from illustrator_mcp.libraries import inject_libraries
    from illustrator_mcp.utils.response import require_jsx_payload, JsxPayloadError
    from illustrator_mcp.execution import get_coordinator
    response = await _execute_via_bridge(
        script=inject_libraries("JSON.stringify({documentCount:app.documents.length, active:mcpDocBind()})", ["doc_session"]), timeout=10.0)
    try:
        facts = require_jsx_payload(response, required_keys=("documentCount", "active"))
    except JsxPayloadError:
        return response if response.get("error") else {"error": "Document intent could not be established", "execution": "failed", "dispatched": False}
    observed = facts["active"]
    state.observe(observed, host_session=(response.get("integrity") or {}).get("descriptor", {}).get("hostSession"))
    from illustrator_mcp.execution.client_session import current_session
    session = current_session()
    if not state.target_token and not state.read_target_token and not state.lifecycle and facts["documentCount"] == 1:
        # Never substitute a new pin for intent already captured by this call.
        state.target_token = observed.get("token")
        if session.document_pin is None:
            session.document_pin = state.target_token
    state.prepared = True
    job = state.job
    if job is not None:
        get_coordinator().bind_target(job.job_id, state.target_token)
        state.job = get_coordinator().get(job.job_id)
    return None


def guard(script):
    state = active.get()
    if state is None:
        return script
    if state.lifecycle:
        return "(function(){var value=eval(" + json.dumps(script) + "); return JSON.stringify({__mcpLifecycle:1, __mcpLifecycleResult:value, binding:mcpDocBind()});})()"
    if state.read and not state.explicit:
        return "(function(){var binding=mcpDocBind();var value=eval(" + json.dumps(script) + "); return JSON.stringify({__mcpLifecycle:1, __mcpLifecycleResult:value, binding:binding});})()"
    target = json.dumps(state.target_token)
    # Validate inside the SAME evaluation as the action. No auto-activation.
    prefix = ""
    if state.tool == "illustrator_execute_task" and state.job is not None:
        prefix = "var __mcpEffectiveDigest = " + json.dumps(state.job.digest) + ";\n"
    rebind = ""
    if watches_rebind(state, script):
        # F5 (2026-11-19): the target's path before the script body, in this same evaluation.
        state.rebind_nonce = state.guard_nonce
        rebind = ("try { mcpDocRebindMark(" + target + ", " + json.dumps(state.rebind_nonce) + "); } "
                  "catch (__mcpRebindError) { }\n")
    return (prefix + "var __mcpTargetCheck = mcpDocValidate(" + target + ");\n"
            "if (!__mcpTargetCheck.ok) throw new Error('DOCUMENT_MISMATCH[" + state.guard_nonce + "]: ' + JSON.stringify({expectedToken:" + target + ",active:mcpDocBind(),validation:__mcpTargetCheck}));\n"
            + rebind + script)


#: Scripts that can re-bind their document. Only these get the F5 readings, so every other raw
#: script dispatches exactly as before and pays no extra host call.
REBIND_CALLS = ("saveAs",)


def watches_rebind(state, script) -> bool:
    return (state.tool == "illustrator_execute_script" and not state.read and bool(state.target_token)
            and any(call in script for call in REBIND_CALLS))


async def rebind_warning():
    """F5: a warning when the target reference has two known, different paths, else None.

    The before-path was recorded in the script's own evaluation; this reads the same reference
    now, while the call still holds the host slot, so nothing else ran in between. Any reading
    that is missing, a closed reference, or an untitled document's first save gives no warning.
    """
    state = active.get()
    nonce = getattr(state, "rebind_nonce", None) if state is not None else None
    if not nonce:
        return None
    state.rebind_nonce = None
    from illustrator_mcp.proxy_client import _execute_via_bridge
    from illustrator_mcp.libraries import inject_libraries
    from illustrator_mcp.utils.response import require_jsx_payload, JsxPayloadError
    script = "JSON.stringify(mcpDocRebindAfter(" + json.dumps(state.target_token) + ", " + json.dumps(nonce) + "))"
    try:
        response = await _execute_via_bridge(script=inject_libraries(script, ["doc_session"]), timeout=10.0)
        observed = require_jsx_payload(response, required_keys=("ok",))
    except (JsxPayloadError, Exception):
        return None
    if observed.get("ok") is not True:
        return None
    before, after = observed.get("before") or {}, observed.get("after") or {}
    if not (before.get("alive") and after.get("alive")):
        return None
    return path_rebind_warning(before.get("path"), after.get("path"))


def path_rebind_warning(old, new):
    """F5: only two known, different paths of the same document produce the warning."""
    if not old or not new or str(old).lower() == str(new).lower():
        return None
    return (f"The document was {old}; it is now {new}. The old file no longer receives edits; "
            "later saves write to the new file.")


def with_public_token_names(mismatch):
    """G3 (schematic feedback plan 2026-11-26): the public names beside the host's own.

    The guard (here and in host_phases) builds the mismatch in ExtendScript as ``expectedToken``
    and ``active: mcpDocBind()``, whose row names the token ``token``. Those keys stay as
    deprecated aliases (D6); ``expectedDocumentToken`` and ``active.documentToken`` are added.
    """
    if not isinstance(mismatch, dict):
        return mismatch
    out = dict(mismatch)
    if "expectedToken" in out:
        out["expectedDocumentToken"] = out["expectedToken"]
    if isinstance(out.get("active"), dict):
        out["active"] = with_document_token(out["active"])
    return out


def with_document_token(row):
    """A binding row from ``mcpDocBind``/``mcpDocList`` with ``documentToken`` beside ``token``."""
    if isinstance(row, dict) and "token" in row and "documentToken" not in row:
        return {"documentToken": row["token"], **row}
    return row


def accept_lifecycle(response):
    if response.get("error") or response.get("execution") == "unknown":
        return response
    state = active.get()
    if state is None or not (state.lifecycle or state.read and not state.explicit):
        return response
    from illustrator_mcp.utils.response import try_parse_json
    from illustrator_mcp.execution.client_session import current_session
    value = try_parse_json(response.get("result"))
    host_effects = None
    if isinstance(value, dict) and value.get("ok") is True and "data" in value:
        # The host adds hostEffects (Q6) beside data; unwrapping to the raw
        # value below must not drop it.
        host_effects = value.get("hostEffects") if isinstance(value.get("hostEffects"), dict) else None
        value = try_parse_json(value["data"])
    # The wrapper is recognised by __mcpLifecycle, which is always present: JSON.stringify drops a
    # key whose value is undefined, so a script that returns nothing has no __mcpLifecycleResult.
    # Before 2026-11-17 such a result fell through and the binding object became the data
    # (found by the live smoke's I2 checks).
    if not isinstance(value, dict) or not (value.get("__mcpLifecycle") == 1 or "__mcpLifecycleResult" in value):
        return response
    raw = value.get("__mcpLifecycleResult")
    result = try_parse_json(raw)
    state.observe(value.get("binding"))
    if isinstance(result, dict) and result.get("ok") is True:
        binding = value.get("binding") or {}
        if state.pin_transition:
            current_session().document_pin = binding.get("token")
            state.target_token = binding.get("token")
        state.observe(binding)
    unwrapped = {**response, "result": raw}
    if host_effects is not None:
        unwrapped["hostEffects"] = host_effects
    return unwrapped


def lifecycle_success_binding(response):
    """The binding of a lifecycle-wrapped reply whose own result is ``ok: true``, or None.

    Reads the same shape :func:`accept_lifecycle` reads, without any call state, so a late
    callback can use it. A failed result's binding names whichever document was active, not
    one this evaluation produced, so it yields nothing (F2 of the 2026-11-19 plan).
    """
    from illustrator_mcp.utils.response import try_parse_json
    if not isinstance(response, dict) or response.get("error") or response.get("execution") == "unknown":
        return None
    value = try_parse_json(response.get("result"))
    if isinstance(value, dict) and value.get("ok") is True and "data" in value:
        value = try_parse_json(value["data"])
    if not isinstance(value, dict) or value.get("__mcpLifecycle") != 1:
        return None
    result = try_parse_json(value.get("__mcpLifecycleResult"))
    binding = value.get("binding")
    if not (isinstance(result, dict) and result.get("ok") is True and isinstance(binding, dict)
            and binding.get("token")):
        return None
    return {"token": binding["token"], "name": binding.get("name")}


def annotate(canonical):
    state = active.get()
    if state is None:
        return
    canonical.diagnostics["documentIntent"] = {"effectiveTarget": state.target_token,
                                               "observed": with_document_token(state.observed)}
    if state.read_target_token:
        canonical.diagnostics["documentIntent"]["readTarget"] = state.read_target_token
    observed = state.observed or {}
    if state.read and not state.explicit and state.target_token and observed.get("token") != state.target_token:
        canonical.warnings.append("DOCUMENT_MISMATCH: exploratory read observed " + str(observed.get("name")) + " (" + str(observed.get("token")) + ") while the pin remains " + state.target_token)
    if observed.get("token"):
        from illustrator_mcp.document_session import editing_scope_from_host, editing_scope_warning
        context = observed.get("context")
        scope = editing_scope_from_host(context.get("editingScope") if isinstance(context, dict) else None)
        canonical.diagnostics["editingScope"] = {
            "documentToken": observed["token"], "observation": scope,
            "timing": "binding_observation",
        }
        warning = editing_scope_warning(scope)
        if warning and warning not in canonical.warnings:
            canonical.warnings.append(warning)
    marker = "DOCUMENT_MISMATCH[" + state.guard_nonce + "]: "
    if canonical.error and marker in canonical.error.message:
        canonical.error.code = "DOCUMENT_MISMATCH"
        try:
            detail = canonical.error.message.split(marker, 1)[1]
            canonical.diagnostics["documentMismatch"] = with_public_token_names(
                json.JSONDecoder().raw_decode(detail)[0])
        except (ValueError, IndexError):
            pass
        canonical.error.message = canonical.error.message.replace(marker, "DOCUMENT_MISMATCH: ")
        from illustrator_mcp.execution.host_phases import active_phases
        phases = active_phases.get()
        if phases and phases["phase"] == 1:
            canonical.effects.complete = True
        mismatch = canonical.diagnostics.get("documentMismatch", {})
        validation = mismatch.get("validation", {}) if isinstance(mismatch, dict) else {}
        correction = ({"action": "activate", "expected_document_token": state.target_token}
                      if state.target_token and validation.get("status") == "not_active"
                      else {"action": "list"})
        canonical.diagnostics["nextStep"] = {"tool": "illustrator_document", "params": correction}
        # I2: name both documents in words and put the corrective call on the error itself.
        canonical.error.message = mismatch_message(state.target_token, mismatch, validation, phases)
        canonical.error.nextStep = canonical.diagnostics["nextStep"]
        canonical.error.suggestions = []
        if _only_server_reads_before(phases):
            canonical.diagnostics["refusedBeforeScript"] = True


def _only_server_reads_before(phases) -> bool:
    """Whether every host phase before the refused one was a server-authored read.

    The guard runs first in its own evaluation, so the refused phase changed nothing; earlier
    phases of the same job are the only other place a change could come from.
    """
    if phases is None:
        return True
    from illustrator_mcp.execution.host_phases import SERVER_READ_COMMANDS
    earlier = (phases.get("commands") or [])[:-1]
    return len(earlier) == phases.get("phase", 0) - 1 and all(c in SERVER_READ_COMMANDS for c in earlier)


def mismatch_message(target, mismatch, validation, phases=None) -> str:
    """The document mismatch in words: which document the call targeted, which one is active."""
    active = mismatch.get("active") if isinstance(mismatch, dict) else None
    active = active if isinstance(active, dict) else {}
    active_text = f"'{active.get('name')}' ({active.get('token')})" if active.get("name") else "another document"
    status = validation.get("status")
    if status == "not_active":
        name = validation.get("currentName") or validation.get("boundName") or "the target"
        head = f"This call targets '{name}' ({target}), but {active_text} is active."
        tail = " Activate the target first (nextStep), then repeat this call."
    elif status == "closed":
        head = f"The target document ({target}, '{validation.get('boundName')}') has been closed."
        tail = " List the open documents (nextStep) and use a live token."
    else:
        head = f"The document token {target} is not known here ({status or 'unknown'})."
        tail = " List the open documents (nextStep) and use a live token."
    ran = " Nothing ran." if _only_server_reads_before(phases) else ""
    return "DOCUMENT_MISMATCH: " + head + ran + tail


def observation_context(fn):
    """Observation already owns its reservation; add intent without another slot."""
    import functools
    @functools.wraps(fn)
    async def wrapped(params):
        from illustrator_mcp.results import apply_result_rules
        token = begin("illustrator_observe", params)
        try:
            outcome = await fn(params)
            # Annotate in place: journal retention holds this outcome object.
            annotate(apply_result_rules(outcome.result))
            return outcome
        finally:
            active.reset(token)
    return wrapped
