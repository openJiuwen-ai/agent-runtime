# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Validate declarations against the live Memory host contract, without adding defaults."""
import math
import re

from fastapi import HTTPException

# Stable template reference keys used by the DB and template cascade, independent
# of the editable property name and of the host's display groups.
TEMPLATES = {"llm_template_id": "model_template", "embedder_template_id": "embedding_template"}
BINDINGS = {table: key for key, table in TEMPLATES.items()}


def binding_fields(fields):
    return {name: BINDINGS[meta["binding"]] for name, meta in fields.items() if meta.get("binding")}


def usable_schema(doc):
    fields = doc.get("properties") if isinstance(doc, dict) else None
    if not isinstance(fields, dict) or not fields:
        return False
    paths, bindings = set(), set()
    for meta in fields.values():
        if not isinstance(meta, dict) or meta.get("type") not in ("integer", "number", "boolean", "string", "array"):
            return False
        path, binding = meta.get("native_path"), meta.get("binding")
        if not isinstance(path, str) or not path.startswith("memory_api.") or path in paths:
            return False
        paths.add(path)
        if binding:
            if binding not in BINDINGS or binding in bindings or meta["type"] != "string":
                return False
            bindings.add(binding)
    return True


def _valid_number(value, meta):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if meta["type"] == "integer" and not isinstance(value, int):
        return False
    if "minimum" in meta and value < meta["minimum"]:
        return False
    if "maximum" in meta and value > meta["maximum"]:
        return False
    if "exclusiveMinimum" in meta and value <= meta["exclusiveMinimum"]:
        return False
    if "exclusiveMaximum" in meta and value >= meta["exclusiveMaximum"]:
        return False
    return True


def _valid_string(value, meta):
    if not isinstance(value, str):
        return False
    if "minLength" in meta and len(value) < meta["minLength"]:
        return False
    if "maxLength" in meta and len(value) > meta["maxLength"]:
        return False
    pattern = meta.get("pattern")
    if pattern is not None:
        try:
            if re.search(pattern, value) is None:
                return False
        except re.error:
            return False
    return True


def _valid_array(value, meta):
    if not isinstance(value, list):
        return False
    if "minItems" in meta and len(value) < meta["minItems"]:
        return False
    if "maxItems" in meta and len(value) > meta["maxItems"]:
        return False
    item_meta = meta.get("items")
    if isinstance(item_meta, dict):
        return all(valid_value(item, item_meta) for item in value)
    return True


def valid_value(value, meta):
    kind = meta.get("type")
    if kind == "boolean":
        matched = isinstance(value, bool)
    elif kind in ("integer", "number"):
        matched = _valid_number(value, meta)
    elif kind == "string":
        matched = _valid_string(value, meta)
    elif kind == "array":
        matched = _valid_array(value, meta)
    else:
        return False
    if not matched:
        return False
    if "enum" in meta:
        for option in meta["enum"]:
            if value == option and isinstance(value, bool) == isinstance(option, bool):
                return True
        return False
    return True


def validate_spec(spec, fields, advanced=None, *, pod=None, native=False):
    spec = dict(spec)
    if "storage" in spec or "storage_backend" in spec:
        raise HTTPException(422, "STORAGE_CHANGE_NOT_SUPPORTED")
    if advanced is not None:
        if (not isinstance(advanced, dict) or advanced.keys() & spec.keys()
                or any(fields.get(k, {}).get("display") != "advanced" for k in advanced)):
            raise HTTPException(400, "INVALID_ADVANCED_FIELD")
        spec.update(advanced)
    invalid = [k for k, v in spec.items() if k not in fields or not valid_value(v, fields[k])]
    if invalid:
        if native:
            paths = sorted(fields[key]["native_path"] for key in invalid)
            raise HTTPException(400, {"code": "INVALID_MEMORY_FIELD", "paths": paths})
        raise HTTPException(400, "INVALID_MEMORY_FIELD")
    if pod is not None:
        if not spec:
            raise HTTPException(400, "INVALID_POD_OVERRIDE")
        for key in spec:
            meta = fields[key]
            needs_stable_pod = meta.get("apply") == "restart_required" and pod["ephemeral"]
            if not meta.get("pod_override") or meta.get("binding") == "embedding_template" or needs_stable_pod:
                raise HTTPException(400, "INVALID_POD_OVERRIDE")
    return spec
