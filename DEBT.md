# 技术债台账

[返回 README](README.md)

记录所有绕行、欠测试、欠重构、兼容层与手工步骤。规则与评审流程见 [13 · 变更与演进](docs/13-变更与演进.md)。

## 规则

- 编号 `D-001` 递增，不复用、不跳号。
- 每笔债必须有归还期限：具体日期或版本号；写不出期限的当场决定做或不做，不入账。
- 同时未还的债务不超过 20 笔；已满时先还债，再加新功能。
- 每月复审一次；逾期项在阶段体检记录里单列，并说明顺延理由与新期限。
- 已还的条目删除，还债内容进提交说明与 CHANGELOG。
- 绕过门禁的紧急修复必须记一笔，写清绕过了哪几条检查；补齐后删除。
- 事故复盘产生的债同样入账，并在复盘文档里引用编号。

## 字段

| 字段 | 要求 |
|---|---|
| 编号 | `D-001` 形式，递增 |
| 日期 | 记账当天，`YYYY-MM-DD` |
| 债务 | 一句话说清欠了什么，带文件路径或模块名 |
| 原因 | 为什么当时欠下（排期、依赖未就绪、故障止血） |
| 影响 | 不还会怎样：哪条路径会坏、谁会踩到 |
| 归还期限 | 日期或版本号 |
| 状态 | 未还 / 部分还 / 已还 |

## 台账

| 编号 | 日期 | 债务 | 原因 | 影响 | 归还期限 | 状态 |
|---|---|---|---|---|---|---|
| D-002 | 2026-10-27 | `core/supervisor.py` 540 行，连续两次超 docs/11 模块上限 500 | 环境动作端点在既有 509 行基础上加 31 行；拆分属独立重构，不混入本功能卡 | 改动热点继续膨胀，tick 主循环可读性与可测性下降 | 下一张内核重构卡 | 已还（2026-10-27 归还：supervisor.py 216 行；新增 supervisor_disk 103 行、supervisor_environments 167 行、supervisor_leases 126 行、supervisor_recovery 129 行） |
| D-005 | 2026-10-28 | 渠道实现违反 `Notifier` 契约抛出异常时，投递工作线程终止，该条通知的 `pending` 行无终态（`core/notify/delivery.py`） | 契约约定渠道以 `DeliveryResult` 表达失败，投递循环未做异常兜底 | 一处渠道实现缺陷会使整个通知线程停摆，之后的通知全部不再投递 | 下一张通知卡 | 已还（2026-10-31 归还：渠道抛异常折成一次失败尝试并照常退避重试；工作线程再兜一层，任何意外都落失败终态，线程继续服务后续通知） |
| D-007 | 2026-10-28 | tick 抛出的非 IO 异常在 `core/hostops/serve.py` 里没有结构化日志：`_run_core` 只捕 `OSError`/`sqlite3.Error`/`MigrationError`，其它异常经 `finally` 收尾后带 traceback 退出，不写 `serve.run_failed` | 错误契约未定义「程序错误」在 serve 顶层的记账口径 | 核心因程序错误退出时日志台账缺一条可检索的失败事件，排障只能靠 stderr | 下一张宿主卡 | 已还（2026-10-31 归还：`_run_core` 增非 IO 异常分支，写 `serve.run_failed` 带 `error` 与 `error_type` 后再上抛，堆栈仍留在 stderr） |
| D-013 | 2026-10-30 | docs/11 的行数与参数上限被突破：`core/worker/executor.py` 748 行、`WorkerExecutor` 类 633 行、`execute` 61 行、`_run_script` 62 行；`core/hostops/serve.py` 669 行、`_run_core` 88 行；`core/supervisor.py` 的 `Supervisor` 类 376 行、`__init__` 55 行；`Supervisor.__init__`、`WorkerExecutor.__init__`、`ServeLoop.__init__`、`_start_api`、`_bind_api` 参数 5–8 个 | 停机收尾与执行器异步化在既有超限上继续加注入点；拆分与参数收敛属独立重构，不混入功能卡 | 执行器与 serve 是改动热点，类与函数继续变长会让评审与单测难以覆盖；参数表变宽后调用点易错 | 下一张执行器 / serve 拆分卡 | 已还（2026-11-15 归还：serve 五项由卡76-SV（`6b851f6`）、supervisor 三项由卡78-SP（`2ac6dda`）、executor 四项由卡75-D13（`926f908`：模块 774→369 行、`WorkerExecutor` 674→256 行、`__init__` 8→4 参、`execute` 61→37 行）；executor/serve/supervisor 十二项清单条目由卡82 清空） |
| D-018 | 2026-11-02 | docs/11「结构与上限」的既有超限打包 11 项：7 个构造类函数参数 5–7 个（`core/api/app.py::ApiApp.__init__` 7、`core/notify/service.py::NotifyService.__init__` 7、`core/supervisor_environments.py::EnvironmentSupervision.__init__` 6、`core/hostops/environment_actions.py::EnvironmentActionService.__init__` 5、`core/hostops/retention.py::RetentionRunner.__init__` 5、`core/plugins/worker.py::_Reader.__init__` 5、`core/supervisor_leases.py::LeaseSupervision.__init__` 5）、`core/events/evidence.py::EvidenceService.record` 5 参、`core/hostops/upgrade_state.py::record_failed` 5 参、`storage/repositories/resources.py::ResourceRepository.ensure` 5 参、`storage/db/backup.py` 模块 513 行 | 卡61 把结构上限做成机械检查时按现状入允许清单，先让检查入闸；参数收敛与模块拆分属独立重构，不混入质量卡 | 构造与记录类函数参数表偏宽，调用点易错；`storage/db/backup.py` 继续变长后难评审 | 下一张参数收敛卡 / storage 重构卡 | 已还（2026-11-08 归还：`storage/db/backup.py` 按「快照生成与校验 / 导出与修剪」拆开，拆为 `backup.py` 313 行与 `backup_retention.py` 136 行，清单条目随 c2ee3f4 删除。2026-11-14 归还：十个构造与记录函数参数全部收敛到 ≤4，同源参数合成 frozen dataclass，行为不变；`_D018_ENTRIES` 清空） |
| D-019 | 2026-11-13 | 结构上限的机械检查只扫 `core/`、`storage/`、`contracts/`；`tests/` 38 处与 `scripts/` 3 处超限未入检查，按 docs/11 的规模上限尚未机械判定 | 检查随卡61 入闸时按生产三包定范围；测试与工具脚本的既有超限不在同一轮清 | 测试文件与工具脚本继续变长后只能靠评审发现，未入检查的部分不会挡住新增超限 | 下一张测试拆分卡 | 已还（2026-11-14 归还：扫描范围扩到 `tests/` 与 `scripts/`，五处根全扫；41 处既有超限按文件加名字逐条入 `tests/unit/test_structure_limits.py` 的 `_D019_ENTRIES`，实测值取本分支扫描输出，检查器自身超限同记一条；允许清单已清空（卡82）） |
| D-020 | 2026-11-14 | `python -m pytest tests/integration -q` 整目录跑时 `tests/integration/test_end_to_end_run.py::test_due_schedule_runs_to_completion_and_results_are_queryable_over_http` 稳定失败（SSE `recv` 超时，`test_end_to_end_run.py:127`），同一用例单跑通过；干净 `main = f7d5975` 的临时 worktree 上同样复现 | 套件内互扰机制未定：serve 家族、heartbeat 与 SSE 客户端在同一 pytest 进程里的残留状态（端口、互斥量、后台线程、子进程）未被隔离；卡69 的进程级作用域隔离仍不能消除 | 全量门禁的 pytest 轴无法稳定全绿，任何分支都拿不到合并证据：2026-11-14 夜里多张卡的门禁唯一失败就是这一条 | 卡71-SE（套件隔离修复，进行中） | 已还（2026-11-14 归还：卡71-SE `93928cd`，合并 `9cfcbc3`。根因＝调度 2 GiB 磁盘守卫读的是宿主 C 盘真实余量（本机 1.8–2.1 GiB 贴线），e2e 未注入 `disk_free`，整跑时前缀用例先写临时库把余量压到线下，建运行被静默拒绝、事件流沉默 30 秒致探针超时；卡69 的端口与互斥量隔离无效，因为共享的是磁盘不是进程状态。修法＝e2e 注入 `STABLE_DISK_FREE`（100 GiB，WARN 线之上），口径写进 docs/12 集成测试一节） |
| D-021 | 2026-11-14 | 宿主 C 盘 100 GB 只剩 1.76–2.1 GiB（1.8%），贴着 2 GiB 建运行守护线：serve 起来后每个计划的建运行都被静默拒绝（每轮 `supervisor.schedule_disk_guarded` 只记 DEBUG，仅首次一条 `host.disk_full_guard` 边沿事件），平台在这台机器上实际不调度 | 数据根可落在任意卷，但打包形态原本靠 exe 位置推断；系统盘余量被系统、临时目录与工具链挤占，清理属环境动作 | 本机做真机或集成验证时「计划不触发」容易被误判成代码缺陷；门禁与用例随宿主余量漂移 | 宿主清理 / 部署搬家 | 已还（2026-11-14 归还机制：`resolve_data_root` 支持 `LAP_BACKSTOP_DATA_ROOT` 覆盖、只收绝对路径，计划任务两种形态都把 `--data-root` 写进动作，docs/08「路径布局」写明数据根必须在非系统盘，本机定 `D:\lap-backstop\data`。2026-11-15 归还余量侧：用户级 `TEMP`/`TMP` 改指 `D:\lap-work\tmp\user-temp`，pytest 临时根离开系统盘；C: 余量 5.77 GiB 高于 2 GiB 建运行线；门禁磁盘轴由 e2e 注入 `STABLE_DISK_FREE` 钉住，不再随宿主余量漂移） |
| D-023 | 2026-11-15 | `probe` 的分辨率判据直接拿 adb 截帧宽高与 `screen_size`（1280×720）比：本机 `wm size` 报 720×1280，原生通道取到 1280×720，两者方向不同 | 分辨率口径按游戏横屏定，未在「游戏未在前台」与「横竖屏切换」两种现场核过 adb 截帧的实际方向 | 游戏未在前台或方向未定时，就绪的环境可能被误判 `E_ENV_RESOLUTION` / `failed`，probe 与门控一起误报 | 下一次真机采帧（游戏在前台）时实测 adb 截帧尺寸后定口径 | 已还（2026-11-15 归还：真机同刻双通道对比，adb 截帧实测 1280×720，与原生通道一致；`wm size` 报的 720×1280 只是物理基尺寸，两通道像素均值差 0.212、0.27% 差异来自加载动画） |
| D-028 | 2026-11-16 | `gate_quiet.py` 在门禁真红时死锁 22 分钟：pytest 失败输出（traceback）超过 64KB 管道容量，`gate.py` 卡在末行写 stdout，而 gate_quiet 只在子进程退出后才读管道，双方互等 | gate_quiet 以 `stdout=PIPE` 启动门禁且退出后才 `read()`；真红输出不受控 | 门禁真红时被误判为假死或卡死，排障多花 20 分钟以上；红卡上白等 | 技能 zcode-auto-workflow 下次发版修复（改流式读或重定向）；资产仓未 push | 已还（2026-11-16 归还：资产仓 `8f4ff46`、技能 2.11.1——`gate_quiet.run_once` 的输出改落临时文件，退出后读尾巴并截到 4000 字符，写端不再受管道容量限制；造红验证＝同一条 300KB 输出命令在旧形态下 20 秒不退出、新形态 5.9 秒返回退出码 1，端到端 `--attempts 1` 42 秒返回；`tools/install_skills.py` 已同步安装副本。`gate_redirect.py` 仍可用但不必需） |
| D-029 | 2026-11-16 | watcher 两个终态漏报盲区：其一 `interrupted` 被当终态，实测 ZCode 会先写 interrupted 再续跑并写 completed（03:03→03:05）；其二 ZCode 完成后会改写任务标题，按「标题以卡码开头」匹配的 watcher 会漏报（卡98-DC 完成后标题被改为「校正 docs/arknights/07 文档口径」，前缀失配） | watcher 用 tasks-index 标题前缀识别任务，而标题可被 ZCode 覆写；interrupted 是中间态 | 终态晚发现或漏发现，补位与合并被延迟，极端情况下整夜空等 | watcher 改为按 session id 匹配（未定档期）；脚本在 `D:\lap-work\tmp\watch_cards.py` | 部分已还（`interrupted` 持续 ≥120 秒才算终态，2026-11-16 已修）；标题改名盲区未还 |
| D-030 | 2026-11-17 | 本机「TCP 连接被拒」要 2.0–2.06 秒才返回 10061：回环（127.0.0.1 / 127.0.0.2 / ::1）、本机 LAN IP、同网段目标一致慢；已监听端口 0.2–0.8ms、UDP 拒绝 0.3ms 正常 | pktmon 抓包（2026-11-17 03:24）：SYN 约每 507ms 重发一次、共 5 次，每次 RST 都在 0.1ms 内返回却被接收路径丢弃（DropReason 含 `Arbitration unhandled`、`INET: received RST`），客户端直到第 5 次才收到拒绝；停掉 360AntiAttack、heyboxfilter 后仍 2 秒，XLWFP、ACE-BOOT 不支持热停（STOP_PENDING）、360netmon 拒绝停止（SC 1052），未定位到具体过滤层 | 门禁 pytest 轴：hostops doctor 与端口探测类用例每例付 2 秒（`tests/unit/test_hostops_doctor.py` 走真实探测时单文件 79 秒）；产品 `doctor` 每轮多 2 秒 | 下次重启窗口做驱动停用验证；2026-11-24 前定去留 | 部分已还（2026-11-17：产品 `core/hostops/doctor.py::_port_listening` 改非阻塞 + `select`，实测端口探测 2024ms→211ms、`doctor` 端到端 0.9 秒；测试假探针同步。根因未定） |
| D-031 | 2026-11-20 | `scripts/gate.py --full` 的 pytest 轴实测 738.3 秒（1740 例，2026-11-20 00:04），与此前同一台机器的 380.0–436.3 秒相差近一倍，距 900 秒预算只剩约 162 秒 | 宿主负载随时段波动：晚间另有工具进程与会话在跑；pytest 轴仍串行执行全部 1740 例 | 晚间负载高时门禁可能再次在无缺陷时被截停（D-027 的形态），交付被拖延且截停后无失败明细 | 下次 `--full` 复测并记录时间（2026-11-27 前）；若再现 ≥700 秒，按包切片或再评估预算 | 部分已还（2026-11-22 复测：空闲窗口 513.7 秒 PASS；并行卡在场时 900 秒预算仍会被打穿——15 万级耗时来自 serve 家族抢占机器级互斥量，口径改为「卡收工后串行跑门禁」；门禁结构改造未立项，见 `TASKS.md`） |
| D-033 | 2026-11-21 | `plugins` 表生产零写入：全仓无 `INSERT INTO plugins`，真实部署下 `GET/PUT /plugins/{id}/config` 与 `GET /plugins/{id}/schema` 必 404 | 插件注册落库链路未立项；当夜只补了保存期 schema 校验 | 插件配置页与 schema 表单无数据来源；`plugins.config` 也没有运行消费方（运行配置只来自模板 config），端点定位失效 | 2026-12-12 前定注册链路归属 | 未还 |
| D-034 | 2026-11-21 | 配置 schema 迁移链缺失：`config_migrations` 只解析无执行点、`x-schema-version` 零读取、`config_schema_version` 不比对、`core.config_migrated` 事件连枚举都没有 | 迁移语义未定（保存期还是装配期） | schema 升级后旧模板静默沿用：无 default 补齐、无迁移事件，作业可能按过期字段跑 | 2026-12-12 前 | 未还 |
| D-035 | 2026-11-21 | phase 超时未接线：`run_phases.timeout_seconds` 恒 0，docs/02 承诺的每 phase 超时不存在 | 实现与文档口径不一致，未定改哪边 | 单个 phase 卡死只能等运行级 deadline（默认 30 分钟），作业白占资源 | 2026-11-28 前定口径 | 未还 |
| D-036 | 2026-11-21 | 派发节律未成文且无公平性设计：每轮至多派发一个运行；recovering 首轮遇占租环境仍会吃掉一次派发位 | 121-DL 只修排队活锁，未改节律 | 多环境并发排队时吞吐受限，recovering 首轮空转一轮 | 2026-12-05 前 | 未还 |
| D-040 | 2026-11-22 | 三条审查残余：①备份快照是全库 `VACUUM INTO`（`storage/db/backup.py:172`），含 `api.token`、模板 config 凭据与 `config_revisions.diff`，与 docs/08:175、docs/03:959「备份不包含 token 与密钥」冲突；②模板 `plugin_id` 可路径遍历读任意目录 `config.schema.json` 并回显 schema 片段（`core/api/registry_store.py:112-119`）；③`GET /export` 的 `runs.json` 全量无上限（`core/api/export_api.py`），内存与耗时随 job_runs 行数线性放大 | card120-AT 审查发现（F3/F4/F5），卡126-CM 只还 F1/F2：快照是恢复源、脱敏即破坏恢复（docs/08:187-194），F4/F5 超出当卡容量 | 备份额外拷贝或分享时快照内凭据随行；持 token 者可借 plugin_id 探测宿主文件；大库导出拖住请求线程 | 2026-12-12 前 | 未还 |
| D-041 | 2026-11-22 | 三处残余未设上限：`ctx.emit` 与插件日志字段的载荷文本无上限（只被 8 MiB 协议单行上限兜住）；协议越界仍按 ADR 0010 决策 7 结束进程树（是否降为单次调用失败未决）；插件日志字段的深嵌套序列化未收（`core/plugins/worker.py:89`） | 卡124-UL 按卡面边界只修五个已复现入口，emit/日志载荷与 crash 口径属 ADR 级或低频路径 | 超大 emit 载荷仍会撞 8 MiB 单行上限导致 worker 重启；协议越界杀整棵进程树对偶发越界偏重；深嵌套日志字段在 worker 内序列化仍有栈风险 | 2026-12-26 前 | 未还 |
| D-042 | 2026-11-22 | API 面五个残余：①未鉴权请求的传输层校验（`Last-Event-ID`、`Content-Length`、正文上限）先于鉴权，且错误文案回显原始输入（`core/api/server.py:278-283`、`:300-324`）②SSE 慢客户端被 30 秒写超时断流、没有 `event: reset` 帧（`core/api/events_api.py:195-245`；docs/01 P-805、docs/06:92 承诺提示重新同步）③SSE 单轮积压 `fetchall` 全量成帧、内存随积压线性（`:219-245`）④HTTP 层无连接数与速率上限，未鉴权请求逐条写 INFO 日志（`core/api/server.py:71-75`）⑤文档口径冲突：`api.host`、`api.remote_enabled` 与「只经 tailnet」三处互斥（docs/01:104、docs/03:931、docs/03:934） | 127-AA 审查发现；卡130-AL 只还 F1 与 F3，②③④属流协议与传输层改造、⑤属口径拍板，均超出当夜容量 | 慢客户端断流无提示、积压时服务内存放大、未鉴权请求可刷日志与占连接；口径冲突会让部署按错的文档配置监听面 | 2026-12-06 前 | 未还 |
| D-043 | 2026-11-22 | 调度时间语义五个残余：①补跑枚举无上界（`catch_up=skip` 也全量枚举，365 天 525601 点/1.9 秒/52 MiB；`window` 且 `coalesce=false` 一次 tick 建 10081 run/5.7 秒，`core/scheduler/occurrences.py:178-184`）②`run_once` 补点越过 deadline 出生即 failed/E_DEADLINE 并产生失败通知噪声③不可能日历 cron 与过去 `at` 被静默接受（每 tick 重算 4 年窗口、零可见性）④`catch_up_paused` 只裁已到点分支，预热分支照建 run 占租约（`core/scheduler/scan.py:140-160`）⑤时钟回退时调度侧静默停摆，只有环境侧一条 `host.suspended` | 128-AT 审查发现；卡129-SC 只还 F1 与 F3，①②需要「补跑裁剪 + 每 tick 闸门」设计、③④⑤属口径与可观测改造 | 长跳一次 tick 超 1 秒节拍并线性放大；窗口策略可被一次建出万级 run；不可能计划永不触发却每 tick 耗 CPU | 2026-12-06 前 | 未还 |
| D-044 | 2026-11-22 | `docs/04-AI服务.md` 输入契约把 `evidence` 定义为对象数组（含 `id`/`kind`/`path`/`sha256`），代码 `contracts/types.py:294` 是 `tuple[str, ...]`（证据 id 序列）；卡132-CA 契约对齐未收口此漂移 | 卡132 卡面明确「不动 evidence 字段形态，证据组装是 A4」，攻击卡 AUDIT-132-CA F1 独立确认漂移真实 | 契约真源二义：按 docs/04 写新 Advisor 调用会得到与契约类型不符的入参；A4 证据组装时须明确以哪边为准并同步文档或类型 | A4 证据组装卡 | 未还 |
