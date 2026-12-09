<!-- nature: evidence -->
<!-- 本文件由 python scripts/gen_docs.py 生成，勿手改 -->

# 端点清单

来源：`core/api/app.py` 的 `ROUTES`，共 36 条；路径为 `/api/v1` 前缀后的标准形（去前缀、留 `{参数}` 捕获），按（路径、方法）排序。
流式端点不经 `ROUTES`：全局与单运行事件流见 `core/api/app.py` 的 `event_frames` 与 `run_event_frames`。
说明列取处理器 docstring 首行，无 docstring 时为空。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /advisor/suggest | 请求一次 AI 建议；缺席三路径返回 200 与 disabled 弃权应答。 |
| GET | /environments | 环境列表。 |
| GET | /environments/{id} | 环境详情与状态。 |
| POST | /environments/{id}/prepare | 手动预热：把环境带向 ready；环境 busy 时按 409 拒绝。 |
| POST | /environments/{id}/reset | 手动复位：任何状态先回 booting，成功后等探针确认 ready。 |
| GET | /export | 导出 zip：settings、plugins、job_templates、schedules、runs 摘要。 |
| GET | /health | 服务存活与自身信息；能力清单由路由表派生，端点与清单不会漂移。 |
| POST | /host/drain | 请求排水停机：置位停机事件，调度停止接新作业，在跑作业到阶段边界收尾。 |
| POST | /host/tasks/register | 按定义文件重新注册 P0 计划任务清单，返回逐任务结果。 |
| GET | /job-templates | 模板列表，按创建时间排序；config 的凭据键在应答里置 null。 |
| POST | /job-templates | 新建模板；字段缺省取空 payload 与启用态，config 按插件 schema 校验。 |
| DELETE | /job-templates/{id} | 删除模板；仍被调度或运行引用时按 E_CONFLICT 拒绝。 |
| GET | /job-templates/{id} | 模板详情；应答带内容 ETag（按库内原值算），config 凭据键置 null。 |
| PUT | /job-templates/{id} | 整行替换修改；带 If-Match 时校验当前 ETag，合并后的 config 按插件 schema 校验。 |
| GET | /notifications | 通知记录列表；过滤与截断口径见 docs/04-契约-接口.md，端点只读、不写事件。 |
| POST | /notifications/test | 测试通知渠道：单次真实投递，结果结构化返回。 |
| GET | /plugins | 插件列表。 |
| GET | /plugins/{id} | 插件详情。 |
| GET | /plugins/{id}/config | 当前插件配置与修订号；应答带内容 ETag（按库内原值算），凭据键置 null。 |
| PUT | /plugins/{id}/config | 整份覆盖当前配置；带 If-Match 时校验修订版本，成功返回新修订号。 |
| GET | /plugins/{id}/schema | 插件配置 JSON Schema；契约以 plugins.config_schema 为准。 |
| GET | /resources | 资源列表。 |
| GET | /resources/leases | 租约列表。 |
| GET | /runs | 运行列表；支持 state、template_id、since、until 与 limit。 |
| GET | /runs/{id} | 运行详情：运行本身加阶段、证据与结论。 |
| GET | /runs/{id}/evidence/{name} | 按证据 id 取回证据文件字节；只认本运行的证据，不跨运行泄露。 |
| POST | /runs/{id}/stop | 叫停运行：排队或未开始的立即取消，其余在阶段边界生效。 |
| GET | /schedules | 调度列表，按创建时间排序。 |
| POST | /schedules | 新建调度；带 Idempotency-Key 时按 key 幂等。 |
| DELETE | /schedules/{id} | 删除调度；仍被运行记录引用时按 E_CONFLICT 拒绝。 |
| GET | /schedules/{id} | 调度详情；应答带内容 ETag，供 PUT 的 If-Match 使用。 |
| PUT | /schedules/{id} | 整行替换修改；带 If-Match 时校验当前 ETag，不符按 E_CONFLICT 拒绝。 |
| POST | /schedules/{id}/run | 手动立即跑一次；必须带 Idempotency-Key，同一键重复提交返回同一运行。 |
| GET | /settings | 全部配置项；凭据键只回键名、值为 null（docs/04-契约-接口.md：token 不回显）。 |
| PUT | /settings | 整批写入配置项并按 GET 口径回读全量，写后即可见。 |
| GET | /status | 当前运行、队列、环境状态与最近结论（docs/04-契约-接口.md GET /status）。 |
