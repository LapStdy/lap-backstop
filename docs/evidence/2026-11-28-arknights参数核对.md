<!-- nature: evidence -->
# 2026-11-28 · arknights 参数核对

## 核对条件

- 核对时间：2026-11-28；机器：本机宿主（Windows 交互式桌面会话）。
- 方法：标注实现位置的条目为 2026-11-28 读源码核对；未标注实现位置的条目来自正文规则登记，实现位置未核对。
- MAA 对照值来自安装副本 `D:\MAA-Test\resource\tasks\tasks.json`（只读对照）。

## 就绪判据与准备流程超时（正文登记，实现位置未核对）

| 参数 | 值 |
|---|---|
| 就绪判据：实例进程 / Android | 各 180 秒 |
| 就绪判据：窗口 / adb | 各 30 秒 |
| 就绪判据：游戏进程 | 60 秒 |
| 就绪判据：主界面门控 | 2 秒 |
| 就绪判据：稳定帧 | 3 秒 |
| 准备：启动 MuMu | 180 秒 |
| 准备：分辨率校验 | 10 秒 |
| 准备：拉起游戏 | 60 秒 |
| 准备：等登录界面 / 等主界面 | 各 300 秒 |
| 准备：点登录按钮 | 30 秒 |

## 稳定帧与动作参数（正文登记，实现位置未核对）

| 参数 | 值 |
|---|---|
| 变化像素占比阈值 | 1% |
| 动作生效窗口 | 3 秒 |
| 无稳定帧等待上限 | 3 秒 |
| 输入事件最小间隔 | 1 秒 |
| 同坐标两次点击最小间隔 | 2 秒 |
| 干跑连续失败上限 | 2 次 |
| 截图连续失败切通道阈值 | 3 次 |
| 模板低分连续记 unknown 阈值 | 3 次 |
| 单帧模板数上限 | 5 个 |
| 登录 ROI 外扩倍数 | 1.5 倍 |
| 弹窗区范围 | 屏幕中心 60% 区域 |
| 显示缩放校验要求 | 100% |

## 主界面判定与登录状态机参数（2026-11-28 读源码核对）

| 参数 | 值 | 实现位置 |
|---|---|---|
| 外观匹配阈值 | 0.85 | `plugins/maa/vision/anchors.py` 的 `APPEARANCE_THRESHOLD` |
| 位置通道阈值：齿轮 / 公告 / 日历 | 0.26 / 0.33 / 0.31 | `plugins/maa/vision/anchors.py` 的 `position_threshold` |
| 导航等待区间 | 0.4–0.8 秒 | `plugins/maa/vision/navigation.py` 的 `WAIT_RANGE_SECONDS` |
| adb 截帧单次超时 | 30 秒 | `plugins/maa/vision/frames.py` 的 `_ADB_TIMEOUT_SECONDS` |
| 原生取帧超时上限 | 5000 毫秒 | `plugins/maa/vision/mumu_frames.py` 的 `DEFAULT_CAPTURE_TIMEOUT_MS` |
| `LAUNCH` 超时 | 180 秒 | `plugins/maa/vision/readiness.py` 的 `LAUNCH_TIMEOUT` |
| `READY_SCREEN` 超时 | 60 秒 | `plugins/maa/vision/readiness.py` 的 `READY_TIMEOUT` |
| `LOGIN_SCREEN` 超时 | 60 秒 | `plugins/maa/vision/readiness.py` 的 `LOGIN_TIMEOUT` |
| `CONNECTING` 超时 | 30 秒 | `plugins/maa/vision/readiness.py` 的 `CONNECT_TIMEOUT` |
| `LOADING` 超时 | 120 秒 | `plugins/maa/vision/readiness.py` 的 `LOADING_TIMEOUT` |
| `OVERLAY` 每类超时 | 60 秒 | `plugins/maa/vision/readiness.py` 的 `OVERLAY_TIMEOUT` |
| 冻结回归总时长预算 | < 5 秒 | 正文测试口径登记 |

## MAA 配置与对照参数

| 参数 | 值 | 条件 |
|---|---|---|
| MAA 启动等待上限 | 180 秒 | 正文登记（超时记 `E_SCRIPT_RESOURCE_TIMEOUT`） |
| MAA 运行检测等待 | 30 秒 | 正文登记（写入前检测 `MAA.exe`） |
| 配置备份保留 | 20 份 | 正文登记，实现位置未核对 |
| MAA 定时槽 | 8 个（`List[0..7]`） | MAA `gui.new.json` 结构登记 |
| GameStart 模板阈值 | 0.7 | MAA 安装副本 `tasks.json` 对照 |
| LoadingText 命中后等待 | 2 秒 | MAA 安装副本 `tasks.json` 对照 |

## 抓取与调度参数（正文登记，实现位置未核对）

| 参数 | 值 |
|---|---|
| 公告列表抓取周期 | 白天每 6 小时（默认 06:00 到 22:00） |
| 公告抓取单次超时 | 10 秒 |
| 公告抓取失败重试 | 2 次 |
| 维护结束缓冲 | 5 分钟 |
| 版本变化建作业延迟 | 1 分钟 |
| 维护期 probe 间隔 | 60 秒 |
| 运行期抽帧间隔 | 30 秒 |
| 更新作业截止 | 维护结束加 45 分钟 |
| 更新停滞判定 | 连续 10 分钟无进度变化 |
| 更新停滞窗口内重试 | 1 次 |
| 更新后异常重启游戏 | 1 次 |
| 恢复上限：adb 失联 / 模拟器起不来 / 游戏起不来 / 等不到登录 / 掉线 / 任务出错 | 各 1 次/attempt |
| 恢复上限：等不到主界面 / 开始唤醒超时 | 各 2 次/attempt |
