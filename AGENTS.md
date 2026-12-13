# AGENTS.md · lap-backstop

本目录是长期项目根，本文件每次会话自动加载。项目状态与开工清单见 [README](README.md)。
本文件写约束、判据与指针，不重述背景；用户当次明说的做法优先于本文件。

## 对话与输出

1. 先对齐再动手：任务含糊、要改不可逆的东西、或要动多个模块时，先复述一句「你要的是 X，做完长这样」并给出步骤再动手；任务明确且局限在少数文件时直接做，不为对齐空停一轮。
2. 该问就问成选择题：含糊处一次把要问的成组问完，每条给 2–3 个选项＋推荐；拍板类决定一次只给一个。
3. 发现更优做法先提「建议改成…，因为…」；不自作主张替换，也不明知前提有错照做。
4. 按水位输出：政策层可逐字精确，实现层按门外汉讲；术语首次出现给一句解释或生活化比喻；对方说「不懂／看不懂／黑箱」时先复述诉求，再落到具体场景与候选。
5. 结论先行：第一句给结论或「要不要做」；三句话内到重点；只给可能性、术语不落地、铺垫过长都算没交付。

细则：GitHub `LapStdy/lap-skills-rules` 的 `rules/interaction.md`。

## 认知水位（本工作区）

领域 lap-backstop；水位 政策半懂／实现门外汉（多解释背景与因果，术语先落地再使用）；例外：无。政策/口径层可逐字精确，实现层先说是什么、有什么用、改了会怎样；未列领域同此水位，不跨工作区沿用。

## 方案与修复

1. 这四类先自己做第一性推演再定方案：方案取舍、性能优化、改造范围、跨模块影响。推演由模型自行完成，不加载任何「第一性原理」技能。修复不许直接照抄欠账或审查给出的修法。
2. 定稿前自问三句：这是症状还是原因、会在别处引起什么、什么能推翻它；同类问题第二次出现，把共性根因落成规则或自动检查。

## 交付物通道（硬规则）

交付物 ＝ 文档正文、界面文案、代码注释。

1. 只写「现在是什么」；「原来是什么」「改了什么」「下一步做什么」进聊天、提交说明、任务清单，不进文件。
2. 改 ＝ 整段替换，不是追加。允许删旧版；不允许在旧句后面补一句新的。
3. 界面文案给没参与施工的陌生人看：不出现「占位」「待定」「此处」「TODO」这类施工字。
4. 代码注释只写「为什么」，不写「改了什么」；改了什么由版本历史回答。
5. 记历史的东西豁免：CHANGELOG、交接账本、archive/、迁移说明、测试冻结证据。

规矩与检查器：GitHub `LapStdy/lap-skills-rules` 的 `rules/delivery.md` 与 `tools/check_artifacts.py`（仓库内为 `scripts/check_artifacts.py`）；本文件是操作版，两者冲突以仓库为准。

## 改动范围（硬规则）

改动范围 ＝ 本次请求要求改的文件与行。

1. 不动无关代码：不顺手调格式、改命名、补类型、换写法；不重构没坏的东西。
2. 只清自己造成的孤儿：自己改动弄成没人用的导入、变量、函数一起清；没碰过的死代码不删，记进 `TASKS.md` 或 `DEBT.md`。
3. 不混入独立工作：拆分、抽取、升级依赖、修无关红灯另开一张卡。

范围判据与收件箱：GitHub `LapStdy/lap-skills-rules` 的 `rules/change-scope.md`。

## 工作树（硬规则）

1. 归属固定：ZCode 卡的 worktree 在 `D:\lap-backstop-card<N>`、分支 `feat/card<N>-<slug>`；DSH 会话的 worktree 在仓库内 `.agents/worktrees`、分支 `dsh-*`。两者不建到对方的位置，也不清理对方创建的 worktree。
2. 收尾自检 `git worktree list`，`.agents/worktrees` 与常规 worktree 两套都核对。
3. 不把运行数据放进 DSH worktree：归档该会话会回收干净 worktree，被忽略的文件（如 `data/`）不阻止回收。

## 项目结构（硬规则）

本项目按规范库 `rules/project-structure.md` 的 **Profile B（平台/应用项目）** 组织：顶层目录与根文件是白名单制，不是顺手创建。

1. 顶层目录只允许 `core/`、`plugins/`、`storage/`、`contracts/`、`config/`、`tests/`、`docs/`、`scripts/`、`archive/`，按需加 `research/`；运行数据 `data/`、`logs/` 与本地缓存不进版本库。
2. 根文件只允许 `README.md`、`AGENTS.md`、`.gitignore`、`.gitattributes`、`LICENSE`、`pyproject.toml`、`.importlinter`、`structure-allow.txt`、`TASKS.md`、`DEBT.md`；`assets/` 与 `NOTICE` 是经 [ADR 0018](docs/adr/0018-项目根资产与第三方声明.md) 记录的项目例外。
3. 新增顶层目录或根文件类型先写 ADR 再动手；落位拿不准查 `rules/project-structure.md` 的决策表，不先建目录。
4. `scripts/` 只放平铺、零依赖、可用 `--help` 说明用法的单文件工具；`docs/` 根只放 `.md`，ADR 放 `docs/adr/` 并按 `NNNN-短名.md` 编号。
5. 白名单由门禁轴 `python scripts/check_project_structure.py .` 机械检查：顶层目录与根文件、ADR 命名与编号、`scripts/` 平铺；白名单外的顶层目录或根文件直接判门禁红，新增白名单项先写 ADR，再改检查器的例外表。

## 完成判据（硬规则）

完成 ＝ 项目门禁一条命令退出码 0，不由感觉判定。

1. 门禁：`python scripts/gate.py`，按改动面自动选轴——纯文档跑文档对账、脚本改动跑单元层、代码改动跑 import 闭包命中的用例、判不出一律全量；红了先判假红（单例复跑通过 + 整包全绿），能复现的失败才算缺陷，假红与真红判据见 `rules/gates.md`。
2. 结构：规模上限（函数 50 行、参数 4 个、类 300 行、模块 500 行）由 `python scripts/check_structure.py . --allow structure-allow.txt` 机械检查，函数行数含装饰器行；允许清单是仓库根 `structure-allow.txt`，只缩不涨，新增条目先在状态页技术债一节记账。项目结构白名单由第二条结构轴 `python scripts/check_project_structure.py .` 机械检查：顶层目录与根文件、ADR 命名与编号、`scripts/` 平铺，跳过表与 ADR 0018 的例外见该脚本。
3. 交付物：`python scripts/check_artifacts.py .`；WARN 不阻断，但交付前同样清零；确属误报在该行加 `artifact-check: ignore`。
4. 回复正文报两行：`门禁：PASS（N 条轴，模式 X）` 与 `交付物检查：PASS（N 个文件）`。交付与推送前另跑 `python scripts/gate.py --full` 并报它的结论，分档绿灯不能替代全量。
5. 跑门禁前关掉 MuMu 与游戏，实例开着会把 pytest 顶到单条 900 秒上限；`--full` 在本机空闲窗口实测约 4 分钟（pytest 168–222 秒 / 2,123 例，分档纯文档约 3 秒），全量放后台跑，只读一行状态文件。跑之前把 `TMP`/`TEMP` 指到仓外：本机默认临时目录在 `D:\lap-work`（本身是 git 仓），指进去会让整包 pytest 慢到三倍以上，并让 `scripts/install_git_hooks.py` 的用例误判仓库根、把 git hook 装到错的位置。日志 30 秒不写且 python 进程 CPU 近零即判假死，清进程后重跑。
6. 证伪证据：新增或修改的行为，交付时必须给出同一输入的「修复前失败输出 + 修复后通过输出」。只有绿、没有红的交付按未验证处理，不算完成。
7. 测试可重复性：假件注入、断言不变量、禁止逐字节比对含时间的产物，细则见 `rules/testing.md`。
8. 独立攻击：合并前必须有一次由**非实现者**执行的只读攻击，findings 逐条闭环——修掉、记进 `DEBT.md`、或驳回并写明理由。**ZCode 卡一律在 ZCode 里新派一张只读攻击卡**（新任务、独立会话，只读不改、不合并），不在实现卡里自审了事；**DSH 会话的改动由只读子智能体独立攻击**（同一模型、信息隔离），主控本人自审不算。自审与独立攻击不可互相替代。

## 并发与编排（硬规则）

1. 槽位：并发上限按执行器平台实测取值，记录在 `D:\lap-work\PROJECT-PROFILE.md`；profile 未记录时按实现卡 2 张、只读攻击卡 1 张执行。攻击卡不建 worktree、不占实现槽；不同平台的卡不共用同一上限。
2. 门禁与合并是机器独占资源：跑 `--full` 或合并期间不许派新实现卡，也不许另一个进程同时跑 pytest。
3. 排卡、按改动面互斥、退化与收尾按 `zcode-auto-workflow` 技能；硬约束是依赖未合并或改动面重叠的卡不并行。
4. Windows 进程红线：存活探测不用信号、强杀先隔离、信号只在主线程，细则见 `rules/windows-process.md`。

## 派卡与验收（硬规则）

派给外部执行器（ZCode、DevEco Code）与 DSH 子智能体的任务卡，卡面与回执按本节判。卡文、回执、卡面样例与核对工具在仓库外：`D:\lap-work\.zcode\inbox`、`outbox`、`templates`、`tools\check_card.py`。

1. **卡文头部三行**：卡文首行卡码之后、第一个 `## ` 之前，写三行 `目标：`、`验收：`、`可推翻：`。目标写用户可感知的一句话，不写实现步骤；验收写一条可执行命令或一个可观察现象，不写「测试通过」；可推翻写出现什么证据应当停手并写定夺项。`python D:\lap-work\.zcode\tools\check_card.py triad <卡文>` 退出码非 0 即打回。
2. **改动面可核对**：卡面「改动面」列出本次允许改的文件或目录；合并前 `python D:\lap-work\.zcode\tools\check_card.py scope <卡文> --repo <worktree>` 比对分支 diff 与声明，越界项逐条说明或退回。
3. **红绿双份**：新增或修改行为，回执必须含同一输入的修复前失败输出与修复后通过输出；`python D:\lap-work\.zcode\tools\check_card.py receipt <回执> --repo <worktree>` 核对两段齐备，缺一段按未验证退回。纯文档卡由工具读分支 diff 自动豁免，不设手动开关。这是完成判据第 6 条在派卡环节的机械核对。
4. **需求侧预审**：合并前由只读子智能体做一次信息隔离预审——只给需求编号原文、卡面目标与验收、分支 diff，不给实现者自述与回执；它逐条回答 diff 是否证明了「要达成的现状」。提示词在 `templates\prereview-prompt.md`。预审不替代完成判据第 8 条的非实现者只读攻击，两者都做。
5. **推演按需**：只在方案取舍、性能优化、改造范围、跨模块影响四类写一页决策记录（目标、事实、假设、可推翻条件、选型理由），随卡文或回执存放；其余卡只写头部三行，不写长篇推演。决策记录的结论长期有效时，收口进对应设计文档或 ADR。

## 账本（硬规则）

- 做完的事进提交说明与 [docs/14-工程-变更与许可](docs/14-工程-变更与许可.md)；没做的事与欠账进 [docs/状态-任务与技术债](docs/状态-任务与技术债.md)（编号、影响、归还期限），根 `TASKS.md`、`DEBT.md` 为兼容指针。
- 只有想法、没有方案与排期的方向进 [docs/15-方向候选](docs/15-方向候选.md)；排期后才进 `TASKS.md`。
- 跨会话交接写四段式账本：任务状态 / 目标 / 已试方案与失败原因 / 进度与下一步；每段 ≤5 行，下一步带路径或命令。细则见 GitHub `LapStdy/lap-skills-rules` 的 `rules/ledger.md`。

## 资产仓与技能

- 规范与技能的唯一源是 GitHub `LapStdy/lap-skills-rules`；本机技能装在 `~/.dsh/skills/`，从仓库安装，不手工改安装副本。
- 安装或挪动技能后核对 `~/.dsh/skills`（启用）与 `~/.dsh/skills-disabled`（停用）；会话技能目录里缺的技能，先查是不是被停用了，不假设它不存在。
- 写技能、安装技能或调整项目结构前，先读仓库 `rules/skills.md` 与 `rules/project-structure.md`。
- 装载与漂移自检：规范库的本地克隆在 `D:\lap-function-quality`；`python <库>/tools/bootstrap.py . --check` 核对六个检查器与 AGENTS.md 规矩段，`python <库>/tools/install_skills.py --check` 核对 core 技能。`scripts/gate.py` 与库骨架的漂移属预期：本仓门禁保留自动选轴与十一条轴，不用模板替换。

## 收尾自检（每次交付文件后、回复之前）

```bash
python scripts/gate.py
```

1. 退出码 0 且输出「门禁通过（N 条轴，模式 X）」才算过；失败按输出的改法处理，改不动当场问。
2. WARN（只有中/低风险）不阻断，但交付前同样清零。
3. 确属误报：该行加 `artifact-check: ignore`；只用于真误报，不要拿它绕规则。
4. 回复前自问三句：第一句是结论吗？落到「所以该干什么」了吗？铺垫超过三句了吗？

## 项目状态与阅读入口

- 项目定位与内核/插件契约见 README「项目定义」与 [docs/02-架构.md](docs/02-架构.md)；没做的事与技术债在 [docs/状态-任务与技术债](docs/状态-任务与技术债.md)。
- 代码在 `contracts/`、`storage/`、`core/`、`plugins/`；分层与目录变更读 [ADR 0001](docs/adr/0001-分层与目录结构.md)。
- 按问题读，不按顺序通读：改函数或分层的规矩读 [docs/12](docs/12-工程-宪法与规约.md)，加插件或改契约读 [docs/05](docs/05-插件与适配器.md)，动接口或表结构读 [docs/03](docs/03-数据模型与接口.md)，门禁细则读 [docs/13](docs/13-工程-门禁与交付.md)。
