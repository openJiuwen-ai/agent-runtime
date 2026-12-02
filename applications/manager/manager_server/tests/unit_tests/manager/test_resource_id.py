# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""resource_id 格式校验（与前端 RESOURCE_ID_PATTERN 对齐）。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from manager_server.infrastructure.resource_id import normalize_optional_resource_id
from manager_server.schemas.instance_resource_schemas import CreateInstanceAgentResourceBody


def test_normalize_optional_resource_id():
    assert normalize_optional_resource_id(None) is None
    assert normalize_optional_resource_id("") is None
    assert normalize_optional_resource_id("  ") is None
    assert normalize_optional_resource_id("runtime-_01") == "runtime-_01"
    assert normalize_optional_resource_id(" AgentPool1 ") == "AgentPool1"

    for value in ("a/b", "has space", "中文", "bad.id", {"a": 1}, 123, "a" * 101):
        with pytest.raises(ValueError):
            normalize_optional_resource_id(value)


def test_create_body_optional_resource_id_wiring():
    """Schema 接入同一套规范化：可省略、合法通过、非法拒绝。"""
    omitted = CreateInstanceAgentResourceBody(
        ref_template_id="tpl-1",
        match_exprs=[[]],
        resource_name="n",
    )
    assert omitted.resource_id is None

    custom = CreateInstanceAgentResourceBody(
        ref_template_id="tpl-1",
        match_exprs=[[]],
        resource_name="n",
        resource_id="runtime-_01",
    )
    assert custom.resource_id == "runtime-_01"

    with pytest.raises(ValidationError):
        CreateInstanceAgentResourceBody(
            ref_template_id="tpl-1",
            match_exprs=[[]],
            resource_name="n",
            resource_id="a/b",
        )
