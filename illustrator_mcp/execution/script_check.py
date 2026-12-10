"""Static check of a raw ExtendScript before it runs (Q6 of the 2026-11-13 plan).

A small JavaScript tokenizer (strings, comments, regular-expression and
template literals are recognised, so ``"=>"`` in a string is not an arrow) and
a scan of the token stream. It runs nothing. It reports what the effects
snapshot cannot see:

* ``menuCommands``: literal ``executeMenuCommand`` strings, and how many calls
  pass a non-literal argument;
* ``unknownUndoSteps``: calls on the native findings' unknown list
  (``exportFile``, ``embed()``, symbol, swatch, spot, gradient and layer
  creation, actions and menu commands);
* ``fileWrites``: files opened for writing or written, ``saveAs`` and exports
  (``remove``/``copy``/``rename`` are also artwork methods and are not counted);
* ``dynamic``: ``eval``, ``$.evalFile``, ``Function``, ``#include`` /
  ``//@include`` and computed calls (``obj[expr](...)``), which are reported,
  never resolved;
* ``otherDocuments``: references to documents other than the active one;
* ``es3``: syntax newer than ES3 (and the ES3 lint's ``Map``/``Set`` rule).

The check is advisory: it does not make a script read-only or atomic, and it
does not affect editing ownership. A call through an alias or a helper is not
seen; that is why the report says what it does not observe.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

VERSION = 1

_PUNCT = sorted(["{", "}", "(", ")", "[", "]", ";", ",", "<", ">", "<=", ">=", "==", "!=", "===", "!==",
                 "+", "-", "*", "%", "++", "--", "<<", ">>", ">>>", "&", "|", "^", "!", "~", "&&", "||",
                 "?", ":", "=", "+=", "-=", "*=", "%=", "<<=", ">>=", ">>>=", "&=", "|=", "^=", "/", "/=",
                 ".", "=>", "...", "**", "**=", "?.", "??", "??="], key=len, reverse=True)
_REGEX_AFTER_WORDS = {"return", "typeof", "case", "in", "of", "new", "delete", "void", "throw", "instanceof",
                      "do", "else"}
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUMBER = re.compile(r"0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


@dataclass(frozen=True)
class Token:
    kind: str   # ident | string | template | number | punct | regex | include
    value: str
    line: int


def tokenize(source: str) -> List[Token]:
    tokens: List[Token] = []
    i, line, n = 0, 1, len(source)

    def regex_allowed() -> bool:
        prev = tokens[-1] if tokens else None
        if prev is None:
            return True
        if prev.kind == "punct":
            return prev.value not in (")", "]", "}")
        return prev.kind == "ident" and prev.value in _REGEX_AFTER_WORDS

    while i < n:
        c = source[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v﻿ ":
            i += 1
            continue
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            comment = source[i + 2:end].strip()
            if comment.startswith("@include"):
                tokens.append(Token("include", comment, line))
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            line += source.count("\n", i, end)
            i = end
            continue
        if c == "#" and source.startswith("#include", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            tokens.append(Token("include", source[i:end].strip(), line))
            i = end
            continue
        if c in "'\"":
            j, value = i + 1, []
            while j < n and source[j] != c and source[j] != "\n":
                if source[j] == "\\" and j + 1 < n:
                    value.append(source[j:j + 2])
                    j += 2
                    continue
                value.append(source[j])
                j += 1
            tokens.append(Token("string", "".join(value), line))
            i = j + 1
            continue
        if c == "`":
            j = i + 1
            while j < n and source[j] != "`":
                j += 2 if source[j] == "\\" else 1
            line += source.count("\n", i, j)
            tokens.append(Token("template", source[i + 1:j], line))
            i = j + 1
            continue
        if c == "/" and regex_allowed():
            j, in_class = i + 1, False
            while j < n and source[j] != "\n":
                ch = source[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    break
                j += 1
            j += 1
            while j < n and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            tokens.append(Token("regex", source[i:j], line))
            i = j
            continue
        match = _IDENT.match(source, i)
        if match:
            tokens.append(Token("ident", match.group(), line))
            i = match.end()
            continue
        if c.isdigit() or (c == "." and i + 1 < n and source[i + 1].isdigit()):
            match = _NUMBER.match(source, i)
            tokens.append(Token("number", match.group(), line))
            i = match.end()
            continue
        for punct in _PUNCT:
            if source.startswith(punct, i):
                tokens.append(Token("punct", punct, line))
                i += len(punct)
                break
        else:
            tokens.append(Token("punct", c, line))
            i += 1
    return tokens


_UNKNOWN_STEP_METHODS = {"exportFile", "embed", "doScript", "executeMenuCommand", "imageCapture"}
_UNKNOWN_STEP_COLLECTIONS = {"symbols", "swatches", "swatchGroups", "spots", "gradients", "layers",
                             "graphicStyles", "brushes"}
# Only calls that are file writes whatever the receiver: remove(), copy() and
# rename() are also page-item and layer methods, and the receiver's type is not
# known statically, so they are not counted.
_FILE_WRITE_METHODS = {"write", "writeln", "saveAs", "exportFile", "exportPDFPresetFile", "imageCapture"}


def analyze(source: str) -> Dict[str, object]:
    """The advisory report for one script."""
    tokens = tokenize(source)
    report: Dict[str, list] = {"es3": [], "menuCommands": [], "unknownUndoSteps": [], "fileWrites": [],
                               "dynamic": [], "otherDocuments": []}
    dynamic_menu = 0

    def at(k: int) -> Optional[Token]:
        return tokens[k] if 0 <= k < len(tokens) else None

    def is_p(k: int, value: str) -> bool:
        token = at(k)
        return token is not None and token.kind == "punct" and token.value == value

    def is_i(k: int, value: str) -> bool:
        token = at(k)
        return token is not None and token.kind == "ident" and token.value == value

    def note(key: str, what: str, token: Token) -> None:
        report[key].append({"construct" if key == "es3" else "call": what, "line": token.line})

    for k, token in enumerate(tokens):
        prev_dot = is_p(k - 1, ".")
        # -- syntax newer than ES3 (and the lint's Map/Set rule) ---------------
        if token.kind == "template":
            note("es3", "template literal", token)
        elif token.kind == "punct" and token.value in ("=>", "...", "**", "**=", "?.", "??", "??="):
            note("es3", {"=>": "arrow function", "...": "spread or rest"}.get(token.value, token.value), token)
        elif token.kind == "ident" and not prev_dot:
            following = at(k + 1)
            if token.value == "const":
                note("es3", "const", token)
            elif token.value == "let" and following is not None and (
                    following.kind == "ident" or (following.kind == "punct" and following.value in "[{")):
                note("es3", "let", token)
            elif token.value == "class" and following is not None and following.kind == "ident":
                note("es3", "class", token)
            elif token.value in ("Map", "Set", "WeakMap", "Promise", "Symbol", "Proxy") and is_i(k - 1, "new"):
                note("es3", "new " + token.value, token)
            elif token.value == "of" and _inside_for_head(tokens, k):
                note("es3", "for...of", token)
            elif token.value in ("async", "await", "yield") and following is not None and following.kind == "ident":
                note("es3", token.value, token)
        # -- includes and dynamic code ---------------------------------------
        if token.kind == "include":
            note("dynamic", token.value, token)
        if token.kind == "ident" and is_p(k + 1, "("):
            if token.value == "eval" and not prev_dot:
                note("dynamic", "eval", token)
            elif token.value == "evalFile" and prev_dot:
                note("dynamic", "$.evalFile", token)
            elif token.value == "Function" and not prev_dot:
                note("dynamic", "Function constructor", token)
        if token.kind == "punct" and token.value == "]" and is_p(k + 1, "("):
            note("dynamic", "computed call", token)
        # -- method calls ---------------------------------------------------------
        if token.kind == "ident" and prev_dot and is_p(k + 1, "("):
            owner = at(k - 2)
            owner_name = owner.value if owner is not None and owner.kind == "ident" else None
            if token.value == "executeMenuCommand":
                argument, closing = at(k + 2), at(k + 3)
                if argument is not None and argument.kind == "string" and closing is not None and \
                        closing.kind == "punct" and closing.value in (")", ","):
                    report["menuCommands"].append({"command": argument.value, "line": token.line})
                else:
                    dynamic_menu += 1
            if token.value in _UNKNOWN_STEP_METHODS:
                note("unknownUndoSteps", token.value, token)
            if token.value == "add" and owner_name in _UNKNOWN_STEP_COLLECTIONS:
                note("unknownUndoSteps", owner_name + ".add", token)
            if token.value == "open" and _opens_for_writing(tokens, k):
                note("fileWrites", "open for writing", token)
            elif token.value in _FILE_WRITE_METHODS and token.value != "executeMenuCommand":
                note("fileWrites", token.value, token)
            if owner_name == "documents" and token.value in ("getByName", "add"):
                note("otherDocuments", "documents." + token.value, token)
            if token.value == "activate" and owner_name not in ("artboards",):
                note("otherDocuments", "activate", token)
        if token.kind == "ident" and token.value == "documents" and is_p(k + 1, "["):
            note("otherDocuments", "documents[...]", token)
        if token.kind == "ident" and token.value == "open" and prev_dot and is_i(k - 2, "app"):
            note("otherDocuments", "app.open", token)
    report["dynamicMenuCommands"] = dynamic_menu
    out: Dict[str, object] = {"version": VERSION, **{k: v for k, v in report.items()}}
    out["notObserved"] = _not_observed(report, dynamic_menu)
    out["es3Refusal"] = bool(report["es3"])
    return out


def _inside_for_head(tokens: List[Token], k: int) -> bool:
    depth = 0
    for j in range(k - 1, max(-1, k - 12), -1):
        token = tokens[j]
        if token.kind == "punct" and token.value == ")":
            depth += 1
        elif token.kind == "punct" and token.value == "(":
            if depth == 0:
                return j > 0 and tokens[j - 1].kind == "ident" and tokens[j - 1].value == "for"
            depth -= 1
    return False


def _opens_for_writing(tokens: List[Token], k: int) -> bool:
    argument = tokens[k + 2] if k + 2 < len(tokens) else None
    return argument is not None and argument.kind == "string" and argument.value[:1].lower() in ("w", "a", "e")


def _not_observed(report: Dict[str, list], dynamic_menu: int) -> List[str]:
    notes = []
    if report["menuCommands"] or dynamic_menu:
        notes.append("menu commands: their effects and undo steps are not observed")
    if report["unknownUndoSteps"]:
        notes.append("calls whose undo behaviour is not natively qualified")
    if report["fileWrites"]:
        notes.append("files written outside the document")
    if report["dynamic"]:
        notes.append("dynamically evaluated or included code is not analysed")
    if report["otherDocuments"]:
        notes.append("documents other than the active one")
    return notes
