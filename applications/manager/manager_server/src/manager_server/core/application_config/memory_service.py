# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Memory service declarations and releases. No resolved credentials in either table."""
import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from fastapi import HTTPException
from openjiuwen_runtime.foundation.config_contract.pod_config import merge_pod_desired_config
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from manager_server.core.application_config.memory_fields import (
    TEMPLATES,
    binding_fields,
    usable_schema,
    validate_spec,
)
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.manager_config_push.client import runtime_request

log = logging.getLogger(__name__)
KIND = "agentmemory"
PATH = "/api/v1/config-plane/"
PODS_WITH_SCHEMA = "pods?include_schema=true"
# Per Manager process and DB. Used for reading drafts only, never for authorization.
_schema_cache = WeakKeyDictionary()
REINDEX = "EMBEDDER_MODEL_CHANGE_REQUIRES_REINDEX"
FIELDS = ("target_type", "target_key", "pod_uid", "ephemeral", "spec", "revision")
SUMMARY = ("release_id", "release_revision", "target_selector", "created_by", "status",
           "rollback_from_id")


class MemoryConfigQuery(BaseModel):
    limit: int = Field(0, ge=0, le=100)
    offset: int = Field(0, ge=0)
    release_id: str | None = None
    include_fields: bool = False


@dataclass
class MemoryEdit:
    cid: str
    target: str
    key: str
    expected: int | None
    actor: str
    patch: dict | None = None
    dry_run: bool = False
    expected_release: int | None = None
    expected_schema_hash: str | None = None
    expected_template_versions: dict | None = None
    expected_impact_hash: str | None = None
    rollback: str | None = None
    uid: str | None = None
    cleanup: bool = False
    advanced: dict | None = None


@dataclass
class ReleaseDraft:
    cid: str
    actor: str
    selector: dict
    rollback: str | None = None
    report: dict | None = None


def profile_snapshot_item(row):
    item = {key: row.get(key) for key in FIELDS}
    refs = row.get("template_refs") or {}
    if refs:
        item["template_refs"] = refs
    return item


def profile_identity(row):
    return (
        row.get("target_type"),
        row.get("target_key"),
        row.get("pod_uid"),
        bool(row.get("ephemeral")),
        row.get("spec") or {},
    )


def template_refs(spec, bindings):
    result = {key: spec[name] for name, key in bindings.items() if name in spec}
    aliases = {name: key for name, key in bindings.items() if name in spec and name != key}
    if aliases:
        result["_aliases"] = aliases
    return result


def references_for(profile):
    # Template revocation and repair must work even with no live or cached schema.
    aliases = profile.get("template_refs", {}).get("_aliases", {})
    spec = profile["spec"]
    return {name: aliases.get(name, name) for name in spec if name in TEMPLATES or name in aliases}


def required_templates(profiles):
    required = set()
    for profile in profiles:
        if profile:
            required.update((key, profile["spec"][name]) for name, key in references_for(profile).items())
    return required


def embedding_dimension(parameters):
    params = parameters or {}
    value = params.get("dimensions", params.get("dimension"))
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def connection(row, key):
    provider = row["model_provider"].lower()
    result = {"target": "openai", "model": row["model_id"], "base_url": row["api_base"],
              "api_key": row["api_key"], "enabled": bool(row["enabled"])}
    if key == "embedder_template_id":
        # The embedding driver and the provider identifying the vector space are independent.
        result.update(provider=provider, dimension=embedding_dimension(row["parameters"]))
    elif provider in {"anthropic", "dashscope"}:
        result["target"] = provider
    return result


def validate_connection(key, model):
    vector = key == "embedder_template_id"
    error = "UNSUPPORTED_EMBEDDER_TEMPLATE" if vector else "UNSUPPORTED_LLM_TEMPLATE"
    if vector and not model["dimension"]:
        raise HTTPException(422, "EMBEDDER_DIMENSION_REQUIRED")
    try:
        url = urlsplit(model["base_url"])
        # Accessing port validates its syntax and range, as in Memory's managed fields.
        _ = url.port
    except ValueError:
        raise HTTPException(422, error) from None
    valid_url = url.scheme in ("http", "https") and url.hostname and url.username is None
    if vector:
        compatible = model["provider"] == "openai" or (
            model["provider"] == "dashscope" and url.path.rstrip("/").endswith("/compatible-mode/v1"))
    else:
        compatible = not (url.query or url.fragment)
    if not all((valid_url, compatible, model["model"].strip(), model["api_key"].strip())):
        raise HTTPException(422, error)
    return url


def identity(model):
    return tuple(model.get(k) for k in ("model", "provider", "dimension"))


def resolved(profile, templates):
    spec = dict(profile["spec"])
    for name, key in references_for(profile).items():
        tid = spec.pop(name)
        spec[key.removesuffix("_template_id")] = connection(templates[key, tid], key)
    return {**{k: profile[k] for k in FIELDS if k in profile}, "spec": spec}


def check_baseline(report, embedder, *, first=True, previous=None):
    pods = report["pods"]
    if not pods or len(pods) < report["expected_replicas"]:
        raise HTTPException(422, "MEMORY_BASELINE_UNKNOWN")
    expected = identity(embedder or previous) if embedder or previous else None
    for pod in pods:
        indexed = pod.get("has_existing_vector_index")
        if indexed is None or pod["apply_state"] == "unreachable":
            raise HTTPException(422, "MEMORY_BASELINE_UNKNOWN")
        # A remounted PVC can retain an accepted snapshot before the process starts.
        fresh = (indexed is False and pod.get("accepted_release_revision", 0) == 0
                 and pod.get("applied_release_revision", 0) == 0)
        if first and embedder and fresh:
            continue
        current = identity(pod.get("embedder") or {})
        if not all(current):
            raise HTTPException(422, "MEMORY_BASELINE_UNKNOWN")
        invalid_inheritance = not embedder and not pod.get("uses_deployment_embedder")
        if invalid_inheritance or (expected and expected != current):
            raise HTTPException(422, REINDEX)
        expected = current


def restart_fields(pod, configs, definitions, applied, revision):
    # A waiting process will assemble all settings during its first startup.
    if pod["apply_state"] == "waiting":
        return [], False
    old, new = configs
    if applied is None and pod.get("applied_release_revision"):
        return [], True
    base = applied if applied is not None else old
    accepted = pod.get("accepted_release_revision") or 0
    pending = pod.get("restart_required_fields") or []
    unknown = pod["apply_state"] == "restart_required" and not pending
    fields = []
    for key, definition in definitions.items():
        if definition.get("apply") != "restart_required":
            continue
        if key == "embedder":
            # Historical declarations contain template IDs, never old credentials.
            previous = [k for k in pending if k == key or k.startswith("embedder.")]
            source, target = old.get(key), new.get(key)
            both_bound = source and target
            if accepted < revision and applied is not None:
                # A missed bind or unbind is known even without the old connection details.
                if (key in applied) != (key in new):
                    fields.append(key)
                elif target:
                    unknown = True
            elif accepted < revision and (previous or both_bound):
                unknown = True
            elif source == target:
                fields.extend(previous)
            elif previous:
                unknown = True
            elif both_bound and identity(source) == identity(target):
                fields.extend(f"embedder.{k}" for k in ("base_url", "api_key") if source[k] != target[k])
            else:
                fields.append(key)
        elif key in pending and accepted == revision and old.get(key) == new.get(key):
            fields.append(key)
        elif applied is None and key in pending:
            unknown = True
        elif (key in base) != (key in new):
            # The deployment can override the schema default in either direction.
            unknown = True
        elif base.get(key) != new.get(key):
            fields.append(key)
    return fields, unknown


def declaration_diff(before, after, fields):
    rows = []
    for scope in sorted(before.keys() | after.keys()):
        old, new = (profiles.get(scope, {}).get("spec") for profiles in (before, after))
        if old == new:
            continue
        changes = []
        for key in sorted((old or {}).keys() | (new or {}).keys()):
            if key not in (old or {}):
                action = "added"
            elif key not in (new or {}):
                action = "reset" if scope[0] == "cluster" and new is not None else "deleted"
            elif old[key] != new[key]:
                action = "modified"
            else:
                continue
            value = fields[key].get("default") if action == "reset" else (new or {}).get(key)
            changes.append({"field": key, "action": action, "before": (old or {}).get(key), "after": value})
        rows.append({"target_type": scope[0], "target_key": scope[1], "before": old, "after": new, "changes": changes})
    return rows


def preview(profile_pair, templates, report, revision, baselines):
    # Compare the actual resolved connections (including key changes) but only expose
    # template references, model identity and endpoint in the preview.
    before, after = profile_pair
    pods, fields = report["pods"], report["schema"]["properties"]
    bindings = {k: name.removesuffix("_template_id") for k, name in binding_fields(fields).items()}
    definitions = {bindings.get(k, k): v for k, v in fields.items()}
    snapshots = [{"release_revision": revision, "profiles": [
        resolved(row, templates) for row in profiles.values()
    ]} for profiles in profile_pair]
    cluster_configs = [next((p["spec"] for p in s["profiles"] if p["target_type"] == "cluster"), {})
                       for s in snapshots]
    cluster_changes = {k for k in definitions if cluster_configs[0].get(k) != cluster_configs[1].get(k)}
    impacts = []
    counts = {"hot": 0, "restart_required": 0, "unchanged": 0}
    for pod in sorted(pods, key=lambda p: p["pod_name"]):
        old, new = [merge_pod_desired_config(s, pod)["desired_config"] for s in snapshots]
        changed = sorted(k for k in definitions if old.get(k) != new.get(k))
        applied_revision = pod.get("applied_release_revision") or 0
        baseline = baselines.get(applied_revision)
        applied = old if before and applied_revision == revision else None
        if baseline:
            declaration = merge_pod_desired_config(baseline, pod)["desired_config"]
            applied = {bindings.get(k, k): v for k, v in declaration.items()}
        restart, unknown = restart_fields(pod, (old, new), definitions, applied, revision)
        mode = "restart_required" if restart else "hot" if changed or not before else "unchanged"
        if unknown and not restart:
            mode = "restart_unknown"
        counts[mode] = counts.get(mode, 0) + 1
        impacts.append({"pod_name": pod["pod_name"], "apply": mode, "fields": changed,
                        "masked_fields": sorted(cluster_changes.difference(changed)),
                        "restart_required_fields": restart})
    declarations = declaration_diff(before, after, fields)
    versions = {f"{TEMPLATES[key]}/{tid}": iso_datetime(row["updated_at"])
                for (key, tid), row in templates.items()}
    models = []
    bindings_after = required_templates(after.values())
    for (key, tid), row in templates.items():
        model = connection(row, key)
        # Revocation and removal must remain possible even for an invalid old endpoint.
        if (key, tid) in bindings_after and model["enabled"]:
            url = validate_connection(key, model)
        else:
            try:
                url = urlsplit(model["base_url"])
            except ValueError:
                url = None
        models.append({"field": key, "template_id": tid, "template_name": row["template_name"],
                       "provider": row["model_provider"], "model": model["model"],
                       "dimension": model.get("dimension"), "enabled": model["enabled"],
                       "endpoint": f"{url.scheme}://{url.netloc.split('@')[-1]}{url.path}" if url else ""})
    result = {"dry_run": True, "release_revision": revision, "diff": declarations, "schema_hash": report["schema_hash"],
              "template_versions": versions, "templates": models, "pods": impacts, "counts": counts}
    # Bind confirmation to the actual change and the affected instances as well as their versions.
    result["impact_hash"] = hashlib.sha256(json.dumps(
        [result, sorted(p["pod_uid"] for p in pods)], sort_keys=True).encode()).hexdigest()
    return result


def converged(release, report):
    rev, target = release.release_revision, release.target_selector
    pods = report["pods"]
    if report["current_release_revision"] != rev:
        return False
    if target["target_type"] == "pod":
        if target.get("pod_uid"):
            pods = [p for p in pods if p["pod_uid"] == target["pod_uid"]]
            if not pods:
                return True  # Temporary override ended with the original UID.
        else:
            pods = [p for p in pods if p["pod_name"] == target["target_key"]]
    elif len(pods) < report["expected_replicas"]:
        return False
    return bool(pods) and all(
        p["apply_state"] == "synced"
        and p["accepted_release_revision"] == p["applied_release_revision"] == rev
        for p in pods
    )


def release_status(latest, report):
    if not latest:
        return "unconfigured"
    if converged(latest, report):
        return "succeeded"
    if any(p["apply_state"] in {"unreachable", "apply_failed"} for p in report["pods"]):
        return "partial_failed"
    return "applying"


def template_update(table, match, updates, dialect):
    updated_at = utc_now()
    # A second edit in the same DATETIME second must invalidate a pending preview.
    if dialect in {"mysql", "mariadb"}:
        updated_at = func.greatest(updated_at, func.date_add(table.c.updated_at, text("INTERVAL 1 SECOND")))
    return table.update().where(match).values({**updates, "updated_at": updated_at})


class MemoryService:
    def __init__(self, db):
        self.db = db
        self.p = db.get_table("pod_config_profile")
        self.r = db.get_table("pod_config_release")

    @staticmethod
    def where(table, cid):
        return (table.c.cluster_id == cid) & (table.c.service_kind == KIND)

    async def templates(self, session, required, *, write=False):
        rows = {}
        for key, tid in sorted(required, key=lambda pair: (TEMPLATES[pair[0]], pair[1])):
            table = self.db.get_table(TEMPLATES[key])
            stmt = select(table).where(table.c.template_id == tid).with_for_update(read=not write)
            row = (await session.execute(stmt)).mappings().one_or_none()
            if not row or row["template_id"] != tid:
                raise HTTPException(400, "TEMPLATE_NOT_FOUND")
            rows[key, tid] = row
        return rows

    async def latest(self, session, cid, *, lock=False):
        stmt = select(self.r).where(self.where(self.r, cid)).order_by(
            self.r.c.release_revision.desc()).limit(1)
        return (await session.execute(stmt.with_for_update() if lock else stmt)).first()

    async def require_cluster(self, session, cid, *, lock=False):
        cluster_id = self.db.get_table("instance_info").c.cluster_id
        stmt = select(cluster_id).where(cluster_id == cid)
        if await session.scalar(stmt.with_for_update() if lock else stmt) != cid:
            raise HTTPException(404, "CLUSTER_NOT_FOUND")

    async def locked(self, session, cid):
        # Serialize the first cluster profile too, before its own anchor exists.
        await self.require_cluster(session, cid, lock=True)
        stmt = select(self.p).where(self.where(self.p, cid)).order_by(
            self.p.c.target_type, self.p.c.target_key).with_for_update()
        rows = (await session.execute(stmt)).mappings()
        return {(r["target_type"], r["target_key"]): dict(r) for r in rows}

    async def release(self, session, profiles, previous, draft: ReleaseDraft):
        cid, selector, report = draft.cid, draft.selector, draft.report
        baseline = previous.release_revision if previous else (report or {}).get("max_existing_revision", 0)
        rev = baseline + 1
        if previous and previous.status in {"applying", "partial_failed"}:
            finished = report is not None and converged(previous, report)
            await session.execute(self.r.update().where(self.r.c.id == previous.id)
                                  .values(status="succeeded" if finished else "superseded"))
            # A narrower edit must not hide a still-pending cluster-wide revocation.
            if not finished and previous.target_selector != selector:
                selector = {"target_type": "cluster", "target_key": cid}
        snapshot = []
        for _, row in sorted(profiles.items()):
            item = {k: row[k] for k in FIELDS}
            if row["template_refs"].get("_aliases"):
                item["template_refs"] = row["template_refs"]
            snapshot.append(item)
        await session.execute(self.r.insert().values(
            cluster_id=cid, service_kind=KIND, release_id=new_uuid4(), release_revision=rev,
            profiles_spec_snapshot=snapshot, target_selector=selector,
            status="applying", created_by=draft.actor, created_at=utc_now(), rollback_from_id=draft.rollback,
            # Keep the last observed versions visible if the post-commit push fails.
            result_summary=previous.result_summary if previous else None))

    async def history(self, session, cid, release_id):
        stmt = select(self.r.c.profiles_spec_snapshot).where(
            self.where(self.r, cid), self.r.c.release_id == release_id)
        snapshot = await session.scalar(stmt)
        if snapshot is None:
            raise HTTPException(404, "RELEASE_NOT_FOUND")
        return snapshot

    async def applied_snapshots(self, session, cid, pods, revision):
        # Read distinct older revisions in one query, including superseded releases.
        revisions = {p["applied_release_revision"] for p in pods
                     if 0 < (p.get("applied_release_revision") or 0) < revision}
        if not revisions:
            return {}
        stmt = select(self.r.c.release_revision, self.r.c.profiles_spec_snapshot).where(
            self.where(self.r, cid), self.r.c.release_revision.in_(revisions))
        return {rev: {"release_revision": rev, "profiles": profiles}
                for rev, profiles in await session.execute(stmt)}

    async def inspect(self, cid):
        cache = _schema_cache.setdefault(self.db, {})
        try:
            report = await self.runtime(cid, PODS_WITH_SCHEMA)
        except HTTPException:
            report = {}
        online = "pods" in report
        live = report.pop("schema_result", None) if online else {"reason": "runtime_offline"}
        if not isinstance(live, dict):
            live = {}
        doc, digest = live.get("schema"), live.get("schema_hash")
        consistent = bool(live.get("consistent") is True and digest and usable_schema(doc)
                          and doc.get("schema_hash", digest) == digest)
        if consistent:
            cache[cid] = (doc, digest)
        else:
            doc, digest = cache.get(cid, (None, None))
        return dict(report, online=online, publish_allowed=consistent,
                    schema=doc, schema_hash=digest, schema_consistent=consistent,
                    schema_source="runtime" if consistent else "cache" if doc else "none",
                    schema_reason=None if consistent else live.get("reason", "schema_unavailable"))

    async def edit(self, request: MemoryEdit, *, workspace=None):
        cid, target, key = request.cid, request.target, request.key
        patch, uid, rollback = request.patch, request.uid, request.rollback
        cleanup, dry_run = request.cleanup, request.dry_run
        invalid_cluster = key != cid or (patch is None and not rollback)
        if target not in ("cluster", "pod") or (target == "cluster" and invalid_cluster):
            raise HTTPException(400, "INVALID_TARGET")
        async with self.db.session_factory() as read:
            await self.require_cluster(read, cid)
            history = await self.history(read, cid, rollback) if rollback else []
            old = await self.latest(read, cid)
        if workspace is not None:
            baseline = [dict(item) for item in workspace["profiles"] if isinstance(item, dict)]
        else:
            baseline = old.profiles_spec_snapshot if old else []
        # Read the live contract on every edit, before acquiring any DB locks.
        fields, bindings = {}, {}
        if not cleanup:
            report = await self.inspect(cid)
            if not report["publish_allowed"]:
                raise HTTPException(503, {"code": "MEMORY_SCHEMA_UNAVAILABLE", "reason": report["schema_reason"]})
            if not dry_run and request.expected_schema_hash != report["schema_hash"]:
                raise HTTPException(409, "REVISION_CONFLICT")
            fields = report["schema"]["properties"]
            bindings = binding_fields(fields)
        pod = None
        if target == "pod" and patch is not None:
            pod = next((p for p in report["pods"] if p["pod_name"] == key), None)
            if not pod or pod["ephemeral"] and pod["pod_uid"] != uid:
                raise HTTPException(409, "POD_CHANGED")
        ephemeral = pod["ephemeral"] if pod else False

        if rollback:
            live = {p["pod_uid"] for p in report["pods"]}
            changes = {(p["target_type"], p["target_key"]): dict(p, spec=validate_spec(
                p["spec"], fields, pod=p if p["target_type"] == "pod" else None)) for p in history
                if not p["ephemeral"] or p["pod_uid"] in live}
        elif patch is None:
            changes = {(target, key): None}
        else:
            spec = validate_spec(patch, fields, request.advanced, pod=pod)
            changes = {(target, key): {"target_type": target, "target_key": key, "spec": spec,
                                       "ephemeral": ephemeral, "pod_uid": uid if ephemeral else None}}
        for change in changes.values():
            if change is not None:
                change["template_refs"] = template_refs(change["spec"], bindings)
        required = required_templates([*baseline, *changes.values()])
        saved_workspace = None
        async with self.db.session_factory.begin() as session:
            await self.sqlite_lock(session)
            try:
                templates = await self.templates(session, required)
            except HTTPException as exc:
                if exc.detail == "TEMPLATE_NOT_FOUND" and not dry_run and not cleanup:
                    raise HTTPException(409, "REVISION_CONFLICT") from None
                raise
            previous = await self.latest(session, cid, lock=True)
            if workspace is not None:
                await self.require_cluster(session, cid, lock=True)
                profiles = {}
                for item in workspace["profiles"]:
                    if not isinstance(item, dict):
                        continue
                    row = dict(item)
                    row.setdefault("revision", 0)
                    row.setdefault("template_refs", {})
                    row.setdefault("ephemeral", False)
                    row.setdefault("pod_uid", None)
                    row.setdefault("spec", {})
                    profiles[(row.get("target_type"), row.get("target_key"))] = row
            else:
                profiles = await self.locked(session, cid)
                if (previous and previous.release_id) != (old and old.release_id):
                    raise HTTPException(409, "REVISION_CONFLICT")
            if cleanup and not previous:
                raise HTTPException(409, "REVISION_CONFLICT")
            revision = previous.release_revision if previous else report["max_existing_revision"]
            current = profiles.get((target, key), {})
            profile_changed = not rollback and request.expected != current.get("revision", 0)
            if profile_changed or (not dry_run and request.expected_release != revision):
                raise HTTPException(409, "REVISION_CONFLICT")
            cluster_ready = previous if workspace is None else ("cluster", cid) in profiles
            if target == "pod" and not cluster_ready:
                raise HTTPException(400, "CLUSTER_PROFILE_REQUIRED")
            stale_uid = cleanup and uid != current.get("pod_uid")
            if rollback:
                changes.update({k: None for k in profiles.keys() - changes.keys()})
            elif patch is None and (not current or stale_uid):
                raise HTTPException(409, "REVISION_CONFLICT")
            candidate = dict(profiles)
            for scope, change in changes.items():
                if change is None:
                    del candidate[scope]
                    continue
                candidate[scope] = change
            if not cleanup:
                baselines = await self.applied_snapshots(session, cid, report["pods"], revision)
                impact = preview((profiles, candidate), templates, report, revision, baselines)
                if not dry_run and (request.expected_template_versions != impact["template_versions"]
                                    or request.expected_impact_hash != impact["impact_hash"]):
                    raise HTTPException(409, "REVISION_CONFLICT")
                for scope, change in changes.items():
                    if not change:
                        continue
                    for name, field in references_for(change).items():
                        tid = change["spec"][name]
                        if not templates[field, tid]["enabled"] and (
                                rollback or profiles.get(scope, {}).get("spec", {}).get(name) != tid):
                            raise HTTPException(400, "TEMPLATE_DISABLED")
            if target == "cluster":
                embedder = resolved(candidate[target, key], templates)["spec"].get("embedder")
                before = resolved(current, templates)["spec"].get("embedder") if current else None
                if not previous or bool(before) != bool(embedder):
                    check_baseline(report, embedder, first=not previous, previous=before)
                elif before and identity(before) != identity(embedder):
                    raise HTTPException(422, REINDEX)
            if dry_run:
                return impact

            if workspace is not None:
                for (level, name), change in changes.items():
                    existing = profiles.get((level, name))
                    if change is None:
                        candidate.pop((level, name), None)
                        continue
                    data = {
                        "target_type": level, "target_key": name, "spec": change["spec"],
                        "pod_uid": change["pod_uid"], "ephemeral": change["ephemeral"],
                        "revision": (existing or {}).get("revision", 0) + 1,
                        "template_refs": change["template_refs"],
                    }
                    candidate[level, name] = data
                saved_workspace = [
                    profile_snapshot_item(row)
                    for _, row in sorted(candidate.items())
                ]
            else:
                for (level, name), change in changes.items():
                    existing = profiles.get((level, name))
                    if change is None:
                        await session.execute(self.p.delete().where(self.p.c.id == existing["id"]))
                        continue
                    data = {"target_type": level, "target_key": name, "spec": change["spec"],
                            "pod_uid": change["pod_uid"], "ephemeral": change["ephemeral"],
                            "revision": revision + 1, "template_refs": change["template_refs"],
                            "updated_by": request.actor, "updated_at": utc_now()}
                    if existing:
                        stmt = self.p.update().where(self.p.c.id == existing["id"])
                    else:
                        stmt = self.p.insert().values(profile_id=new_uuid4(), cluster_id=cid,
                            service_kind=KIND, created_at=utc_now(), created_by=request.actor)
                    await session.execute(stmt.values(**data))
                    candidate[level, name] = data
                selector = {"target_type": target, "target_key": key,
                            "pod_uid": uid if ephemeral else current.get("pod_uid")}
                draft = ReleaseDraft(cid, request.actor, selector, rollback, None if cleanup else report)
                await self.release(session, candidate, previous, draft)
        if saved_workspace is not None:
            await workspace["save"](saved_workspace)
            return saved_workspace
        return await self.sync(cid, push=True)

    async def sqlite_lock(self, session):
        if self.db.engine.dialect.name == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))

    async def references(self, session, key, tid=None):
        instances = self.db.get_table("instance_info")
        p = self.p.c
        stmt = (select(p.cluster_id, instances.c.cluster_name, p.target_type, p.target_key, p.template_refs)
                .join(instances, p.cluster_id == instances.c.cluster_id)
                .where(p.service_kind == KIND))
        matches = []
        for row in await session.execute(stmt):
            ref = row.template_refs.get(key)
            if ref and (not tid or ref == tid):
                matches.append({"cluster_id": row.cluster_id, "cluster_name": row.cluster_name or "",
                                "target_type": row.target_type, "target_key": row.target_key, "template_id": ref})
        return matches

    async def check_template(self, session, reference, updates, *, write=False):
        key, tid = reference
        row = (await self.templates(session, {reference}, write=write))[reference]
        references = await self.references(session, key, tid)
        if updates is None:
            if references:
                raise HTTPException(409, {"message": "MEMORY_TEMPLATE_IN_USE",
                                          "references": references})
            return []
        before, after = connection(row, key), connection({**row, **updates}, key)
        if references:
            if key == "embedder_template_id" and (not after["enabled"] or identity(before) != identity(after)):
                raise HTTPException(422, REINDEX)
            if after["enabled"]:
                validate_connection(key, after)
        return sorted({r["cluster_id"] for r in references}) if before != after else []

    async def preflight(self, key, tid, updates=None):
        # Reject forbidden operations before the existing outbound template push.
        async with self.db.session_factory() as session:
            await self.check_template(session, (key, tid), updates)

    async def mutate_template(self, key, tid, updates):
        """Lock before discovering references so a concurrent new binding cannot escape."""
        table = self.db.get_table(TEMPLATES[key])
        async with self.db.session_factory.begin() as session:
            await self.sqlite_lock(session)
            clusters = await self.check_template(session, (key, tid), updates, write=True)
            match = table.c.template_id == tid
            if updates is None:
                await session.execute(table.delete().where(match))
                return True
            released = []
            for cid in clusters:
                try:
                    profiles = await self.locked(session, cid)
                except HTTPException as exc:
                    if exc.status_code != 404 or exc.detail != "CLUSTER_NOT_FOUND":
                        raise
                    continue
                if any(p["template_refs"].get(key) == tid for p in profiles.values()):
                    draft = ReleaseDraft(cid, "template", {"target_type": "cluster", "target_key": cid})
                    await self.release(session, profiles, await self.latest(session, cid, lock=True), draft)
                    released.append(cid)
            await session.execute(template_update(table, match, updates, self.db.engine.dialect.name))
        await asyncio.gather(*(self.sync(cid, push=True) for cid in released))
        return await self.db.get(table.name, {"template_id": tid})

    async def runtime(self, cid, path, payload=None):
        try:
            return await runtime_request(cid, "GET" if path in ("pods", PODS_WITH_SCHEMA) else "POST",
                                         PATH + path, payload, handler=self.db)
        except (ValueError, RuntimeError) as exc:
            detail = str(exc)
            if detail in ("POD_BUSY", "POD_CHANGED", "ROLLOUT_IN_PROGRESS", "STALE_REVISION"):
                raise HTTPException(409, detail) from None
            if detail in ("UNKNOWN_POD", "WORKLOAD_NOT_FOUND"):
                raise HTTPException(404, detail) from None
            raise HTTPException(503, "RUNTIME_UNAVAILABLE") from None

    async def restart(self, cid, pod_name=None):
        async with self.db.session_factory() as session:
            await self.require_cluster(session, cid)
        path = "rollout-restart" if pod_name is None else f"pods/{pod_name}/restart"
        return await self.runtime(cid, path)

    async def dispatch(self, cid, latest):
        profiles = latest.profiles_spec_snapshot
        required = required_templates(profiles)
        async with self.db.session_factory.begin() as session:
            templates = await self.templates(session, required)
            current = await self.latest(session, cid)
            if current is None or current.release_id != latest.release_id:
                raise HTTPException(409, "SUPERSEDED")
            wire = [resolved(profile, templates) for profile in profiles]
        return await self.runtime(cid, "dispatch", {
            "service_kind": KIND, "profiles": wire, "release_revision": latest.release_revision})

    async def sync(self, cid, *, push=False):
        async with self.db.session_factory() as session:
            latest = await self.latest(session, cid)
        if not latest:
            return {"status": "unconfigured", "release_revision": 0, "pods": []}
        rev = latest.release_revision
        try:
            report = {} if push else await self.runtime(cid, "pods")
            if push or (report.get("current_release_revision") or 0) < rev:
                report = await self.dispatch(cid, latest)
            if "pods" not in report:
                raise HTTPException(503, "RUNTIME_UNAVAILABLE")
            if not push:
                live = {p["pod_uid"] for p in report["pods"]}
                for p in latest.profiles_spec_snapshot:
                    if p["ephemeral"] and p["pod_uid"] not in live:
                        return await self.edit(MemoryEdit(
                            cid, "pod", p["target_key"], p["revision"], "heartbeat",
                            uid=p["pod_uid"], cleanup=True, expected_release=rev))
            status = release_status(latest, report)
            online = True
        except HTTPException:
            report = latest.result_summary
            status, online = "partial_failed", False
        changed = latest.result_summary != report or latest.status != status
        if changed and (online or latest.status == "applying"):
            async with self.db.session_factory.begin() as session:
                stmt = self.r.update().where(self.r.c.id == latest.id,
                                              self.r.c.status != "superseded")
                if not online:
                    stmt = stmt.where(self.r.c.status == "applying")
                await session.execute(stmt.values(status=status, result_summary=report))
        return {**(report or {"pods": []}), "online": online, "release_revision": rev, "status": status}

    async def snapshot_profiles(self, cid):
        async with self.db.session_factory() as session:
            await self.require_cluster(session, cid)
            stmt = select(self.p).where(self.where(self.p, cid)).order_by(
                self.p.c.target_type, self.p.c.target_key)
            rows = (await session.execute(stmt)).mappings()
            return [profile_snapshot_item(dict(row)) for row in rows]

    async def replace_profiles(self, cid, items, actor):
        wanted = {}
        for item in items or []:
            if not isinstance(item, dict):
                continue
            target_type = str(item.get("target_type") or "")
            target_key = str(item.get("target_key") or "")
            if target_type not in ("cluster", "pod") or not target_key:
                continue
            wanted[(target_type, target_key)] = item
        async with self.db.session_factory.begin() as session:
            await self.sqlite_lock(session)
            existing = await self.locked(session, cid)
            for scope, row in existing.items():
                if scope not in wanted:
                    await session.execute(self.p.delete().where(self.p.c.id == row["id"]))
            now = utc_now()
            actor_id = actor or "system"
            for (level, name), item in wanted.items():
                data = {
                    "target_type": level,
                    "target_key": name,
                    "spec": item.get("spec") or {},
                    "pod_uid": item.get("pod_uid"),
                    "ephemeral": bool(item.get("ephemeral")),
                    "revision": int(item.get("revision") or 1),
                    "template_refs": item.get("template_refs") or {},
                    "updated_by": actor_id,
                    "updated_at": now,
                }
                current = existing.get((level, name))
                if current:
                    await session.execute(
                        self.p.update().where(self.p.c.id == current["id"]).values(**data)
                    )
                    continue
                await session.execute(self.p.insert().values(
                    profile_id=new_uuid4(), cluster_id=cid, service_kind=KIND,
                    created_at=now, created_by=actor_id, **data))

    async def publish_if_needed(self, cid, actor):
        async with self.db.session_factory() as session:
            await self.require_cluster(session, cid)
            latest = await self.latest(session, cid)
            stmt = select(self.p).where(self.where(self.p, cid)).order_by(
                self.p.c.target_type, self.p.c.target_key)
            profiles = {
                (row["target_type"], row["target_key"]): dict(row)
                for row in (await session.execute(stmt)).mappings()
            }
        current = [profile_identity(profile_snapshot_item(row)) for _, row in sorted(profiles.items())]
        previous = [profile_identity(item) for item in (latest.profiles_spec_snapshot if latest else [])]
        if current == previous:
            if latest:
                return await self.sync(cid)
            return {"status": "unconfigured", "release_revision": 0, "pods": []}
        if ("cluster", cid) not in profiles:
            return await self.sync(cid) if latest else {
                "status": "unconfigured", "release_revision": 0, "pods": []}
        report = {}
        if latest is None:
            try:
                report = await self.runtime(cid, "pods")
            except HTTPException:
                report = {}
        async with self.db.session_factory.begin() as session:
            await self.sqlite_lock(session)
            locked = await self.locked(session, cid)
            previous_row = await self.latest(session, cid, lock=True)
            draft = ReleaseDraft(cid, actor or "system", {"target_type": "cluster", "target_key": cid}, None, report)
            await self.release(session, locked, previous_row, draft)
        return await self.sync(cid, push=True)

    async def config(self, cid, query: MemoryConfigQuery | None = None):
        query = query or MemoryConfigQuery()
        async with self.db.session_factory() as session:
            await self.require_cluster(session, cid)
            if query.release_id is not None:
                return {"history": await self.history(session, cid, query.release_id)}

        result = await self.inspect(cid)
        if not query.include_fields:
            result.pop("schema")
        async with self.db.session_factory() as session:
            latest = await self.latest(session, cid)
            result["profiles"] = latest.profiles_spec_snapshot if latest else []
            result["release_revision"] = latest.release_revision if latest else result.get("max_existing_revision", 0)
            if result["online"]:
                result["status"] = release_status(latest, result)
            else:
                result.update((latest and latest.result_summary) or {"pods": []})
                result["status"] = latest.status if latest else "unconfigured"
            for key, name in TEMPLATES.items():
                t = self.db.get_table(name)
                options = select(t.c.template_id, t.c.template_name, t.c.enabled)
                if key == "embedder_template_id":
                    options = options.add_columns(t.c.parameters)
                items = [dict(row) for row in (await session.execute(options)).mappings()]
                for item in items:
                    if "parameters" in item:
                        item["dimension"] = embedding_dimension(item.pop("parameters"))
                result[key + "s"] = items
            if query.limit:
                stmt = select(*(self.r.c[k] for k in SUMMARY), self.r.c.created_at).where(
                    self.where(self.r, cid)).order_by(self.r.c.release_revision.desc())
                rows = await session.execute(stmt.limit(query.limit).offset(query.offset))
                releases = [dict(row, created_at=iso_datetime(row["created_at"])) for row in rows.mappings()]
                if releases and latest and releases[0]["release_id"] == latest.release_id:
                    releases[0]["status"] = result["status"]
                result["releases"] = releases
        return result


async def check_memory_service(db, cid):
    try:
        await MemoryService(db).sync(cid)
    except (HTTPException, SQLAlchemyError, OSError, RuntimeError, ValueError, LookupError, TypeError) as exc:
        log.warning("Memory sync deferred for %s (%s)", cid, type(exc).__name__)


async def template_references(db, key, counts):
    service = MemoryService(db)
    grouped = {}
    async with db.session_factory() as session:
        for ref in await service.references(session, key):
            grouped.setdefault(ref.pop("template_id"), []).append(ref)
    return {tid: {"reference_count": counts.get(tid, 0), "memory_refs": grouped.get(tid, ())}
            for tid in counts.keys() | grouped.keys()}
