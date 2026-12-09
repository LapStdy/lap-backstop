# lap-backstop

<img src="assets/icon/app-icon.png" alt="lap-backstop 程序图标" width="160">

给 Windows 上的外部自动化脚本配一个**调度与监督层**：按计划在正确的时间、正确的环境状态下执行，监督过程，验证结果，失败按策略恢复，任何地方可看可停。

## 项目定义

| 项 | 内容 |
|---|---|
| 目标 | 把一台 Windows 电脑上的自动化脚本托管起来：按时触发，环境就绪才执行，过程可观测，结果有证据，失败能恢复，救不回来立即通知。 |
| 定位 | 通用调度与监督平台。内核不依赖具体脚本与游戏；MAA、MAAEnd 是首批插件。 |
| 用户与场景 | 现阶段个人自用：单人、一台常开的 Windows 电脑，托管《明日方舟》日常（MAA）与《终末地》日常（MAAEnd）；运行时段通常在睡觉或外出。 |
| 形态 | 本机常驻核心 + HTTP API/SSE；客户端为电脑端 WebView2 + 托盘与网页浏览器同源的一份 Web 页面，原生安卓 App 独立实现、全端对等。 |
| 首个里程碑 | MAA 插件完成「预热 → 就绪 → 执行 → 验证 → 通知」闭环，在慢机器上连续 7 天无人值守。 |
| 验收 | 需求编号、非功能指标、安全边界与整体验收判据见 [docs/01](docs/01-需求与边界.md)。 |

平台边界、需求编号与分发口径在 [docs/01](docs/01-需求与边界.md)；进程模型、内核能力与扩展点在 [docs/02](docs/02-架构.md)。

## 现在能做什么

- **调度**：cron / 时间点 / 间隔三类调度；错过补跑（补一次、跳过、窗口内补）、同一发生点合并、优先级与截止时间；预热让慢环境提前进入准备，保温让间隔内的下一次触发不重复冷启动。语义见 [05 · 契约-调度与作业](docs/09-调度与作业语义.md)。
- **资源租约**：环境、账号、GPU 等资源按租约互斥使用，带 TTL 与续租，过期自动回收，排队等租。见 [05 篇](docs/09-调度与作业语义.md)「资源租约」。
- **作业与恢复**：作业按准备、执行、验证、清理四个阶段执行；幂等键保证同一发生点只跑一次，崩溃后按幂等键恢复；恢复策略管重试、退避、升级与停手通知。见 [05 篇](docs/09-调度与作业语义.md)与 [02 · 架构](docs/02-架构.md)。
- **插件契约与隔离**：插件以 manifest 声明能力，在 worker 子进程里经 RPC 调用，不进内核进程、不直连数据库；仓库现有 fake 测试插件与 MAA 插件（环境探测、脚本启停、日志解析、主界面判定、配置投影）。契约见 [06 · 契约-插件](docs/05-插件与适配器.md)，声明与装配的对账表见 [_generated/capabilities.md](docs/_generated/capabilities.md)。
- **事件与证据**：事件追加写入，运行可由事件重建；截图、日志片段、探针结果作为证据落盘、可回放；结论必须带证据。见 [03 · 契约-数据模型](docs/03-数据模型与接口.md)。
- **HTTP 与 SSE**：`/api/v1` 全站 Bearer 鉴权；端点清单与错误码全集由代码生成；两条 SSE 流推送事件。见 [04 · 契约-接口](docs/04-契约-接口.md)与 [_generated/endpoints.md](docs/_generated/endpoints.md)。
- **宿主运维**：计划任务随登录自启、独立看门狗保活、单实例锁、全库备份与证据增量镜像、升级切版本目录与回滚、Tailscale 外出访问。见 [07 · 行为-宿主与运维](docs/07-行为-宿主与运维.md)。
- **AI Advisor（内核能力）**：Advisor 插槽与网关常驻内核；五类建议——未知画面分诊、失败归因、公告解读、识别辅助、编排草稿——依次过四道闸，带预算与降级；不装 Advisor 插件时其余能力照常。见 [08 · 行为-AI介入](docs/08-行为-AI介入.md)。

## 现在不能做什么

- **Web 界面**：仓库没有页面源码与构建产物，内核不提供静态页面托管；电脑端窗口与手机浏览器都没有可加载的页面。
- **Android App**：没有原生安卓工程；形态与验收见 [docs/frontend/00](docs/frontend/00-图形界面.md)。
- **多机执行**：内核只有单机一个执行位置；Runner 插件在 [02 篇](docs/02-架构.md)列为扩展点。
- **MAAEnd 插件**：只有契约草案（[docs/plugins/maaend.md](docs/plugins/maaend.md)），没有插件包与实现。
- **Advisor 的 HTTP 入口**：Advisor 经插件能力调用；接口清单（[_generated/endpoints.md](docs/_generated/endpoints.md)）里没有 advisor 端点。
- **真机闭环**：平台驱动的真机端到端没有验证入口（[13 篇](docs/13-工程-门禁与交付.md)「端到端」节）；Advisor 闭环目前由 fake 插件离线走通（[08 篇](docs/08-行为-AI介入.md)）。

## 文档地图

| 篇 | 文件 | 讲什么 |
|---|---|---|
| 01 · 需求与验收 | [docs/01-需求与边界.md](docs/01-需求与边界.md) | 需求编号、非功能指标、安全边界、整体验收 |
| 02 · 架构 | [docs/02-架构.md](docs/02-架构.md) | 进程模型、内核能力、插件模型、状态机（迁移表在 05 篇） |
| 03 · 契约-数据模型 | [docs/03-数据模型与接口.md](docs/03-数据模型与接口.md) | 数据表、迁移与保留；列清单见 [_generated/schema.md](docs/_generated/schema.md) |
| 04 · 契约-接口 | [docs/04-契约-接口.md](docs/04-契约-接口.md) | 端点行为、SSE、错误码、鉴权；清单见 [_generated/endpoints.md](docs/_generated/endpoints.md) 与 [_generated/errors.md](docs/_generated/errors.md) |
| 05 · 契约-调度与作业 | [docs/09-调度与作业语义.md](docs/09-调度与作业语义.md) | 调度、幂等、补跑、租约、预热保温、恢复 |
| 06 · 契约-插件 | [docs/05-插件与适配器.md](docs/05-插件与适配器.md) | manifest、能力接口、版本、契约测试；能力矩阵见 [_generated/capabilities.md](docs/_generated/capabilities.md) |
| 07 · 行为-宿主与运维 | [docs/07-行为-宿主与运维.md](docs/07-行为-宿主与运维.md) | 宿主基线、自动登录、计划任务、看门狗、单实例、备份、升级回滚、Tailscale |
| 08 · 行为-AI介入 | [docs/08-行为-AI介入.md](docs/08-行为-AI介入.md) | 定位、五用途、四道闸、预算、降级 |
| 12 · 工程-宪法与规约 | [docs/12-工程-宪法与规约.md](docs/12-工程-宪法与规约.md) | 十条不可妥协、依赖方向、命名与错误口径 |
| 13 · 工程-门禁与交付 | [docs/13-工程-门禁与交付.md](docs/13-工程-门禁与交付.md) | 测试分层、门禁轴、完成定义、独立攻击 |
| 14 · 工程-变更与许可 | [docs/14-工程-变更与许可.md](docs/14-工程-变更与许可.md) | 变更类型、ADR、版本与迁移、许可与 NOTICE |
| 15 · 方向候选 | [docs/15-方向候选.md](docs/15-方向候选.md) | 已提出、没有方案与排期的功能方向 |

| 目录 | 内容 |
|---|---|
| [docs/arknights/](docs/arknights/) | 方舟领域：环境与就绪、识别与动作、MAA 操作、主界面判定、登录流程 |
| [docs/frontend/](docs/frontend/) | 前端：图形界面、信息架构、设计令牌（DTCG）、可点原型 |
| [docs/plugins/](docs/plugins/) | MAA 与 MAAEnd 插件设计 |
| [docs/adr/](docs/adr/) | 架构决策记录（ADR） |
| [docs/research/](docs/research/) | 外部调研结论索引 |
| [archive/](archive/) | 历史文档存档 |

## 阅读顺序

新会话按 [01](docs/01-需求与边界.md) → [02](docs/02-架构.md) → [03](docs/03-数据模型与接口.md) → [04](docs/04-契约-接口.md) → [05](docs/09-调度与作业语义.md) → [06](docs/05-插件与适配器.md) → [07](docs/07-行为-宿主与运维.md) → [08](docs/08-行为-AI介入.md) → [12](docs/12-工程-宪法与规约.md) → [13](docs/13-工程-门禁与交付.md) → [14](docs/14-工程-变更与许可.md) 的顺序读：先验收与架构，再契约，后行为，末工程。

文档是否与代码一致，用一条命令核对：`python scripts/gate.py`。

## 工作方式

- **门禁**：`python scripts/gate.py` 按改动面分档——纯文档改动只跑文档对账，代码改动用 import 闭包收窄 pytest；交付与推送前跑 `python scripts/gate.py --full`，分档绿灯不替代它。轴清单与口径见 [13 篇](docs/13-工程-门禁与交付.md)。
- **交付物检查**：`python scripts/check_artifacts.py .`——文档、界面文案、代码注释只写「此刻为真」。
- **完成判据**：门禁全过；新增或修改的行为给得出同一输入的「修复前失败输出 + 修复后通过输出」；合并前有一次非实现者的只读攻击。逐条清单见 [13 篇](docs/13-工程-门禁与交付.md)。
- **账本**：做完的事进提交说明与 [13 篇](docs/13-工程-门禁与交付.md)；没做的事与欠账进 [docs/状态-任务与技术债](docs/状态-任务与技术债.md)，带编号、影响与归还期限；根 `TASKS.md`、`DEBT.md` 为兼容指针。
- **受管数字**：测试用例数、MAA 版本、门禁轴数等数字的全仓唯一真源是 [docs/evidence/baselines.toml](docs/evidence/baselines.toml)；文档提及只能引用该文件或 [_generated/](docs/_generated/) 生成物，核对命令 `python scripts/check_single_source.py`。

## 许可证

源代码与文档以 [AGPL-3.0-only](LICENSE) 发布；版权所有 (C) 2026 LapStdy。第三方引用与程序图标声明见 [NOTICE](NOTICE)，许可选择理由与分发义务见 [docs/14](docs/14-工程-变更与许可.md)。
