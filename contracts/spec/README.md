# 契约规格

客户端侧手写的 HTTP 操作面规格与事件 JSON-Schema 目录，真源文件是
[`openapi.yaml`](openapi.yaml) 与 [`events/`](events/)。它描述 `core/api/app.py` 的
`ROUTES` 暴露的操作与 `contracts/events.py` 的 `EventType` 事件面、以及事件载荷在
`core/`、`storage/` 写点里真正写出的键；后端改动与规格改动在同一提交内对齐。

## 文件形态

`openapi.yaml` 的内容是 JSON 语法，同时是合法 YAML：零依赖环境不引 YAML 解析器，
门禁按 `json.loads` 读取。文件含 `openapi`、`info`、`paths` 三段，`x-spec-format`
写明这条读取约定。

`paths` 的键是完整路径——`API_PREFIX`（`/api/v1`）加路由段，参数段写成 `{name}`；
方法用 OpenAPI 的小写键（`get`、`post`、`put`、`delete`）。每条 operation 有唯一
`operationId`、`summary`、与路径模板一致的 `in: path` 参数声明（`required: true`、
`schema.type: string`）与至少一个 2xx 应答条目。

`events/` 下每个事件枚举值一份 `<事件名>.schema.json`，文件名里的事件名与 `EventType`
的取值逐字相同（`run.created.schema.json`）。每份含 `$schema`
（`https://json-schema.org/draft/2020-12/schema`）、`title`、`type: "object"`、
`additionalProperties: false` 与 `properties`；`properties` 的键集等于该事件在运行时写点
里真正写出的键集并集——写点才是运行时事实；载荷 TypedDict 是客户端侧声明，字段以写点键集为准。

## 事件键集的两类对账依据

`scripts/event_spec_scan.py` 用标准库 `ast` 扫 `core/`、`storage/` 的事件写入点
（`EventLog.append_global`／`append_run`，插件 `ctx.emit` 汇入点落在后者），按 `EventType`
成员汇总出载荷键集并集。每个事件按三类之一对账：

- 写点：扫出了该事件的写点且载荷键集解析得出，schema 的 `properties` 与并集相等；
  写点侧有、schema 侧没有是「缺属性」，schema 侧有、写点侧没有是「多属性」，
  载荷类型声明过而两边都没有是「两侧缺键」。
- 帧面：只在 SSE 帧里出现、不落库的事件（`heartbeat`），没有写点可依，按载荷类型注解
  对账。
- 无写点：既没有可用写点也不在帧里的事件（如 `deprecation.used`、`host.state`），同样按
  载荷类型注解对账。写点存在但事件名或载荷不是字面量（三元、变量、跨函数传递）时解析
  不出，这类写点进未解析清单并在检查输出里逐条打印，不计入并集。

## 事件名与载荷类型的命名约定

事件名按 `contracts/events.py` 的模块级命名解析载荷类型：把事件名按 `.` 与 `_` 切成词、
每词首字母大写、拼起来加 `Payload` 后缀。`run.created` → `RunCreatedPayload`，
`run.state.changed` → `RunStateChangedPayload`，`advisor.budget_exhausted` →
`AdvisorBudgetExhaustedPayload`。约定解析不到类型时检查器直接判结构非法（退出码 2）。

## 校验

门禁轴「契约规格对账」跑：

    python scripts/check_contract_spec.py

它双向比对规格与 `ROUTES`：操作集（方法加路径）、路径参数名、`operationId` 唯一性，
同一路径写两次也判红；并双向比对 `events/` 与事件写点：事件名集合、每份 schema 的属性
键集与写点并集、形状项（`$schema`、`title`、`type`、`additionalProperties`、`properties`、
任意层级不写 `required`、属性值是对象），事件目录只认顶层普通文件、符号链接判红。
差异逐条打印缺条目、多条目、方法不符、路径参数名不符、重复条目、重名 `operationId`、
缺事件、多事件、多文件、缺属性、多属性、两侧缺键、形状不符；一致退出 0、有差异退出 1、
规格缺失或结构非法退出 2。报告另打印写点分类计数与未解析写点清单，一致时也打印——
对账边界要看得见。检查只读，不改写规格。

## 覆盖边界

- 机械校验层：操作集、路径参数名、`operationId` 唯一性、事件名集合、事件属性键集（对写点并集）、schema 形状。
- 写点覆盖层：字面量载荷全解析；`**` 展开、同模块 helper 返回的 dict、经函数参数传入的载荷回查调用点；再深的传递不追，进未解析清单打印。
- 只锁字段集、不锁必填：载荷类型是 `total=False`，schema 任意层级都不写 `required`，写了判形状不符并点名位置；要改必填先改代码类型。
- 属性值必须是对象（允许空对象 `{}`，不要求写 `type`）；写成 `null` 或标量同样判红。
- 事件目录只认 `events/` 顶层的普通文件：子目录里的 `*.schema.json` 与符号链接入口判红并点名（「多文件：」前缀）；名为 `*.schema.json` 的目录不算 schema；非 `.schema.json` 后缀的文件不进事件面、也不检查。
- 仅文档层：`summary` 与 `responses` 描述供人阅读，不做回包校验；schema 的 `title` 与各属性的 `type` 供人阅读，不做运行期校验。
- 两条 SSE 流式端点（全局事件流与单运行事件流）走长连接，不进操作集。
- 两端 DTO 生成不属于本目录。

## 改法

接口改动与规格改动在同一提交：改 `core/api/app.py` 的路由与
`contracts/spec/openapi.yaml`，再跑一次对账。新增事件必须同时加 `contracts/events.py`
的枚举值与载荷类型、`contracts/spec/events/` 下同名 schema、以及真正写它的代码；
三处缺一即判红。改了写点写出的键，schema 跟着改，对账会把两侧多出的键逐条点名。
规格由人手写，禁止脚本从 `ROUTES` 或 `EventType` 或写点反向生成——手写是这条真源成立的
前提（[ADR 0021](../../docs/adr/0021-跨端单一真源.md)）。
