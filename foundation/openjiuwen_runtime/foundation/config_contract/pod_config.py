# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Two-level configuration shared by Manager preview and Runtime delivery."""
import hashlib
import json


def merge_pod_desired_config(snapshot, pod):
    """Profiles are already resolved. A connection is one indivisible field."""
    config = {}
    for level in ("cluster", "pod"):
        for row in snapshot["profiles"]:
            if row["target_type"] != level:
                continue
            if level == "pod":
                if row["target_key"] != pod["pod_name"]:
                    continue
                check_uid = pod.get("ephemeral") or row.get("pod_uid") is not None
                if check_uid and row.get("pod_uid") != pod["pod_uid"]:
                    continue
            config.update(row["spec"])
    raw = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return {"release_revision": snapshot["release_revision"],
            "snapshot_hash": hashlib.sha256(raw).hexdigest(),
            "desired_config": config, "pod_uid": pod["pod_uid"]}
