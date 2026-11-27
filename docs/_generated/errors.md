<!-- nature: evidence -->
<!-- 本文件由 python scripts/gen_docs.py 生成，勿手改 -->

# 错误码清单

来源：`contracts/errors.py` 的 `ErrorCode`，共 34 个，按定义顺序列出。
类别、默认恢复与 HTTP 状态取自同模块的 `category_of`、`default_recovery`、`http_status`；「—」表示该函数对此码返回 None。

| 错误码 | 常量 | 类别 | 默认恢复 | HTTP 状态 |
|---|---|---|---|---|
| E_BAD_REQUEST | BAD_REQUEST | — | abort | 400 |
| E_AUTH | AUTH | — | abort | 401 |
| E_NOT_FOUND | NOT_FOUND | — | abort | 404 |
| E_CONFLICT | CONFLICT | — | abort | 409 |
| E_BUSY | BUSY | resource | retry | 429 |
| E_PLUGIN | PLUGIN | — | abort | 500 |
| E_PLUGIN_VERSION | PLUGIN_VERSION | config | abort | 409 |
| E_PLUGIN_MANIFEST | PLUGIN_MANIFEST | — | abort | 500 |
| E_PLUGIN_CRASH | PLUGIN_CRASH | script | restart_script | 500 |
| E_CONFIG | CONFIG | config | abort | 400 |
| E_ENV_RESOLUTION | ENV_RESOLUTION | environment | reset_environment | 500 |
| E_ENV_DISCONNECTED | ENV_DISCONNECTED | environment | reset_environment | 500 |
| E_ENV_UNREACHABLE | ENV_UNREACHABLE | environment | reset_environment | 500 |
| E_ENV_WAKE_TIMEOUT | ENV_WAKE_TIMEOUT | environment | reset_environment | 500 |
| E_CONFIG_LOCKED | CONFIG_LOCKED | config | abort | 500 |
| E_CONFIG_CONFLICT | CONFIG_CONFLICT | config | abort | 500 |
| E_CONFIG_INVALID | CONFIG_INVALID | config | abort | 500 |
| E_SCRIPT_TASK_FAILED | SCRIPT_TASK_FAILED | script | restart_script | 500 |
| E_SCRIPT_EXITED | SCRIPT_EXITED | script | restart_script | 500 |
| E_SCRIPT_RESOURCE_TIMEOUT | SCRIPT_RESOURCE_TIMEOUT | script | restart_script | 500 |
| E_VERIFY_UNKNOWN_SCREEN | VERIFY_UNKNOWN_SCREEN | verify | abort | 500 |
| E_VERIFY_NO_EVIDENCE | VERIFY_NO_EVIDENCE | verify | abort | 500 |
| E_ENV_NOT_READY | ENV_NOT_READY | environment | reset_environment | 500 |
| E_PREPARE_TIMEOUT | PREPARE_TIMEOUT | environment | reset_environment | 500 |
| E_SCRIPT | SCRIPT | script | restart_script | 500 |
| E_VERIFY_UNKNOWN | VERIFY_UNKNOWN | verify | abort | 500 |
| E_RECOVERY_EXHAUSTED | RECOVERY_EXHAUSTED | — | abort | 500 |
| E_DEADLINE | DEADLINE | — | abort | 500 |
| E_RESOURCE | RESOURCE | resource | retry | 500 |
| E_RESOURCE_LEASE_LOST | RESOURCE_LEASE_LOST | resource | retry | 500 |
| E_STORAGE | STORAGE | system | abort | 500 |
| E_DISK | DISK | system | abort | 507 |
| E_NOTIFY | NOTIFY | — | — | 500 |
| E_INTERNAL | INTERNAL | system | abort | 500 |
