from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import tree_sitter_python as tspython
import tree_sitter_typescript as tstypescript
from tree_sitter import Language, Node, Parser

from .models import FlagsmithManifest, LintFinding, LintReport

PY_LANG = Language(tspython.language())
TS_LANG = Language(tstypescript.language_typescript())
TSX_LANG = Language(tstypescript.language_tsx())

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}


@dataclass
class ExtractedCall:
    kind: str  # exposure_eval | non_exp_eval | track_event | flush | client_init
    method: str
    line: int
    col: int
    scope_id: str
    flag_name: str | None = None
    event_name: str | None = None
    identifier_expr: str | None = None
    has_enable_events: bool | None = None
    has_immediate_buffer: bool = False


def _node_text(node: Node | None, src: bytes) -> str:
    if node is None:
        return ""
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _strip_quotes(raw: str) -> str | None:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] in ("'", '"', "`") and raw[-1] == raw[0]:
        if "${" in raw:
            return None
        return raw[1:-1]
    return None


def _walk(node: Node) -> Iterable[Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


# ----------------------------------------------------------------------
# Python Tree-sitter Analyzer
# ----------------------------------------------------------------------
def _analyze_python(path: Path, src: bytes, manifest: FlagsmithManifest) -> list[LintFinding]:
    parser = Parser(PY_LANG)
    tree = parser.parse(src)
    findings: list[LintFinding] = []
    calls: list[ExtractedCall] = []
    exits_per_scope: dict[str, list[int]] = {}

    def walk_scope(node: Node, scope: str) -> None:
        if node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            fn_name = _node_text(name_node, src) or "<anon>"
            scope = f"{scope}.{fn_name}"

        if node.type == "call":
            fn_node = node.child_by_field_name("function")
            fn_text = _node_text(fn_node, src)
            method = fn_text.split(".")[-1]
            args_node = node.child_by_field_name("arguments")
            pos_args: list[Node] = []
            kw_args: dict[str, Node] = {}
            if args_node:
                for ch in args_node.named_children:
                    if ch.type == "keyword_argument":
                        k = _node_text(ch.child_by_field_name("name"), src)
                        v = ch.child_by_field_name("value")
                        if v is not None:
                            kw_args[k] = v
                    else:
                        pos_args.append(ch)

            line, col = node.start_point[0] + 1, node.start_point[1] + 1

            if method == "Flagsmith":
                ev_node = kw_args.get("enable_events")
                has_ev = _node_text(ev_node, src) == "True" if ev_node else False
                ep_node = kw_args.get("event_processor_config")
                immediate = "max_buffer_items=1" in _node_text(ep_node, src)
                calls.append(
                    ExtractedCall(
                        kind="client_init",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        has_enable_events=has_ev,
                        has_immediate_buffer=immediate,
                    )
                )
            elif method in {"get_experiment_flag", "track_exposure_event"}:
                flag_val = _strip_quotes(
                    _node_text(kw_args.get("feature_name") or (pos_args[0] if pos_args else None), src)
                )
                id_node = kw_args.get("identifier") or (pos_args[1] if len(pos_args) > 1 else None)
                calls.append(
                    ExtractedCall(
                        kind="exposure_eval",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        flag_name=flag_val,
                        identifier_expr=_node_text(id_node, src) or None,
                    )
                )
            elif method in {"is_feature_enabled", "get_feature_value"}:
                flag_val = _strip_quotes(
                    _node_text(kw_args.get("feature_name") or (pos_args[0] if pos_args else None), src)
                )
                calls.append(
                    ExtractedCall(
                        kind="non_exp_eval",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        flag_name=flag_val,
                    )
                )
            elif method == "track_event":
                ev_val = _strip_quotes(
                    _node_text(kw_args.get("event_name") or (pos_args[0] if pos_args else None), src)
                )
                id_node = kw_args.get("identifier") or (pos_args[1] if len(pos_args) > 1 else None)
                calls.append(
                    ExtractedCall(
                        kind="track_event",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        event_name=ev_val,
                        identifier_expr=_node_text(id_node, src) or None,
                    )
                )
            elif method in {"close", "flush", "flush_events"}:
                calls.append(
                    ExtractedCall(
                        kind="flush", method=method, line=line, col=col, scope_id=scope
                    )
                )
            elif fn_text in {"sys.exit", "os._exit", "exit"}:
                exits_per_scope.setdefault(scope, []).append(line)

        for child in node.children:
            walk_scope(child, scope)

    walk_scope(tree.root_node, "<module>")
    findings.extend(_evaluate_calls(path, calls, exits_per_scope, manifest, lang="python"))
    return findings


# ----------------------------------------------------------------------
# TypeScript / TSX Tree-sitter Analyzer
# ----------------------------------------------------------------------
def _analyze_typescript(
    path: Path, src: bytes, manifest: FlagsmithManifest, is_tsx: bool
) -> list[LintFinding]:
    parser = Parser(TSX_LANG if is_tsx else TS_LANG)
    tree = parser.parse(src)
    calls: list[ExtractedCall] = []
    exits_per_scope: dict[str, list[int]] = {}

    def walk_scope(node: Node, scope: str) -> None:
        if node.type in {"function_declaration", "method_definition"}:
            name_node = node.child_by_field_name("name")
            fn_name = _node_text(name_node, src) or "<anon>"
            scope = f"{scope}.{fn_name}"
        elif node.type == "arrow_function":
            scope = f"{scope}.<arrow@{node.start_point[0] + 1}>"

        if node.type == "call_expression":
            fn_node = node.child_by_field_name("function")
            fn_text = _node_text(fn_node, src)
            method = fn_text.split(".")[-1]
            args_node = node.child_by_field_name("arguments")
            args = [c for c in (args_node.named_children if args_node else [])]
            line, col = node.start_point[0] + 1, node.start_point[1] + 1

            if method == "init" and "flagsmith" in fn_text.lower():
                cfg = _node_text(args[0], src) if args else ""
                has_ev = "enableEvents: true" in cfg or "enableEvents:true" in cfg
                immediate = "maxBuffer: 1" in cfg or "maxBuffer:1" in cfg
                calls.append(
                    ExtractedCall(
                        kind="client_init",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        has_enable_events=has_ev,
                        has_immediate_buffer=immediate,
                    )
                )
            elif method in {"getExperimentFlag", "trackExposureEvent"}:
                flag_val = _strip_quotes(_node_text(args[0], src)) if args else None
                id_expr = _node_text(args[1], src) if len(args) > 1 else None
                calls.append(
                    ExtractedCall(
                        kind="exposure_eval",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        flag_name=flag_val,
                        identifier_expr=id_expr,
                    )
                )
            elif method in {"hasFeature", "getValue"}:
                flag_val = _strip_quotes(_node_text(args[0], src)) if args else None
                calls.append(
                    ExtractedCall(
                        kind="non_exp_eval",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        flag_name=flag_val,
                    )
                )
            elif method == "trackEvent":
                ev_val = _strip_quotes(_node_text(args[0], src)) if args else None
                id_expr = None
                if len(args) > 1:
                    # trackEvent(name, { identifier: userId }) or trackEvent(name, userId)
                    raw_arg = _node_text(args[1], src)
                    if "identifier" in raw_arg and ":" in raw_arg:
                        for part in raw_arg.strip("{}").split(","):
                            if "identifier" in part and ":" in part:
                                id_expr = part.split(":", 1)[1].strip()
                    else:
                        id_expr = raw_arg
                calls.append(
                    ExtractedCall(
                        kind="track_event",
                        method=method,
                        line=line,
                        col=col,
                        scope_id=scope,
                        event_name=ev_val,
                        identifier_expr=id_expr,
                    )
                )
            elif method in {"flushEvents", "close"}:
                calls.append(
                    ExtractedCall(
                        kind="flush", method=method, line=line, col=col, scope_id=scope
                    )
                )
            elif fn_text in {"process.exit"}:
                exits_per_scope.setdefault(scope, []).append(line)

        for child in node.children:
            walk_scope(child, scope)

    walk_scope(tree.root_node, "<module>")
    return _evaluate_calls(path, calls, exits_per_scope, manifest, lang="typescript")


# ----------------------------------------------------------------------
# Shared Rule Evaluator (FS001 - FS005)
# ----------------------------------------------------------------------
def _evaluate_calls(
    path: Path,
    calls: list[ExtractedCall],
    exits_per_scope: dict[str, list[int]],
    manifest: FlagsmithManifest,
    lang: str,
) -> list[LintFinding]:
    findings: list[LintFinding] = []
    file_str = path.as_posix()

    # Group exposures & track_events per scope for FS002 dataflow matching
    exposures_by_scope: dict[str, list[ExtractedCall]] = {}
    tracks_by_scope: dict[str, list[ExtractedCall]] = {}
    flushes_global = [c for c in calls if c.kind == "flush"]
    inits = [c for c in calls if c.kind == "client_init"]

    for c in calls:
        if c.kind == "exposure_eval":
            exposures_by_scope.setdefault(c.scope_id, []).append(c)
        elif c.kind == "track_event":
            tracks_by_scope.setdefault(c.scope_id, []).append(c)

    # FS002: Missing identifier OR mismatched identifier between exposure & conversion
    for c in calls:
        if c.kind == "exposure_eval":
            if not c.identifier_expr or c.identifier_expr in {"None", "null", "undefined", '""', "''"}:
                findings.append(
                    LintFinding(
                        rule_id="FS002",
                        file=file_str,
                        line=c.line,
                        column=c.col,
                        symbol=c.method,
                        message=(
                            f"`{c.method}` called without a user identifier; Flagsmith cannot enroll "
                            "unidentified requests in experiments or join conversions."
                        ),
                        fix_hint=f"Pass a stable user/session `identifier` to `{c.method}(...)`.",
                        provable=True,
                    )
                )

    for scope, tracks in tracks_by_scope.items():
        exps = exposures_by_scope.get(scope, [])
        if not exps:
            continue
        exp_ids = {e.identifier_expr for e in exps if e.identifier_expr}
        for t in tracks:
            if t.identifier_expr and exp_ids and t.identifier_expr not in exp_ids:
                expected = ", ".join(sorted(exp_ids))
                findings.append(
                    LintFinding(
                        rule_id="FS002",
                        file=file_str,
                        line=t.line,
                        column=t.col,
                        symbol=t.method,
                        message=(
                            f"Identifier mismatch in `{scope}`: `{t.method}` passes `{t.identifier_expr}` "
                            f"but `{exps[0].method}` used `{expected}` — conversions will not attribute."
                        ),
                        fix_hint=f"Use the exact same identifier `{expected}` in `{t.method}(...)`.",
                        provable=True,
                    )
                )

    # FS003: Non-experiment flag evaluation on an active experiment flag
    for c in calls:
        if c.kind == "non_exp_eval" and c.flag_name in manifest.active_experiment_flags:
            replacement = "get_experiment_flag" if lang == "python" else "getExperimentFlag"
            findings.append(
                LintFinding(
                    rule_id="FS003",
                    file=file_str,
                    line=c.line,
                    column=c.col,
                    symbol=c.flag_name or c.method,
                    message=(
                        f"`{c.method}('{c.flag_name}')` evaluates an active experiment flag "
                        "without recording `$flag_exposure` events."
                    ),
                    fix_hint=f"Switch to `{replacement}('{c.flag_name}', identifier=...)`.",
                    provable=True,
                )
            )

    # FS004: Metric event name / case mismatch
    if manifest.metric_events:
        lower_map = {m.lower(): m for m in manifest.metric_events}
        for c in calls:
            if c.kind == "track_event" and c.event_name:
                if c.event_name not in manifest.metric_events:
                    close = lower_map.get(c.event_name.lower())
                    detail = (
                        f" (case mismatch with metric event `{close}`)"
                        if close
                        else f" (known metrics: {sorted(manifest.metric_events)})"
                    )
                    findings.append(
                        LintFinding(
                            rule_id="FS004",
                            file=file_str,
                            line=c.line,
                            column=c.col,
                            symbol=c.event_name,
                            message=(
                                f"`{c.method}('{c.event_name}')` does not match any Flagsmith metric"
                                f"{detail}; Flagsmith metric matching is case-sensitive."
                            ),
                            fix_hint=f"Rename event to `{close}`." if close else "Register matching metric in Flagsmith.",
                            provable=True,
                        )
                    )

    # FS005: Process / short-lived script exits without flushing buffered events
    tracks_or_exposures = [c for c in calls if c.kind in {"exposure_eval", "track_event"}]
    if tracks_or_exposures:
        has_immediate = any(i.has_immediate_buffer for i in inits)
        if not has_immediate and not flushes_global:
            # Flag explicit exits or CLI entrypoints (`main` / module-level scripts)
            for scope, exit_lines in exits_per_scope.items():
                for ln in exit_lines:
                    flush_hint = "client.close()" if lang == "python" else "await flagsmith.flushEvents()"
                    findings.append(
                        LintFinding(
                            rule_id="FS005",
                            file=file_str,
                            line=ln,
                            column=1,
                            symbol=scope,
                            message=(
                                f"Process exit at line {ln} after tracking Flagsmith events without flushing "
                                "buffered events; buffered exposures/conversions will be dropped."
                            ),
                            fix_hint=f"Call `{flush_hint}` before exit or set immediate buffer flushing.",
                            provable=True,
                        )
                    )
            if any(c.scope_id in {"<module>", "<module>.main"} for c in tracks_or_exposures) and not exits_per_scope:
                last_ev = tracks_or_exposures[-1]
                flush_hint = "client.close()" if lang == "python" else "await flagsmith.flushEvents()"
                findings.append(
                    LintFinding(
                        rule_id="FS005",
                        severity="warning",
                        file=file_str,
                        line=last_ev.line,
                        column=last_ev.col,
                        symbol=last_ev.scope_id,
                        message=(
                            f"Short-lived script/entrypoint `{last_ev.scope_id}` emits Flagsmith events "
                            "without calling `close()` / `flushEvents()`."
                        ),
                        fix_hint=f"Call `{flush_hint}` before returning/exiting.",
                        provable=True,
                    )
                )

    return findings


def lint_paths(paths: list[Path], manifest: FlagsmithManifest) -> LintReport:
    files: list[Path] = []
    for root in paths:
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            for p in root.rglob("*"):
                if any(part in SKIP_DIRS for part in p.parts):
                    continue
                if p.suffix in {".py", ".ts", ".tsx"} and p.is_file():
                    files.append(p)

    findings: list[LintFinding] = []
    # FS001: Check Flagsmith manifest itself for unkeyed active variations
    for flag_name, val in manifest.unkeyed_variations:
        findings.append(
            LintFinding(
                rule_id="FS001",
                file="flagsmith-manifest",
                line=1,
                column=1,
                symbol=flag_name,
                message=(
                    f"Flag `{flag_name}` has variation `{val}` with weight > 0 and empty `key`; "
                    "Flagsmith records zero exposures for unkeyed variations."
                ),
                fix_hint="Assign a unique non-empty `key` via Flagsmith mv-options.",
                provable=False,
            )
        )

    for f in sorted(set(files)):
        src = f.read_bytes()
        if f.suffix == ".py":
            findings.extend(_analyze_python(f, src, manifest))
        elif f.suffix in {".ts", ".tsx"}:
            findings.extend(_analyze_typescript(f, src, manifest, is_tsx=(f.suffix == ".tsx")))

    return LintReport(files_scanned=len(set(files)), findings=findings)