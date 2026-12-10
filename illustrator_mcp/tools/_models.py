"""
Shared Pydantic models and enums for document tools.

Extracted from documents.py to avoid circular imports between sub-modules.
"""

from enum import Enum
from typing import Literal, Optional

from illustrator_mcp.tools.base import MutationInputBase
from pydantic import Field, field_validator, model_validator, ConfigDict

from illustrator_mcp.tools.base import ToolInputBase

from pydantic import BaseModel


# ── Shared appearance models ──────────────────────────────────────────


class ColorRGB(BaseModel):
    """RGB color with validated 0–255 channels."""
    r: int = Field(..., ge=0, le=255, description="Red channel (0-255)")
    g: int = Field(..., ge=0, le=255, description="Green channel (0-255)")
    b: int = Field(..., ge=0, le=255, description="Blue channel (0-255)")


class StrokeSpec(BaseModel):
    """Stroke color with optional width."""
    r: int = Field(..., ge=0, le=255, description="Red channel (0-255)")
    g: int = Field(..., ge=0, le=255, description="Green channel (0-255)")
    b: int = Field(..., ge=0, le=255, description="Blue channel (0-255)")
    width: Optional[float] = Field(
        default=None, gt=0,
        description="Stroke width in points. None = use pipeline default."
    )


class ExportFormat(str, Enum):
    """Export file formats."""
    PNG = "png"
    JPG = "jpg"
    SVG = "svg"
    PDF = "pdf"


class CrossDocumentCopyInput(BaseModel):
    """Explicit source identities and artboard-relative copy placement."""
    model_config = ConfigDict(extra="forbid")
    source_document_token: str = Field(min_length=1)
    destination_document_token: str = Field(min_length=1)
    source_artboard_index: int = Field(ge=0, strict=True)
    destination_artboard_index: int = Field(ge=0, strict=True)
    handles: list[str] = Field(min_length=1, max_length=200, description="Temporary handles (mcp_h_...) of the source items, from illustrator_observe (every map row without an mcp_id has one) or illustrator_query_items. Up to 200 per call. A group's handle copies the whole group in one native call instead of one per member. A call that runs out of time copies what it can and returns data.remainingHandles for the next call.")
    offset: tuple[float, float] = Field(default=(0, 0), description="Additional placement offset in points, X right/Y down, relative to destination artboard.")
    allow_repeat: bool = Field(default=False, description="Default false: a handle already copied to this destination with the same artboards and offset, whose copy is still in place, is refused (COPY_ALREADY_DONE), so a retry cannot stack duplicates. true: copy it again.")

    @model_validator(mode="after")
    def validate_copy(self):
        import math
        if self.source_document_token == self.destination_document_token:
            raise ValueError("Cross-document copy requires different document tokens")
        if any(not handle or not handle.startswith("mcp_h_") for handle in self.handles) or len(set(self.handles)) != len(self.handles):
            raise ValueError("Supply distinct nonempty artwork handles (mcp_h_...); get them from "
                             "illustrator_observe (map rows without an mcp_id) or illustrator_query_items")
        if not all(math.isfinite(value) for value in self.offset):
            raise ValueError("Copy offset must be finite")
        return self


class DocumentInput(MutationInputBase):
    """Unified input for document create/open/save/close operations."""
    action: Literal["create", "open", "save", "close", "list", "activate", "copy"] = Field(
        ..., description="Action: create/open/activate sets the shared pin. list returns live tokens without changing the pin. save/close require the expected token or shared pin. copy duplicates explicit source handles into the already-active destination without changing the pin."
    )
    # create params
    width: float = Field(default=800, description="Width in points (create)", ge=1, le=16383)
    height: float = Field(default=600, description="Height in points (create)", ge=1, le=16383)
    name: Optional[str] = Field(default=None, description="Document name (create)", max_length=255)
    color_mode: str = Field(default="RGB", description="RGB or CMYK (create)")
    # open/save params
    file_path: Optional[str] = Field(default=None, description="File path (required for open, optional for save-as). Save-as writes the format of the extension: .ai, .eps or .pdf; other extensions are refused (use illustrator_export_document).")
    # open/save wait (F1 of the 2026-11-19 figure-edit plan)
    timeout: Optional[float] = Field(default=None, ge=1, le=300, description="open/save: seconds to wait for Illustrator, 1-300. Omitted: open waits max(configured timeout, 30 s + 2 s per MB of the file), at most 300 s; save-as with save_copy waits 120 s; other saves use the configured timeout.")
    # save params
    save_copy: bool = Field(default=False, description="save with file_path: write a copy in that file's format and leave the open document bound to its own file, unchanged. The document must be saved, file_path must not exist and must differ from the document's file. Without it, save-as re-binds the document to file_path, as Illustrator does.")
    overwrite: bool = Field(default=False, description="save with save_copy: replace file_path when it already exists. Default false: an existing file is refused. The old file is kept as a backup until the new one is verified and is put back if the save fails. A file that an open document is bound to is never replaced.")
    # close params
    save_before_close: bool = Field(default=False, description="Save before closing (close)")
    copy_spec: Optional[CrossDocumentCopyInput] = Field(default=None, alias="copy", description="action='copy': explicit source/destination and artwork handles. Destination must already be active with a visible unlocked active layer.")

    def model_post_init(self, __context) -> None:
        """Validate action-specific required fields."""
        if self.action == "open" and not self.file_path:
            raise ValueError("file_path is required for action='open'")
        if self.timeout is not None and self.action not in ("open", "save"):
            raise ValueError("timeout applies to action='open' and action='save' only")
        if self.save_copy and self.action != "save":
            raise ValueError("save_copy applies to action='save' only")
        if self.save_copy and not self.file_path:
            raise ValueError("save_copy requires file_path: the copy's destination")
        if self.overwrite and not self.save_copy:
            raise ValueError("overwrite applies to action='save' with save_copy only; a plain save-as replaces "
                             "file_path as Illustrator does")
        if (self.action == "copy") != (self.copy_spec is not None):
            raise ValueError("copy parameters are required only for action='copy'")
        if self.copy_spec and self.expected_document_token and self.expected_document_token != self.copy_spec.destination_document_token:
            raise ValueError("expected_document_token must name the copy destination")


class ExportDocumentInput(MutationInputBase):
    """Input for exporting a document."""
    file_path: str = Field(..., description="Full output path with extension (e.g. C:/output/figure.png)", min_length=1)

    @field_validator("file_path")
    @classmethod
    def validate_output_path(cls, value):
        import os
        from pathlib import PureWindowsPath
        if "\x00" in value:
            raise ValueError("Export path must not contain NUL characters")
        if os.name == "nt":
            path = PureWindowsPath(value)
            for part in path.parts:
                if part == path.anchor or part in (".", ".."):
                    continue
                if (any(c in part for c in '<>:"|?*') or part.endswith((" ", "."))
                        or PureWindowsPath(part).is_reserved()):
                    raise ValueError("Invalid or reserved Windows export path component: " + part)
        return value
    format: ExportFormat = Field(default=ExportFormat.PNG, description="PNG, JPG, PDF or SVG. PDF and SVG are written from a copy of the saved file, so the document must be saved first; they export the whole document (no artboard_index or artboard_only).")
    scale: float = Field(default=1.0, description="Scale factor", ge=0.1, le=10.0)
    artboard_only: bool = Field(default=False, description="Clip export to artboard bounds")
    artboard_index: Optional[int] = Field(default=None, ge=0, description="Artboard index (None = active artboard)")
    return_image: bool = Field(default=False, description="Return image bytes for Claude visualization (PNG/JPG only)")
    background: Optional[Literal["transparent", "white"]] = Field(default=None, description="PNG only: 'transparent' or 'white' (opaque). Omitted: Illustrator's PNG default, as before. Refused for other formats.")
    # Illustrator asks before replacing a file, and that question is a modal
    # dialog on the host thread. Nothing the server does afterwards can
    # dismiss it: the call times out while Illustrator sits waiting, and a
    # human has to click. So the decision is made here, before dispatch,
    # where a filesystem check costs nothing and cannot block.
    overwrite: Literal["replace", "fail", "version"] = Field(
        default="replace",
        description=(
            "What to do when file_path already exists. 'replace' (default) "
            "retains a sibling backup until known completion, so Illustrator never asks. "
            "'fail' refuses without writing or dispatching. 'version' writes "
            "alongside it as name-2.ext, name-3.ext and so on."
        ),
    )
