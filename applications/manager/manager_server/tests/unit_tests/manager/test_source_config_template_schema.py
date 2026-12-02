"""源配置模板 Create/Update：kind 白名单与 download_policy.allowed_hosts 校验。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from manager_server.schemas.template_schemas import (
    SourceConfigTemplateCreateBody,
    SourceConfigTemplateListQuery,
    SourceConfigTemplateUpdateBody,
    validate_source_entry,
    validate_source_kind,
)


def _entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "source_id": "src-1",
        "provider_type": "http",
        "download_policy": {"allowed_hosts": ["example.com"]},
    }
    entry.update(overrides)
    return entry


def _create_kwargs(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "template_name": "enterprise-skill-hub",
        "kind": "skill",
        "source_entry": _entry(),
    }
    body.update(overrides)
    return body


def test_validate_source_kind_normalizes_case() -> None:
    assert validate_source_kind("SKILL") == "skill"
    assert validate_source_kind(" Connector ") == "connector"


def test_validate_source_kind_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="kind must be one of"):
        validate_source_kind("marketplace")


def test_validate_source_entry_requires_ids() -> None:
    with pytest.raises(ValueError, match="source_id is required"):
        validate_source_entry(_entry(source_id=""))
    with pytest.raises(ValueError, match="provider_type is required"):
        validate_source_entry(_entry(provider_type="  "))


@pytest.mark.parametrize(
    "download_policy",
    [
        None,
        {"allowed_hosts": None},
        {"allowed_hosts": []},
        {"allowed_hosts": ["  ", ""]},
        {"allowed_hosts": "example.com"},
    ],
)
def test_validate_source_entry_rejects_invalid_allowed_hosts(
    download_policy: object,
) -> None:
    with pytest.raises(ValueError, match="allowed_hosts"):
        validate_source_entry(_entry(download_policy=download_policy))


def test_validate_source_entry_rejects_missing_download_policy() -> None:
    payload = _entry()
    del payload["download_policy"]
    with pytest.raises(ValueError, match="allowed_hosts"):
        validate_source_entry(payload)


def test_validate_source_entry_keeps_cleaned_hosts() -> None:
    normalized = validate_source_entry(
        _entry(download_policy={"allowed_hosts": [" example.com ", "cdn.example.com"]})
    )
    assert normalized["download_policy"]["allowed_hosts"] == [
        "example.com",
        "cdn.example.com",
    ]


def test_create_body_rejects_invalid_kind_and_hosts() -> None:
    with pytest.raises(ValidationError):
        SourceConfigTemplateCreateBody(**_create_kwargs(kind="unknown"))

    with pytest.raises(ValidationError):
        SourceConfigTemplateCreateBody(
            **_create_kwargs(source_entry=_entry(download_policy={"allowed_hosts": []}))
        )


def test_create_body_accepts_valid_payload() -> None:
    body = SourceConfigTemplateCreateBody(**_create_kwargs(kind="PLUGIN"))
    assert body.kind == "plugin"
    assert body.source_entry["download_policy"]["allowed_hosts"] == ["example.com"]


def test_validate_source_entry_allow_insecure_http_must_be_bool() -> None:
    with pytest.raises(ValueError, match="allow_insecure_http must be a boolean"):
        validate_source_entry(_entry(allow_insecure_http="true"))
    normalized = validate_source_entry(_entry(allow_insecure_http=True))
    assert normalized["allow_insecure_http"] is True


def test_update_body_validates_when_fields_present() -> None:
    ok = SourceConfigTemplateUpdateBody(template_name="renamed")
    assert ok.source_entry is None

    with pytest.raises(ValidationError):
        SourceConfigTemplateUpdateBody(kind="bad-kind")

    with pytest.raises(ValidationError):
        SourceConfigTemplateUpdateBody(
            source_entry=_entry(download_policy={"allowed_hosts": []})
        )


def test_list_query_kind_normalizes_case() -> None:
    query = SourceConfigTemplateListQuery(kind=" SKILL ")
    assert query.kind == "skill"


def test_list_query_kind_rejects_unknown() -> None:
    with pytest.raises(ValidationError):
        SourceConfigTemplateListQuery(kind="marketplace")


def test_list_query_blank_kind_treated_as_unset() -> None:
    query = SourceConfigTemplateListQuery(kind="  ")
    assert query.kind is None
