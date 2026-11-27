<!-- nature: evidence -->
<!-- 本文件由 python scripts/gen_docs.py 生成，勿手改 -->

# 能力矩阵

来源：声明取 `contracts/manifest.py` 的 `Capability`；装配取 `core/plugins/rpc_host.py` 的 `rpc_capabilities` 分支（AST 抽取 `"能力名" in declared` 形态）。
共声明 6 项、装配 3 项；矩阵按能力名排序。

| 能力 | manifest 声明 | rpc_host 装配 | 状态 |
|---|---|---|---|
| advisor | 是 | 否 | 声明未装配 |
| config_projection | 是 | 否 | 声明未装配 |
| environment | 是 | 是 | 已装配 |
| notifier | 是 | 否 | 声明未装配 |
| script | 是 | 是 | 已装配 |
| verifier | 是 | 是 | 已装配 |

## 声明未装配

| 能力 |
|---|
| advisor |
| config_projection |
| notifier |
