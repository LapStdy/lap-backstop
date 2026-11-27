<!-- nature: evidence -->
<!-- 本文件由 python scripts/gen_docs.py 生成，勿手改 -->

# 表结构清单

来源：`storage/db/migrations/`（0001_initial、0002_plugin_config）在临时空库上建出的全部表与列，共 17 张表。
列信息取自 SQLite `PRAGMA table_info`；表名按字典序排列，列按建表定义顺序排列。

## advisor_calls

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 否 |  | 否 |
| purpose | TEXT | 是 |  | 否 |
| model | TEXT | 是 |  | 否 |
| tokens | INTEGER | 是 | 0 | 否 |
| cost | REAL | 是 | 0 | 否 |
| result | TEXT | 是 | '{}' | 否 |
| created_at | TEXT | 是 |  | 否 |

## config_revisions

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| plugin_id | TEXT | 是 |  | 否 |
| target | TEXT | 是 |  | 否 |
| revision | INTEGER | 是 |  | 否 |
| diff | TEXT | 是 | '{}' | 否 |
| applied_at | TEXT | 是 |  | 否 |
| result | TEXT | 是 |  | 否 |

## environments

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| provider_id | TEXT | 是 |  | 否 |
| name | TEXT | 是 |  | 否 |
| state | TEXT | 是 |  | 否 |
| last_probe_at | TEXT | 否 |  | 否 |
| warm_until | TEXT | 否 |  | 否 |
| detail | TEXT | 是 | '{}' | 否 |

## events_global

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| seq | INTEGER | 否 |  | 是 |
| type | TEXT | 是 |  | 否 |
| payload | TEXT | 是 | '{}' | 否 |
| ts | TEXT | 是 |  | 否 |

## evidence

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 是 |  | 否 |
| kind | TEXT | 是 |  | 否 |
| source | TEXT | 是 |  | 否 |
| path | TEXT | 是 |  | 否 |
| sha256 | TEXT | 是 |  | 否 |
| summary | TEXT | 是 | '' | 否 |
| created_at | TEXT | 是 |  | 否 |

## job_runs

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| template_id | TEXT | 是 |  | 否 |
| schedule_id | TEXT | 否 |  | 否 |
| scheduled_at | TEXT | 否 |  | 否 |
| created_at | TEXT | 是 |  | 否 |
| idempotency_key | TEXT | 是 |  | 否 |
| state | TEXT | 是 |  | 否 |
| attempt | INTEGER | 是 | 0 | 否 |
| priority | INTEGER | 是 | 0 | 否 |
| deadline_at | TEXT | 否 |  | 否 |
| started_at | TEXT | 否 |  | 否 |
| finished_at | TEXT | 否 |  | 否 |
| verdict_id | TEXT | 否 |  | 否 |
| error_code | TEXT | 否 |  | 否 |
| detail | TEXT | 是 | '{}' | 否 |

## job_templates

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| name | TEXT | 是 |  | 否 |
| plugin_id | TEXT | 是 |  | 否 |
| environment_id | TEXT | 是 |  | 否 |
| config | TEXT | 是 | '{}' | 否 |
| config_schema_version | TEXT | 是 |  | 否 |
| verification_policy | TEXT | 是 |  | 否 |
| recovery_policy | TEXT | 是 |  | 否 |
| enabled | INTEGER | 是 |  | 否 |
| created_at | TEXT | 是 |  | 否 |
| updated_at | TEXT | 是 |  | 否 |

## notifications

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 否 |  | 否 |
| channel | TEXT | 是 |  | 否 |
| status | TEXT | 是 |  | 否 |
| attempts | INTEGER | 是 | 0 | 否 |
| sent_at | TEXT | 否 |  | 否 |
| error | TEXT | 否 |  | 否 |

## plugins

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| name | TEXT | 是 |  | 否 |
| version | TEXT | 是 |  | 否 |
| api_version | INTEGER | 是 |  | 否 |
| capabilities | TEXT | 是 | '[]' | 否 |
| config_schema | TEXT | 是 | '{}' | 否 |
| error_map | TEXT | 是 | '{}' | 否 |
| requirements | TEXT | 是 | '{}' | 否 |
| enabled | INTEGER | 是 |  | 否 |
| installed_at | TEXT | 是 |  | 否 |
| config | TEXT | 是 | '{}' | 否 |
| config_revision | INTEGER | 是 | 0 | 否 |

## request_idempotency

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| key | TEXT | 否 |  | 是 |
| scope | TEXT | 是 |  | 否 |
| run_id | TEXT | 是 |  | 否 |
| created_at | TEXT | 是 |  | 否 |

## resource_leases

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| resource_id | TEXT | 是 |  | 否 |
| run_id | TEXT | 是 |  | 否 |
| owner | TEXT | 是 |  | 否 |
| state | TEXT | 是 |  | 否 |
| acquired_at | TEXT | 是 |  | 否 |
| expires_at | TEXT | 是 |  | 否 |
| renewed_at | TEXT | 否 |  | 否 |

## resources

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| type | TEXT | 是 |  | 否 |
| name | TEXT | 是 |  | 否 |
| capacity | INTEGER | 是 | 1 | 否 |
| detail | TEXT | 是 | '{}' | 否 |

## run_events

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 是 |  | 否 |
| seq | INTEGER | 是 |  | 否 |
| type | TEXT | 是 |  | 否 |
| ts | TEXT | 是 |  | 否 |
| payload | TEXT | 是 | '{}' | 否 |

## run_phases

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 是 |  | 否 |
| phase | TEXT | 是 |  | 否 |
| attempt | INTEGER | 是 |  | 否 |
| state | TEXT | 是 |  | 否 |
| started_at | TEXT | 否 |  | 否 |
| finished_at | TEXT | 否 |  | 否 |
| timeout_seconds | INTEGER | 是 |  | 否 |
| detail | TEXT | 是 | '{}' | 否 |

## schedules

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| name | TEXT | 是 |  | 否 |
| kind | TEXT | 是 |  | 否 |
| expr | TEXT | 否 |  | 否 |
| at | TEXT | 否 |  | 否 |
| timezone | TEXT | 是 |  | 否 |
| catch_up | TEXT | 是 |  | 否 |
| window_minutes | INTEGER | 是 |  | 否 |
| coalesce | INTEGER | 是 |  | 否 |
| priority | INTEGER | 是 |  | 否 |
| deadline_minutes | INTEGER | 是 |  | 否 |
| preheat_minutes | INTEGER | 是 |  | 否 |
| keep_warm_minutes | INTEGER | 是 |  | 否 |
| job_template_id | TEXT | 是 |  | 否 |
| enabled | INTEGER | 是 |  | 否 |
| next_run_at | TEXT | 否 |  | 否 |
| created_at | TEXT | 是 |  | 否 |
| updated_at | TEXT | 是 |  | 否 |

## settings

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| key | TEXT | 否 |  | 是 |
| value | TEXT | 是 |  | 否 |
| updated_at | TEXT | 是 |  | 否 |

## verdicts

| 列 | 类型 | 非空 | 默认值 | 主键 |
|---|---|---|---|---|
| id | TEXT | 否 |  | 是 |
| run_id | TEXT | 是 |  | 否 |
| status | TEXT | 是 |  | 否 |
| confidence | REAL | 是 |  | 否 |
| reason | TEXT | 是 |  | 否 |
| policy_id | TEXT | 是 |  | 否 |
| checks | TEXT | 是 | '[]' | 否 |
| evidence_ids | TEXT | 是 | '[]' | 否 |
| created_at | TEXT | 是 |  | 否 |
