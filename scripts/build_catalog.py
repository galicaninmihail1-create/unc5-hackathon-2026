"""Freeze the input contracts used by the interactive chapter forms from this exact backend."""

import json
from pathlib import Path

from backend.api import defense_models, governance_models
from backend.main import app

base = Path(__file__).resolve().parents[1]
spec = app.openapi()
defs = spec["components"]["schemas"]
selected = {}
writes = {}


def collect(v):
    if isinstance(v, dict):
        if "$ref" in v:
            name = v["$ref"].split("/")[-1]
            if name not in selected:
                selected[name] = defs[name]
                collect(defs[name])
        else:
            for item in v.values():
                collect(item)
    elif isinstance(v, list):
        for item in v:
            collect(item)


ops = json.loads((base / "frontend/src/actions.json").read_text())
for entries in ops.values():
    for _title, verb, path, *_opts in entries:
        if verb in ("GET", "DOWNLOAD", "TASKS", "DEFENSE", "DECISION", "UPLOAD"):
            continue
        schema = (
            spec["paths"]["/api/v1/projects/{project_id}" + path][verb.lower()]
            .get("requestBody", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        collect(schema)
        writes[verb + " " + path] = schema
for kind, cls in {
    "mode": governance_models.GovernanceModeChange,
    "delegate": governance_models.GovernanceGrant,
    "declare_readiness": defense_models.ReadinessStatement,
    "record_result": defense_models.ActualResultWrite,
    "record_defense": defense_models.DefenseAttestation,
    "submit_project": defense_models.DefenseSubmission,
    "finalize_project": defense_models.ProjectOutcomeWrite,
    "defense_format": defense_models.DefenseFormatWrite,
}.items():
    s = cls.model_json_schema(ref_template="#/components/schemas/{model}")
    selected.update(s.pop("$defs", {}))
    writes[kind] = s
(base / "frontend/src/contracts.json").write_text(
    json.dumps({"ops": writes, "defs": selected}, ensure_ascii=False, separators=(",", ":"))
)
