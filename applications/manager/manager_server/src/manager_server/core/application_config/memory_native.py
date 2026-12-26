# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Read-only conversion from native Memory configuration to a cluster declaration."""
import yaml
from fastapi import HTTPException
from sqlalchemy import select

from manager_server.core.application_config.memory_fields import binding_fields, validate_spec
from manager_server.core.application_config.memory_service import (
    TEMPLATES,
    MemoryService,
    embedding_dimension,
)

SECURITY = "memory_api.security.default.params."
# Model options are supplied by the selected template. Only identity is used for lookup.
MODEL_FIELDS = {"model", "base_url", "api_key", "provider", "target", "timeout", "ssl_verify",
                "ssl_ca_cert", "temperature", "enable_thinking", "max_batch", "dim", "dimension", "dimensions"}


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=True)
        if len(mapping) != len(node.value) or not all(isinstance(k, str) for k in mapping):
            raise yaml.YAMLError()
        return mapping


def _load(content):
    try:
        loader = _Loader(content)
        try:
            doc = loader.get_single_data()
        finally:
            loader.dispose()
    except (yaml.YAMLError, ValueError, RecursionError):
        raise HTTPException(400, "INVALID_MEMORY_CONFIG") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("memory_api"), dict):
        raise HTTPException(400, "INVALID_MEMORY_CONFIG")
    return doc


def _model_field(path):
    for key in TEMPLATES:
        kind = key.removesuffix("_template_id")
        component = f"memory_api.{kind}.default"
        if path in (component, component + ".target"):
            return key, "target"
        prefix = f"memory_api.globals.{kind}_"
        if path.startswith(prefix):
            name = path[len(prefix):]
        elif path.startswith(component + ".params."):
            name = path.removeprefix(component + ".params.").removeprefix(kind + "_")
        else:
            continue
        if name in MODEL_FIELDS:
            return key, "dimension" if name in {"dimensions", "dim"} else name
    return None


def _same(value, default):
    if isinstance(value, dict) and isinstance(default, dict):
        return value.keys() == default.keys() and all(_same(v, default[k]) for k, v in value.items())
    if isinstance(value, list) and isinstance(default, list):
        return len(value) == len(default) and all(_same(a, b) for a, b in zip(value, default))
    if type(value) in (float, int) and type(default) in (float, int):
        return value == default
    return type(value) is type(default) and value == default


def _paths(doc, fields):
    """Resolve inline and named instances. Globals are fallbacks, never implicit defaults."""
    paths = {meta["native_path"]: key for key, meta in fields.items()}
    if "rerank_enabled" in fields:
        paths["memory_api.retriever.default.params.rerank_enabled"] = "rerank_enabled"
    for path, key in list(paths.items()):
        if ".params." in path:
            paths.setdefault("memory_api.globals." + path.rsplit(".", 1)[1], key)
    aliases, references = {}, set()
    retriever = "default"
    api = doc["memory_api"]
    for kind, parent in (("workload_guard", "security"), ("rate_limiter", "security"),
                         ("retriever", "engine"), ("llm", "engine"), ("embedder", "engine")):
        inline = SECURITY + kind if parent == "security" else f"memory_api.{kind}.default"
        if parent == "security":
            aliases["memory_api." + kind] = inline
        node = api.get(parent)
        for part in ("default", "params", kind):
            node = node.get(part) if isinstance(node, dict) else None
        ref = f"memory_api.{parent}.default.params.{kind}"
        if kind == "retriever" and isinstance(node, dict):
            retriever = None
            aliases[ref] = inline
            references.add(ref)
        elif isinstance(node, str) and node:
            instances = api.get(kind)
            if not isinstance(instances, dict) or node not in instances:
                continue
            if kind == "retriever":
                retriever = node
            aliases[f"memory_api.{kind}.{node}"] = inline
            references.add(ref)
    return paths, aliases, references, retriever


def _classify(doc, schema):
    fields = schema["properties"]
    paths, aliases, references, retriever = _paths(doc, fields)
    defaults = dict(schema.get("system_defaults", {}))
    # A named or inline dependency can be nested in an otherwise untouched image subtree.
    # Compare its siblings with their native defaults, never skip the whole parent.
    for ref in references:
        parts = ref.split(".")
        if _same(doc["memory_api"].get(parts[1]), defaults.get(".".join(parts[:2]))):
            continue
        for i in range(1, len(parts)):
            parent = ".".join(parts[:i])
            if isinstance(defaults.get(parent), dict):
                defaults.update({parent + "." + k: v for k, v in defaults.pop(parent).items()})
    deployment = set(schema.get("deployment_paths", []))
    spec, connections, errors, priority = {}, {}, {}, {}
    skipped, blocked, template_paths, ignored = [], [], [], []

    def assign(values, key, value, path, binding=None):
        rank = 0 if path.startswith("memory_api.globals.") else 1
        previous = priority.get((binding, key), -1)
        if previous == rank and not _same(values[key], value):
            errors[path] = "conflicting_values"
        elif rank > previous:
            values[key] = value
            priority[binding, key] = rank

    def visit(path, value):
        canonical = path
        for prefix, replacement in aliases.items():
            if path == prefix or path.startswith(prefix + "."):
                canonical = replacement + path[len(prefix):]
        if canonical in paths:
            assign(spec, paths[canonical], value, path)
            return
        model = _model_field(canonical)
        if model and not isinstance(value, dict):
            key, name = model
            if name == "target" and canonical in defaults and _same(value, defaults[canonical]):
                ignored.append(path)
                return
            connection = connections.setdefault(key, {})
            if name == "api_key":
                blocked.append(path)
            else:
                assign(connection, name, value, path, key)
            template_paths.append(path)
            return
        named = path in references and isinstance(value, str)
        if (named or canonical in deployment
                or canonical in (SECURITY + "workload_guard.target", SECURITY + "rate_limiter.target")):
            skipped.append(path)
            return
        if not model and canonical in defaults:
            if _same(value, defaults[canonical]):
                ignored.append(path)
            else:
                errors[path] = "custom_unmanaged"
            return
        if isinstance(value, dict) and (value or path == "memory_api"):
            for name, child in value.items():
                # Inline retrievers are visited under the engine, outside this registry.
                if path == "memory_api.retriever" and name == "default" and retriever != "default":
                    continue
                if "." in name:
                    errors[path + "." + name] = "unknown"
                else:
                    visit(path + "." + name, child)
        else:
            errors[path] = "unknown"

    for root, value in doc.items():
        if root == "memory_api" or root in deployment:
            visit(root, value)
        else:
            errors[root] = "unknown"
    # Offline hashing/64 and echo are image defaults, not template connections.
    # A standalone change to an unmanaged dimension must never disappear.
    dim_path = "memory_api.globals.embedder_dim"
    embedder = connections.get("embedder_template_id")
    if embedder and set(embedder) == {"dimension"} and dim_path in template_paths:
        if dim_path in defaults and _same(embedder["dimension"], defaults[dim_path]):
            ignored.append(dim_path)
        else:
            errors[dim_path] = "custom_unmanaged"
        template_paths.remove(dim_path)
        if any(".embedder." in path or ".embedder_" in path for path in blocked):
            del embedder["dimension"]
        else:
            del connections["embedder_template_id"]
    bindings = binding_fields(fields)
    for name, key in bindings.items():
        if name in spec and key in connections:
            errors[fields[name]["native_path"]] = "conflicting_binding"
    for key in connections.keys() - bindings.values():
        errors["memory_api." + key.removesuffix("_template_id")] = "unknown"
    if errors:
        raise HTTPException(400, {"code": "UNSUPPORTED_MEMORY_CONFIG_PATHS",
                                  "paths": sorted(errors), "reasons": errors})
    return spec, connections, {"deployment_paths": skipped, "blocked_credentials": blocked,
                               "template_paths": template_paths, "ignored_defaults": ignored}


async def _match(session, table, key, template_id, fields):
    t = table.c
    stmt = select(t.template_id, t.template_name, t.api_base, t.model_id).where(t.enabled.is_(True))
    if key == "embedder_template_id":
        stmt = stmt.add_columns(t.parameters)
    model, url = fields.get("model"), fields.get("base_url")
    if template_id is not None:
        stmt = stmt.where(t.template_id == template_id)
    else:
        if not all(isinstance(value, str) and value for value in (model, url)):
            return None
        stmt = stmt.where(t.model_id == model)
    matches = []
    for row in await session.execute(stmt):
        if template_id is not None:
            if row.template_id != template_id:
                continue
        elif row.model_id != model or (row.api_base or "").rstrip("/") != url.rstrip("/"):
            continue
        if key == "embedder_template_id":
            dim = embedding_dimension(row.parameters)
            if not dim or fields.get("dimension", dim) != dim:
                continue
        matches.append({"template_id": row.template_id, "template_name": row.template_name})
    return matches[0] if len(matches) == 1 else None


async def parse_memory_config(db, cid, content):
    service = MemoryService(db)
    async with db.session_factory() as session:
        await service.require_cluster(session, cid)
    state = await service.inspect(cid)
    schema = state["schema"]
    if not schema:
        raise HTTPException(503, "MEMORY_SCHEMA_UNAVAILABLE")
    fields = schema["properties"]
    spec, connections, result = _classify(_load(content), schema)
    spec = validate_spec(spec, fields, native=True)
    matched, unmatched = {}, []
    async with db.session_factory() as session:
        for name, key in binding_fields(fields).items():
            if key not in connections and name not in spec:
                continue
            match = await _match(session, db.get_table(TEMPLATES[key]), key,
                                 spec.pop(name, None), connections.get(key, {}))
            if match:
                spec[name] = match["template_id"]
                matched[name] = match
            else:
                unmatched.append(name)
    return dict(result, spec=spec, matched=matched, unmatched=unmatched, schema_hash=state["schema_hash"],
                hot_fields=[key for key in spec if fields[key].get("apply", "hot") == "hot"],
                restart_required_fields=[key for key in spec if fields[key].get("apply", "hot") == "restart_required"])
