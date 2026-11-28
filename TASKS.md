# 任务清单

只记还没做的事。做完的进提交说明或交接账本。

## 宿主运维自动化（docs/08 已按现状收敛，下列为待实现的能力）

- [ ] 周备生产入口：`prune_backups` 支持 weekly 档，但计划任务只产 daily 快照，周备没有生产路径；补计划任务或让 weekly kind 产出快照。
- [ ] 冷启动采样：开机到模拟器可用、到游戏主界面，至少 10 次，记录 P50/P95；2026-11-17 三次真机样本（[arknights/06](docs/arknights/06-登录与覆盖层素材.md)）已覆盖模拟器启动 21.5–59.4 秒、无热更时游戏到准备画面 46–111 秒、开始唤醒到主界面 59–95 秒；还差 7 次，且「开机 → 模拟器可用」只有一次开机样本。
- [ ] 热更段判据：`释放神经递质` 与 `检查资源完整性` 两段没有模板，`LAUNCH` 180 秒先超时，带热更的冷启动必然失败（2026-11-17 真机 119 帧全 `UNKNOWN`）；判据与超时按增量大小取值。
- [ ] 今日配给小弹窗判据：主界面后约 3 秒弹的「今日配给」（居中奖励 + 底部 ✓）签到锚点 0.4423、主界面锚点全落空，判 `UNKNOWN`；它落在门控连帧窗口之后，撞上就判非主界面。
- [ ] 公告遮罩等待窗：半模糊遮罩段 17 秒以上才出版面，期间主界面锚点全落空、判读无结论；补「仍在加载」的判据与超时口径。
- [ ] 回归页处置与退出路径：整屏「欢迎回来」页没有关闭件——面板 × → 欢迎页 → 返回 → 面板 → 返回 → 退出确认（取消 `(448,496)`）→ 主界面；导航控制器要覆盖这条路径。
- [ ] 就绪状态机：剩余＝页面状态的 `OVERLAY` 态（判定器只有 `HOME`/`OTHER`，覆盖层只在登录流程认每日签到）与「低分重采稳定帧复测」（[arknights/03](docs/arknights/03-主界面判定与导航.md)）；进程/窗口/adb 判据、门控连帧确认与未知画面 `run.signal` 已落地。
- [ ] 导航控制器接线：主界面判定器适配 `ScreenJudge` 端口并接入门控——控制器与端口已在 `plugins/maa/vision/navigation.py`，适配器与返回键生产实现在 feat/card85-login-navigation 分支（navigation 开关默认关）；退出确认框取消、覆盖层处置属覆盖层卡。
- [ ] 登录判据补三态：登录界面 `开始唤醒` 灰态（账号被登出）、协议更新停手、回归专属覆盖层只记录不处置——判读与合成帧用例没有实现，判据口径见 [07](docs/arknights/07-登录流程状态机.md)。
- [ ] 每日签到：剩余＝从主界面「今日配给」入口点开的到达形态（[arknights/06](docs/arknights/06-登录与覆盖层素材.md) 两种到达形态都要认）；自动弹出的面板判读与关闭处置已落地并有真机验收，不代做领取。
- [ ] MuMu 原生截图通道收尾：剩余＝浸泡期稳定性与失效条件；`NemuIpc` 取帧超时与超时事件生产写入口已接入（卡84-FT、卡95-TE 已合入），导航循环走原生通道已随 feat/card85-login-navigation 合入。
- [ ] `NemuIpc._connect` 等 ctypes 阻塞点无超时保护（`plugins/maa/vision/mumu_frames.py`）：`nemu_connect` 与 `nemu_disconnect` 在调用线程同步执行，DLL 卡死会拖住取帧调用方；现有 worker 线程超时只罩住 `_grab` 的取帧段，另卡处理。
- [ ] 覆盖层模板：维护、更新、掉线、退出确认的判读模板；退出确认的处置按 [arknights/03](docs/arknights/03-主界面判定与导航.md)、[07](docs/arknights/07-登录流程状态机.md) 是「点取消」，现实现停手不点。每日签到面板的识别与处置已落地。
- [ ] 公告与限时活动的判读锚点：`_handle_overlay` 有处置分支但没有对应模板，真机不会命中；每日签到已具备锚点与关闭处置。
- [ ] 门控：开始唤醒失败急停（环境 ready 才放行 MAA 已由 prepare 主界面门控落地）。
- [ ] 脚本 adapter：binding 模式的驱动（复用常驻 asst 实例）；GUI 模式启停与日志信号采集已落地。
- [ ] verifier：结束画面与异常画面模板（任务集核对、理智采样证据已落地）。
- [ ] 验证三档：screen 与 dual 两档的画面证据判定没有实现，`MaaVerifier` 只按 `gui.log` 段给结论；`verify_mode` 档位开关在 feat/card89-verify-mode 分支，screen 档在该分支恒记 unknown。AC-3 要求三档都能给出结论、证据缺失记 unknown。
- [ ] recovery：重启模拟器的恢复动作与恢复动作的真机实跑证据；重连与重启游戏由环境复位落地，停手通知由恢复策略预算耗尽落地。
- [ ] 7 天无人值守浸泡，记录失败分类与修复：真机浸泡未跑；虚拟时钟 7 天浸泡场景在 feat/card88-soak-seven-days 分支（tests/scenarios/test_soak_seven_days.py，六用例）。

验收：连续 7 天按调度完成，失败可恢复或通知；每天人工干预 0 次。

## P2：MAAEnd 插件与终末地环境

- [ ] 确认 MAAEnd 的启动方式、日志、完成信号、配置结构。
- [ ] 环境 provider：终末地客户端/模拟器。
- [ ] 脚本 adapter：启动、观察、停止、恢复。
- [ ] verifier：任务集或等价完成证据。
- [ ] 用第二个插件回归内核契约；修正抽象后再冻结 API v1。
- [ ] 插件配置 schema 升级/迁移（`x-schema-version`）：保存时校验已落地（卡117-SV），加载与升级后的校验及 `config_migrations` 迁移流程未实现（docs/05 配置 schema 一节）。

验收：同一套内核、同一套调度/资源/事件，不改内核即可托管 MAAEnd。

## P3：客户端与远程

- [ ] 六个页面：总览、作业、运行详情、环境、插件、设置；先按 390 宽手机全功能验收，再补宽屏布局。
- [ ] schema 驱动表单：调度、作业模板、插件配置；手机宽度下只折叠分组，不删字段。
- [ ] 手机 App 安装壳：地址引导页 + WebView 加载同一页面；六页全写。

验收：手机在外能完成六页全部读写；断线重连可用；390 宽与 1024 宽可用操作一致。

## P4：扩展

- [ ] 派发公平性（多候选/加权/多线程派发）未设计。
- [ ] AI Advisor：未知画面分诊、失败归因、公告解读、识别辅助、自然语言编排。
- [ ] 多机 Runner：远程执行、设备身份、密钥管理。
- [ ] 工作流插件：用户可编排的步骤流。
- [ ] 第二款游戏环境接入。
- [ ] 跳过当天：一次发生点跳过不产生运行，记事件，界面提供入口。

## 文档口径

- [ ] P7 重命名与归档时同步核对代码注释与配置里的文档文件号引用（`contracts/context.py`、`config/defaults.toml`、`core/supervisor_leases.py` 等按文件名引用 docs/05、docs/09 的注释），统一为新编号与文件名。

- [ ] P7 状态机指针同步：`docs/03-数据模型与接口.md:12`（「运行与环境的状态机见 [02]」）、`:47`（「state 取值与迁移见 [02] 状态机 JobRun」）、`:75`（「state 枚举见 [02] 状态机 Environment」）与 `docs/04-契约-接口.md:239`（「枚举见 [02] 状态机 JobRun」）四处仍把状态机指到 02；02 的 `## 状态机`（`docs/02-架构.md:79-81`）已只剩一句指针，表体与迁移条件在 [05 篇](docs/09-调度与作业语义.md) 的 `## 状态机` 节（131 行起：`### Environment` 133、`### JobRun` 149、`### 状态迁移` 166、`### Phase` 192、`### ResourceLease` 203）。改指 09 并核全仓无「见 02 状态机」类残留（156-F1）。
- [ ] P7 散文状态枚举定口径：`docs/01-需求与边界.md:50`（P-205「leased → released」与 expiring 事务说明）、`:58`（P-301 JobRun 十二状态箭头链）、`docs/03-数据模型与接口.md:89`（resource_leases「state 只有 leased / released」与 free 口径）在需求/表结构篇复述状态名，与 [05 篇](docs/09-调度与作业语义.md) 状态表双写，改状态机要两处同步。若按「唯一清单」口径治理，P-301 链改指 09 状态机节；需求层是否允许散文复述需拍板（156-F3）。
- [ ] P7 归档旧篇：旧 `docs/04-AI服务`、`docs/06-图形界面`、`docs/07-Android客户端`、`docs/08-宿主与运维`、`docs/10-工程宪法`、`docs/11-代码规约`、`docs/12-测试与质量门禁`、`docs/13-变更与演进`、`docs/14-开源与许可` 移入 `archive/docs-v2-<归档日>/` 后，同步改 `docs/00-总览与索引.md`（分类与地图）、`README.md` 文档地图（补 09/10/11 三篇）、`AGENTS.md` 阅读入口、`scripts/gate.py` docstring 的「docs/12」引用；`docs/05-插件与适配器`（新 06 篇）与 `docs/09-调度与作业语义`（新 05 篇）是在用篇、不归档。删旧文后红线会显著下降，按实测再下调 `docs/evidence/redlines.toml`。
- [ ] 生成物换行：`gen_docs.py` 落盘 LF，`core.autocrlf=true` 检出 CRLF，重跑后 porcelain 现纯 EOL 型 M；若要天然干净，加 `.gitattributes`（`docs/_generated/** text eol=lf`）或调 autocrlf。
- [ ] AI 端点接线：`POST /api/v1/advisor/suggest` 在 main 的 ROUTES 不存在（卡137/139 在途），08 行为-AI介入 现按「无端点」成文；卡139 合并时在 04-契约-接口 补端点并在 08 挂接。
- [ ] baselines.toml 的 `doc_pages`、`adr_pages` 两键零消费（`scripts/guarded_facts.toml` 未登记对应白名单条目，检查器不读它们）：待接线或删，取值见 [evidence/2026-11-29-受管数字重校.md](docs/evidence/2026-11-29-受管数字重校.md)。
- [ ] single_source 剩余红线随 P7 消化：2026-11-29 实测红线 4 条——MAA 版本两处（docs/08-宿主与运维.md:16、docs/12-测试与质量门禁.md:188，旧文案 6.20）、测试用例数两处（docs/adr/0015-语言策略Python基线Rust替换热点.md:10、:35，历史快照 1,663）；`docs/evidence/redlines.toml` 的 single_source 记录值由卡167-TX 按实测下调，本卡不改（见上一条同目录证据篇备注）。

## 技术验证

- [ ] PLUGIN_EVENTS 白名单是否扩展（现只允许 `run.signal`）：让插件直发更多事件名属契约变更，待 ADR 级评估后再动 `contracts/events.py`（卡164-MT 记账）。
- [ ] MAA 失败分类：开始唤醒失败、掉线、任务出错、更新/维护的显式归类统计；现有计数是 29 天 60 次开跑、44 次完成、8 次掉线、3 轮任务错误（[evidence/2026-11-28-MAA与日常运行观测.md](docs/evidence/2026-11-28-MAA与日常运行观测.md)「日常作业统计」）。
- [ ] MAAEnd 的日志与完成信号样本。
- [ ] 一次性弹窗的复现约束：签到、补给签到、公告同日只弹一次，真机复现需换账号或等次日；写进测试说明与样本准备步骤。
- [ ] 自动登录、计划任务唤醒、BIOS 来电自启的可行性；本机自动登录未开启（AutoAdminLogon=0）已实测（`lap-backstop doctor` 第 10 项只读核对，口径见 [07 篇](docs/07-行为-宿主与运维.md)「自动登录」）。
- [ ] MuMu 原生截图 DLL 的稳定性与失效条件：已有 2026-11-15 真机 5 次 3.3–6.0 毫秒、同刻 adb 236–822 毫秒对照（[arknights/00](docs/arknights/00-方舟日常.md)）；实例重启、多开、窗口遮挡与长时间运行下的失效形态未验。
- [ ] 磁盘与日志增长速度，30 天保留是否可行。
- [ ] Tailscale 在手机上的断线/耗电表现。
- [ ] 状态机对账文案随真源派生：`tests/state_tables.py:19` 的 `DOC_PATH` 改指其他文档时，`:1` 模块 docstring、`:28` 的 `DocumentTableError` docstring 与 `:148` 的「找不到小节」报错仍硬编码「05 契约-调度与作业（docs/09）」，文案不随真源走（搬表时已手工同步过一轮）。改为由 `DOC_PATH` 派生（如 `DOC_PATH.name`），两处 docstring 与报错文案同步（156-F2）。

## 2026-11-21 审查夜遗留

待用户拍板（口径冲突，不直接改）：

- [ ] P-702 取消通知判据：[01](docs/01-需求与边界.md) 写「四类各发一条」，测试断言 `sent == 1` 且 cancelled 跳过（101-TQ / 103-VF 确认成立）。
- [ ] 恢复动作失败「更高一级」的定义：逐级升级，还是直接 abort（114-RC D2，现实现 abort）。
- [ ] `stop all` 批量取消是否存在内核入口（docs/09 承诺，全仓无 `stop_all`，112-DS）。
- [ ] AC-8「同一套」口径：MAA 与 fake 插件是否共用同一套场景用例（101-TQ #8）。
- [ ] [03](docs/03-数据模型与接口.md)「未知字段原样回写」与 [05:244](docs/05-插件与适配器.md)「保存时按 schema 校验」的边界：当夜按前向兼容落地（只强校验已声明字段，不拒绝未知键）。
- [ ] 取消请求生效时机：[03:551](docs/03-数据模型与接口.md)「立即取消」与 [02](docs/02-架构.md)「阶段边界生效」两读并存（102-ES #102-4）。
- [ ] 派发节律「每轮至多一个运行」要不要写成条款、recovering 首轮仍占一次派发位能否接受（见 121-DL 报告第 1 项、112-DS 反向项）。

下一批任务卡（卡文已就绪，见 `D:\lap-work\.zcode\inbox\`）：

- [ ] 插件注册落库链路是否立项（D-033）：`plugins` 表生产零写入，配置端点真实部署必 404。

维护项：

- [ ] `plugins/maa/capabilities/script.py:50-51` 注释宣称「内核保存/加载时按 schema 补齐默认值」，与实现不符（113-SC G-3）。
- [ ] 六个 schema 死字段接线或删声明：`mode`、`launch_timeout_s`、`wake_timeout_s`、`startup_timeout_s`、`sample_interval_s`、`keep_warm_minutes`（113-SC G-7）。
- [ ] 执行线程异常时已在 VERIFYING / CLEANING 的运行不在收口范围，仍会滞留（119-EX 定夺项 2）。
- [ ] `OSError` 白名单不符的错误码归属：现被 environment 收口成 `E_ENV_UNREACHABLE`，是否改 `E_CONFIG`（117-SV 定夺项 4）。
- [ ] `plugins_root` 覆盖部署下配置校验取不到覆盖值（117-SV 定夺项 2）。
- [ ] 历史越界数据（`recovery_policy`、插件 config）不迁移不清洗，何时盘点由用户定（118-RB / 117-SV 定夺项）。
- [ ] 工作区未提交的 8.3 短名修复（`scripts/check_artifacts.py`、`tests/unit/test_check_artifacts.py`）等用户决定是否提交。
- [ ] 本夜新发现但未修的项全部记在 `DEBT.md` 的 D-040 至 D-043；三份猎手回执（`HANDOFF-card120-AT.md`、`HANDOFF-card127-AA.md`、`HANDOFF-card128-AT.md`）待逐条处置。
- [ ] dead-man 心跳的默认 opener 跟随 3xx 重定向，与通知渠道「不跟随」不一致（ADR 0017 §2）：出站校验只判建连前目标地址，重定向落点不受校验，另卡对齐（卡166-DM）。
