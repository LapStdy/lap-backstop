# 契约规格

客户端侧手写的 HTTP 操作面规格，真源文件是 [`openapi.yaml`](openapi.yaml)。它描述
`core/api/app.py` 的 `ROUTES` 暴露的操作；路由改动与规格改动在同一提交内对齐。

## 文件形态

`openapi.yaml` 的内容是 JSON 语法，同时是合法 YAML：零依赖环境不引 YAML 解析器，
门禁按 `json.loads` 读取。文件含 `openapi`、`info`、`paths` 三段，`x-spec-format`
写明这条读取约定。

`paths` 的键是完整路径——`API_PREFIX`（`/api/v1`）加路由段，参数段写成 `{name}`；
方法用 OpenAPI 的小写键（`get`、`post`、`put`、`delete`）。每条 operation 有唯一
`operationId`、`summary`、与路径模板一致的 `in: path` 参数声明（`required: true`、
`schema.type: string`）与至少一个 2xx 应答条目。

## 校验

门禁轴「契约规格对账」跑：

    python scripts/check_contract_spec.py

它双向比对规格与 `ROUTES`：操作集（方法加路径）、路径参数名、`operationId` 唯一性，
同一路径写两次也判红。差异逐条打印缺条目、多条目、方法不符、路径参数名不符、重复条目
与重名 `operationId`；一致退出 0、有差异退出 1、规格缺失或结构非法退出 2。检查只读，
不改写规格。

## 覆盖边界

- 机械校验层：操作集、路径参数名、`operationId` 唯一性。
- 仅文档层：`summary` 与 `responses` 描述供人阅读，不做回包校验。
- 两条 SSE 流式端点（全局事件流与单运行事件流）走长连接，不进操作集。
- 事件 JSON-Schema 目录与两端 DTO 生成不属于本目录。

## 改法

接口改动与规格改动在同一提交：改 `core/api/app.py` 的路由与
`contracts/spec/openapi.yaml`，再跑一次对账。规格由人手写，禁止脚本从 `ROUTES`
反向生成——手写是这条真源成立的前提（[ADR 0021](../../docs/adr/0021-跨端单一真源.md)）。
