"""The save report: what a save observed, never why (F3 of the 2026-11-19 figure-edit plan).

The host takes every reading in the same evaluation as the save (``templates._SAVE_READINGS_JS``)
and returns them as ``data.readings``. This module turns them into ``data.saveReport``. It states
observations only: equal file metadata does not prove that nothing was written, and a reading
that failed is ``unavailable``, never ``unchanged``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

UNAVAILABLE = "unavailable"


def _facts_problem(facts: Any) -> Optional[str]:
    if not isinstance(facts, dict):
        return "no reading"
    if facts.get("error"):
        return str(facts["error"])
    if facts.get("exists") is None:
        return "existence unreadable"
    return None


def file_metadata(before: Any, after: Any) -> Dict[str, Any]:
    """``created``, ``changed``, ``unchanged`` or ``unavailable`` (with the reason), for one file."""
    if before is None and after is None:
        return {"state": UNAVAILABLE, "reason": "the document has no file"}
    for label, facts in (("before", before), ("after", after)):
        problem = _facts_problem(facts)
        if problem:
            return {"state": UNAVAILABLE, "reason": f"{label} reading: {problem}"}
    if not before["exists"]:
        return {"state": "created"} if after["exists"] else {"state": "unchanged"}
    if not after["exists"]:
        return {"state": "changed"}
    pairs = [(before.get(key), after.get(key)) for key in ("bytes", "modified")]
    if any(a is None or b is None for a, b in pairs):
        return {"state": UNAVAILABLE, "reason": "size or modification time unreadable"}
    return {"state": "unchanged"} if all(a == b for a, b in pairs) else {"state": "changed"}


def _flag(reading: Any) -> Any:
    if isinstance(reading, dict) and reading.get("value") is not None and not reading.get("error"):
        return bool(reading["value"])
    return UNAVAILABLE


def plain_save_rebound(readings: Dict[str, Any]) -> Optional[bool]:
    """Whether a plain save left the document on another file than it had; None when unreadable.

    Illustrator saves a document opened from an EPS or PDF as a new ``.ai`` beside it and re-binds
    the document to that file; the file the document was opened from is not written
    (incident of 2026-11-28).
    """
    before, after = readings.get("destination"), readings.get("actualPath")
    if not before or not after:
        return None
    return str(before).lower() != str(after).lower()


def output_check(readings: Dict[str, Any], kind: str) -> Dict[str, Any]:
    """``passed`` only when every check passes; ``failed`` when any check that could be read fails.

    Checks: the native call returned; the destination exists and is not empty; for save-as, the
    document's path is the requested one; for a plain save, the document is still on the file it
    had; Illustrator's saved flag says saved. Unchanged metadata is not a check.
    """
    after = readings.get("after") if isinstance(readings.get("after"), dict) else None
    failed: List[str] = []
    unavailable: List[str] = []

    def check(name, value):
        if value is None:
            unavailable.append(name)
        elif not value:
            failed.append(name)

    check("nativeSaveReturned", readings.get("nativeSaveReturned") is True)
    exists = None if after is None or _facts_problem(after) else bool(after["exists"])
    check("fileExists", exists)
    if exists:
        check("nonEmpty", None if after.get("bytes") is None else after["bytes"] > 0)
    if kind == "save_as":
        check("actualPathMatchesRequested", readings.get("actualMatchesRequested"))
    if kind == "save":
        rebound = plain_save_rebound(readings)
        check("savedToDocumentFile", None if rebound is None else not rebound)
    saved =_flag(readings.get("savedAfter"))
    check("savedFlag", None if saved == UNAVAILABLE else saved)
    status = "failed" if failed else ("passed" if not unavailable else UNAVAILABLE)
    out: Dict[str, Any] = {"status": status}
    if failed:
        out["failed"] = failed
    if unavailable:
        out["unavailable"] = unavailable
    return out


def build(readings: Dict[str, Any], kind: str) -> Dict[str, Any]:
    """``data.saveReport`` from the host's readings. ``kind``: save, save_as or close."""
    before, after = readings.get("before"), readings.get("after")
    metadata = file_metadata(before, after)
    report: Dict[str, Any] = {}
    if readings.get("requestedPath"):
        report["requestedPath"] = readings["requestedPath"]
    report["actualPath"] = (readings.get("actualPath") if readings.get("actualPath")
                            else {"state": UNAVAILABLE, "reason": readings.get("actualPathError") or "no file"})
    if kind == "save_as":
        report["previousPath"] = readings.get("previousPath")
    if kind == "save" and plain_save_rebound(readings):
        # The file readings below are of previousPath: the file this save was expected to write.
        report["previousPath"] = readings.get("destination")
        report["documentRebound"] = True
    report["destinationExistedBefore"] = (UNAVAILABLE if _facts_problem(before) else bool(before["exists"]))
    report["nativeSaveReturned"] = readings.get("nativeSaveReturned") is True
    report["savedBefore"] = _flag(readings.get("savedBefore"))
    report["savedAfter"] = _flag(readings.get("savedAfter"))
    report["fileMetadata"] = metadata["state"]
    if metadata.get("reason"):
        report["fileMetadataReason"] = metadata["reason"]
    after_ok = not _facts_problem(after)
    report["fileExists"] = bool(after["exists"]) if after_ok else UNAVAILABLE
    if not after_ok:
        report["bytes"] = UNAVAILABLE
    elif after["exists"]:
        report["bytes"] = after.get("bytes") if after.get("bytes") is not None else UNAVAILABLE
    else:
        report["bytes"] = None  # no file, so no size
    report["outputCheck"] = output_check(readings, kind)
    return report


def warnings_for(report: Dict[str, Any], readings: Dict[str, Any], kind: str) -> List[str]:
    """Warnings that state observations; none of them claims a cause."""
    out: List[str] = []
    destination = readings.get("destination") or report.get("actualPath")
    if kind == "save" and plain_save_rebound(readings):
        # Said first and alone: the generic "unchanged" and "check failed" lines would bury it.
        return [f"NOT SAVED TO {destination}: Illustrator wrote {readings.get('actualPath')} instead and the "
                "document is now bound to that file, in that file's format. The original file was "
                "not written and will not receive later saves. To write the original format, save "
                f"with file_path (action save, file_path \"{destination}\"), or keep the document "
                "as it is and write a copy with save_copy."]
    if report.get("fileMetadata") == "unchanged" and report.get("nativeSaveReturned"):
        out.append(f"The save call returned and the size and modification time of {destination} are the same "
                   "as before. This does not show that nothing was written.")
    check = report.get("outputCheck") or {}
    if check.get("status") == "failed":
        out.append(f"The save call returned, but the output check failed ({', '.join(check.get('failed', []))}) "
                   f"for {destination}.")
    rebound = rebind_warning(readings.get("previousPath"), readings.get("actualPath")) if kind == "save_as" else None
    if rebound:
        out.append(rebound)
    return out


def rebind_warning(old: Optional[str], new: Optional[str]) -> Optional[str]:
    """F5: only two known, different paths of the same document produce the warning."""
    from illustrator_mcp.execution.document_intent import path_rebind_warning
    return path_rebind_warning(old, new)


#: Resource types of ``%%DocumentNeededResources`` (DSC 3.0); only ``font`` entries are reported.
_DSC_RESOURCE_TYPES = {"font", "file", "procset", "pattern", "form", "encoding"}


def eps_needed_fonts(path: Any, limit: int = 262144) -> List[str]:
    """Fonts an EPS file declares it needs and does not contain, from its header comments.

    Reads ``%%DocumentNeededResources: font ...`` and ``%%DocumentNeededFonts: ...`` (with their
    ``%%+`` continuation lines) in the first ``limit`` bytes. Illustrator lists a font there when
    it did not embed it, as it does for a font that is not installed; whoever opens or converts
    the file then substitutes another font, and glyphs the substitute lacks are lost (Δ and μ
    disappeared this way on 2026-11-28). Empty when the file is unreadable or is not an EPS.
    """
    if not path or not str(path).lower().endswith(".eps"):
        return []
    try:
        with open(str(path), "rb") as handle:
            head = handle.read(limit)
    except OSError:
        return []
    fonts: List[str] = []
    mode = None  # "resources" | "fonts" while inside a declaration and its continuation lines
    kind = None
    for raw in head.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n"):
        line = raw.decode("latin-1").strip()
        if line.startswith("%%DocumentNeededResources:"):
            mode, kind, rest = "resources", None, line.split(":", 1)[1]
        elif line.startswith("%%DocumentNeededFonts:"):
            mode, rest = "fonts", line.split(":", 1)[1]
        elif line.startswith("%%+") and mode:
            rest = line[3:]
        else:
            mode = None
            continue
        for token in rest.split():
            if token == "(atend)":
                continue
            if mode == "resources" and token in _DSC_RESOURCE_TYPES:
                kind = token
            elif (mode == "fonts" or kind == "font") and token not in fonts:
                fonts.append(token)
    return fonts


def needed_fonts_warning(path: Any) -> Optional[str]:
    fonts = eps_needed_fonts(path)
    if not fonts:
        return None
    return (f"{path} does not contain {len(fonts)} font(s) it uses ({', '.join(fonts[:8])}"
            f"{', ...' if len(fonts) > 8 else ''}): its header lists them as needed resources. A program "
            "without those fonts substitutes another and can drop glyphs (Greek letters, symbols). "
            "Outline the text before saving, or install the fonts and save again.")


def apply(outcome, kind: str) -> None:
    """Replace ``data.readings`` of a succeeded save with ``data.saveReport`` and its warnings."""
    result = getattr(outcome, "result", None)
    if result is None or not isinstance(result.data, dict) or not isinstance(result.data.get("readings"), dict):
        return
    readings = result.data.pop("readings")
    report = build(readings, kind)
    fonts = eps_needed_fonts(readings.get("actualPath"))
    if fonts:
        report["neededFonts"] = fonts
    result.data["saveReport"] = report
    result.diagnostics["saveReadings"] = readings
    found = warnings_for(report, readings, kind)
    if fonts:
        found.append(needed_fonts_warning(readings.get("actualPath")))
    result.warnings = list(result.warnings or []) + [w for w in found if w not in (result.warnings or [])]


def mark_refusal(outcome) -> None:
    """A save or close the host refused before its native call: nothing changed."""
    result = getattr(outcome, "result", None)
    error = getattr(result, "error", None)
    if error is None or "SAVE_NEEDS_FILE_PATH" not in (error.message or ""):
        return
    error.code = "SAVE_NEEDS_FILE_PATH"
    result.effects.complete = True
    result.diagnostics["refusedBeforeNative"] = True
