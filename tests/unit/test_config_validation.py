"""插件配置 schema 校验器：关键字子集的违规路径与放行口径（docs/05 配置 schema）。"""

from __future__ import annotations

from core.plugins.config_validation import validate_config


def test_type_enum_minimum_pattern_rejected() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "mode": {"enum": ["gui", "binding"]},
            "count": {"type": "integer", "minimum": 1},
            "size": {"type": "integer", "maximum": 100},
            "tag": {"pattern": "^[a-z]+$"},
        },
    }
    errors = validate_config(
        {"name": 7, "mode": "bogus", "count": 0, "size": 101, "tag": "ABC"},
        schema,
    )
    assert errors == [
        "name 必须是 string",
        "mode 取值必须是 gui、binding 之一",
        "count 不能小于 1",
        "size 不能大于 100",
        "tag 不满足 pattern：^[a-z]+$",
    ]
    valid = {"name": "x", "mode": "gui", "count": 1, "size": 100, "tag": "abc"}
    assert validate_config(valid, schema) == []
    # 布尔与整数按 JSON 语义分型：True 不能充当 enum 里的 1。
    assert validate_config({"flag": True}, {"properties": {"flag": {"enum": [1, 2]}}}) == [
        "flag 取值必须是 1、2 之一"
    ]


def test_additional_properties_false_rejects_unknown_key() -> None:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"name": {"type": "string"}},
    }
    assert validate_config({"name": "x", "extra": 1}, schema, reject_unknown_keys=True) == [
        "extra 是未知字段"
    ]
    # 保存边界默认不启用未知键拒绝，保住「未知字段原样回写」的前向兼容口径。
    assert validate_config({"name": "x", "extra": 1}, schema) == []


def test_nested_paths_and_items_report_precisely() -> None:
    schema = {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["type"],
                    "properties": {
                        "type": {"type": "string"},
                        "enabled": {"type": "boolean"},
                    },
                },
            },
            "projection": {"type": "object", "properties": {"keep": {"type": "integer"}}},
        },
    }
    errors = validate_config(
        {"tasks": [{"enabled": "yes"}], "projection": {"keep": "many"}},
        schema,
    )
    assert errors == [
        "tasks[0].type 必填字段缺失",
        "tasks[0].enabled 必须是 boolean",
        "projection.keep 必须是 integer",
    ]


def test_empty_or_missing_schema_passes_everything() -> None:
    assert validate_config({"any": "thing"}, None) == []
    assert validate_config({"any": "thing"}, {}) == []
    assert validate_config({"any": "thing"}, {"description": "仅注释"}) == []
