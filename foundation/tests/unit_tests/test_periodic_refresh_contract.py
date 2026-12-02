# coding: utf-8
"""定期重建模板字段契约校验（Manager / Runtime 共用）。"""

from __future__ import annotations

import pytest

from openjiuwen_runtime.foundation.config_contract.errors import ConfigContractError
from openjiuwen_runtime.foundation.config_contract.template_spec import (
    normalize_periodic_refresh_fields,
)


def test_disabled_allows_empty_times():
    kwargs = {
        "periodic_refresh_enabled": False,
        "periodic_refresh_times": [],
        "periodic_refresh_timezone": "Europe/Berlin",
    }
    normalize_periodic_refresh_fields("t1", kwargs)
    assert kwargs["periodic_refresh_enabled"] is False
    assert kwargs["periodic_refresh_times"] == []
    assert kwargs["periodic_refresh_timezone"] == "Europe/Berlin"


def test_enabled_normalizes_and_dedupes_times():
    kwargs = {
        "periodic_refresh_enabled": True,
        "periodic_refresh_times": ["13:00", "1:00", "01:00"],
        "periodic_refresh_timezone": "UTC",
    }
    normalize_periodic_refresh_fields("t1", kwargs)
    assert kwargs["periodic_refresh_times"] == ["01:00", "13:00"]
    assert kwargs["periodic_refresh_timezone"] == "UTC"


def test_enabled_requires_times():
    kwargs = {
        "periodic_refresh_enabled": True,
        "periodic_refresh_times": [],
        "periodic_refresh_timezone": "Asia/Shanghai",
    }
    with pytest.raises(ConfigContractError, match="at least one"):
        normalize_periodic_refresh_fields("t1", kwargs)


def test_rejects_local_timezone():
    kwargs = {
        "periodic_refresh_enabled": False,
        "periodic_refresh_timezone": "local",
    }
    with pytest.raises(ConfigContractError, match="local"):
        normalize_periodic_refresh_fields("t1", kwargs)


def test_untouched_fields_left_alone():
    kwargs: dict = {"template_id": "t1"}
    normalize_periodic_refresh_fields("t1", kwargs)
    assert "periodic_refresh_enabled" not in kwargs
