"""部署样例必须能原样被 agent-runtime 的解析器接受。

agent-runtime 解析 ``config_sync`` 载荷时**拒绝任何未知键**（包括看起来无害的说明键）。
样例文件是给人复制去改的，它自己先得是合法的，否则每个人都要在集群里踩一遍才知道。

本用例需要 agent-runtime 的运行环境（``agent_runtime`` 包及其依赖）；没有就跳过。
在 agent-runtime 仓根目录下这样跑::

    PYTHONPATH=applications/agent_runtime/src:service:foundation:management <python> -m pytest \\
        service/openjiuwen_runtime/multi_harness/tests/test_deploy_example.py
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_EXAMPLE = Path(__file__).with_name("..").joinpath("deploy", "config_sync.example.json")

runtime_parser = pytest.importorskip(
    "agent_runtime.session_manager.config_store",
    reason="需要 agent-runtime 的运行环境（agent_runtime 包及其依赖）",
)


def test_deploy_example_is_accepted_by_the_runtime_parser() -> None:
    document = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert document["type"] == "config_sync"

    parsed = runtime_parser.ConfigStore._parse_payload(document["rawdata"])

    template = parsed.templates["multi-harness-claudecode"].template
    assert template.sse_path == "/api/v1/events/stream"
    assert template.main_container["ports"] == [{"name": "sse", "container_port": 8080}]
    # 指向本运行时的作用域要排在通配作用域前面才会被先匹配；样例里的值必须足够小。
    (scope,) = parsed.scopes.values()
    assert scope.index < 100 and scope.template_id == "multi-harness-claudecode"


def test_the_parser_rejects_explanatory_keys() -> None:
    """把这条也锁住：它就是样例里不能写说明键的原因。"""
    document = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    document["rawdata"]["containers"][0]["_comment"] = "看起来无害"
    with pytest.raises(Exception, match="unknown keys"):
        runtime_parser.ConfigStore._parse_payload(document["rawdata"])
