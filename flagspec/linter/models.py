from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class LintFinding(BaseModel):
    rule_id: Literal["FS001", "FS002", "FS003", "FS004", "FS005"]
    severity: Literal["error", "warning"] = "error"
    file: str
    line: int
    column: int = 1
    symbol: str = ""
    message: str
    fix_hint: str
    provable: bool = False


class FlagsmithManifest(BaseModel):
    active_experiment_flags: set[str] = Field(default_factory=set)
    metric_events: set[str] = Field(default_factory=set)
    unkeyed_variations: list[tuple[str, str]] = Field(default_factory=list)  # (flag, value)

    @classmethod
    def from_raw(cls, data: dict) -> "FlagsmithManifest":
        exp_flags: set[str] = set()
        metric_events: set[str] = set()
        unkeyed: list[tuple[str, str]] = []

        features_by_id = {f["id"]: f for f in data.get("features", []) if "id" in f}
        for f in data.get("features", []):
            fname = f.get("name", "")
            for opt in f.get("multivariate_options", []):
                weight = opt.get("default_percentage_allocation", 0) or 0
                if weight > 0 and not opt.get("key"):
                    unkeyed.append((fname, str(opt.get("string_value", "<unknown>"))))

        for m in data.get("metrics", []):
            ev = (m.get("definition") or {}).get("event")
            if ev:
                metric_events.add(ev)

        for exp in data.get("experiments", []):
            status = str(exp.get("status", "")).lower()
            if status in {"running", "created", "started", "active", ""}:
                feat = exp.get("feature")
                if isinstance(feat, int) and feat in features_by_id:
                    exp_flags.add(features_by_id[feat]["name"])
                elif isinstance(feat, str):
                    exp_flags.add(feat)
                elif exp.get("feature_name"):
                    exp_flags.add(exp["feature_name"])

        return cls(
            active_experiment_flags=exp_flags,
            metric_events=metric_events,
            unkeyed_variations=unkeyed,
        )


class LintReport(BaseModel):
    files_scanned: int
    findings: list[LintFinding] = Field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(f.severity == "error" for f in self.findings)

    def to_github_annotations(self) -> str:
        lines: list[str] = []
        for f in self.findings:
            level = "error" if f.severity == "error" else "warning"
            lines.append(
                f"::{level} file={f.file},line={f.line},col={f.column},title={f.rule_id}::"
                f"{f.message} Fix: {f.fix_hint}"
            )
        return "\n".join(lines)

    def to_markdown(self) -> str:
        if not self.findings:
            return f"### ✅ FlagSpec passed ({self.files_scanned} files scanned, 0 issues)\n"
        rows = [
            f"### ❌ FlagSpec detected {len(self.findings)} experiment wiring issue(s)\n",
            "| Rule | Location | Problem | Fix |",
            "| :--- | :--- | :--- | :--- |",
        ]
        for f in self.findings:
            rows.append(
                f"| `{f.rule_id}` | `{f.file}:{f.line}` | {f.message} | {f.fix_hint} |"
            )
        return "\n".join(rows) + "\n"