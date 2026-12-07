# coding: utf-8
"""pod_labels 模板字段契约校验（Manager / Runtime 共用）。"""

from __future__ import annotations

import pytest

from openjiuwen_runtime.foundation.config_contract.errors import ConfigContractError
from openjiuwen_runtime.foundation.config_contract.template_spec import (
    normalize_pod_labels_fields,
)


def test_untouched_when_absent():
    kwargs: dict = {"template_id": "t1"}
    normalize_pod_labels_fields("t1", kwargs)
    assert "pod_labels" not in kwargs


def test_null_becomes_empty():
    kwargs: dict = {"pod_labels": None}
    normalize_pod_labels_fields("t1", kwargs)
    assert kwargs["pod_labels"] == {}


def test_valid_labels_kept():
    kwargs = {
        "pod_labels": {
            "team": "platform",
            "env": "",
            "billing.jiuwenswarm.io/cost-center": "cc-42",
        }
    }
    normalize_pod_labels_fields("t1", kwargs)
    assert kwargs["pod_labels"] == {
        "team": "platform",
        "env": "",
        "billing.jiuwenswarm.io/cost-center": "cc-42",
    }


def test_rejects_non_object():
    with pytest.raises(ConfigContractError, match="object"):
        normalize_pod_labels_fields("t1", {"pod_labels": ["a=b"]})


def test_rejects_non_string_value():
    with pytest.raises(ConfigContractError, match="must be a string"):
        normalize_pod_labels_fields("t1", {"pod_labels": {"team": 1}})


@pytest.mark.parametrize("key", ["jiuwenswarm-component", "app"])
def test_rejects_reserved_keys(key: str):
    with pytest.raises(ConfigContractError, match="reserved"):
        normalize_pod_labels_fields("t1", {"pod_labels": {key: "x"}})


@pytest.mark.parametrize(
    "key",
    [
        "kubernetes.io/hostname",
        "K8s.io/foo",
        "k8s.io/bar",
    ],
)
def test_rejects_forbidden_prefixes(key: str):
    with pytest.raises(ConfigContractError, match="forbidden prefix"):
        normalize_pod_labels_fields("t1", {"pod_labels": {key: "x"}})


def test_rejects_invalid_key():
    with pytest.raises(ConfigContractError, match="invalid pod_labels key"):
        normalize_pod_labels_fields("t1", {"pod_labels": {"-bad": "x"}})


def test_rejects_invalid_value():
    with pytest.raises(ConfigContractError, match="invalid pod_labels value"):
        normalize_pod_labels_fields("t1", {"pod_labels": {"team": "-bad"}})
