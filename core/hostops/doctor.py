"""doctor 自检：15 项宿主环境检查，只报告不修复（docs/07-行为-宿主与运维.md 排障顺序）。

外部依赖全注入，单元测试不碰真实注册表与 schtasks；退出码 0 全过、1 有 FAIL、2 仅 WARN。
"""

from __future__ import annotations

import errno
import ipaddress
import re
import select
import socket
import sqlite3
import subprocess
import sys
import winreg
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from core.hostops import instance, tailscale, tasks
from core.hostops.heartbeat import HEARTBEAT_FILENAME, heartbeat_age_seconds, read_heartbeat
from core.jobs.run_service import DISK_GUARD_BYTES, DISK_WARN_BYTES, disk_free_bytes
from storage.db.migrations import MIGRATIONS
from storage.defaults import DEFAULTS, load_defaults

DATABASE_FILENAME = "backstop.sqlite"
DEFAULT_API_ADDRESS = ("127.0.0.1", 8787)
WINLOGON_KEY = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon"
# 入站放行规则名，与 docs/07-行为-宿主与运维.md Tailscale 一节的手工 netsh 步骤对应。
FIREWALL_RULE_NAME = "lap-backstop-api"
# 入站规则的远端白名单：回环与 tailnet 网段，超出即判 WARN
# （docs/07-行为-宿主与运维.md Tailscale 一节）。
_ALLOWED_REMOTE_V4 = (
    ipaddress.IPv4Network("127.0.0.0/8"),
    tailscale.TAILNET_IPV4_NETWORK,
)
_ALLOWED_REMOTE_V6 = (ipaddress.IPv6Network("::1/128"),)
# 端口探测的等待预算：本机对被拒连接要等 2 秒才返回（回程 RST 被过滤层丢弃，DEBT.md D-030），
# 自检每秒都付这笔账没有意义——非阻塞探测只回答「有没有人在听」。
PORT_PROBE_SECONDS = 0.2

Runner = Callable[[list[str]], subprocess.CompletedProcess[bytes]]
RegistryGet = Callable[[str, str], str | None]


def registry_get(key_path: str, value_name: str) -> str | None:
    """读 HKLM 字符串值；键不存在或类型不符返回 None。"""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            value, _kind = winreg.QueryValueEx(key, value_name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


class Level(StrEnum):
    """检查结果级别：PASS 通过、WARN 提醒、FAIL 恢复链路已断。"""

    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """一项检查的结论；编号与检查项对应 doctor 设计清单。"""

    number: int
    name: str
    level: Level
    detail: str


@dataclass(frozen=True, slots=True)
class DoctorDeps:
    """检查的注入项；生产用默认实现，测试给假件。"""

    data_root: Path
    app_root: Path
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    registry_get: RegistryGet = field(default_factory=lambda: registry_get)
    runner: Runner = field(default_factory=lambda: tailscale.default_runner)
    disk_free: Callable[[Path], int | None] = disk_free_bytes
    api_address: tuple[str, int] = DEFAULT_API_ADDRESS


def run_doctor(
    data_root: Path, *, app_root: Path | None = None, stream: TextIO = sys.stdout
) -> int:
    """跑全部检查、打印逐项与汇总，返回退出码。"""
    root = app_root if app_root is not None else data_root.parent / "app"
    results = collect(DoctorDeps(data_root=data_root, app_root=root))
    for result in results:
        print(f"{result.level} {result.number} {result.name} {result.detail}", file=stream)
    passed = sum(1 for result in results if result.level is Level.PASS)
    warned = sum(1 for result in results if result.level is Level.WARN)
    failed = sum(1 for result in results if result.level is Level.FAIL)
    print(f"汇总：PASS {passed}，WARN {warned}，FAIL {failed}", file=stream)
    return exit_code(results)


def exit_code(results: list[CheckResult]) -> int:
    """聚合退出码：0 全过、1 有 FAIL、2 仅 WARN。"""
    if any(result.level is Level.FAIL for result in results):
        return 1
    if any(result.level is Level.WARN for result in results):
        return 2
    return 0


def collect(deps: DoctorDeps) -> list[CheckResult]:
    """按编号顺序跑 15 项检查。"""
    # doctor_listen 依赖本模块的结论类型，模块级互导会成环；收集清单时再取。
    from core.hostops.doctor_listen import check_api_listen_config

    checks = [
        _check_data_writable,
        _check_database_integrity,
        _check_migration_version,
        _check_defaults,
        _check_app_current,
        _check_port_free,
        _check_disk_watermark,
        _check_heartbeat_fresh,
        _check_lock_and_mutex,
        _check_autologon,
        _check_scheduled_tasks,
        _check_time_service,
        _check_tailscale_and_power,
        _check_inbound_firewall,
        check_api_listen_config,
    ]
    return [check(deps) for check in checks]


def _check_data_writable(deps: DoctorDeps) -> CheckResult:
    """第 1 项：data 目录可写；恢复链路的第一步。"""
    probe = deps.data_root / ".doctor-probe"
    try:
        deps.data_root.mkdir(parents=True, exist_ok=True)
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        return _result(1, "数据目录可写", Level.FAIL, f"不可写：{error}")
    return _result(1, "数据目录可写", Level.PASS, str(deps.data_root))


def _readonly_query(database: Path, sql: str) -> str:
    """只读查询单值；打不开或查询失败抛 sqlite3.Error，由调用方分级。"""
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        row = connection.execute(sql).fetchone()
    finally:
        connection.close()
    return str(row[0]) if row is not None else ""


def _check_database_integrity(deps: DoctorDeps) -> CheckResult:
    """第 2 项：库可打开且 integrity_check 为 ok
    （docs/07-行为-宿主与运维.md 恢复顺序的 db check）。"""
    database = deps.data_root / DATABASE_FILENAME
    try:
        verdict = _readonly_query(database, "PRAGMA integrity_check")
    except sqlite3.Error as error:
        return _result(2, "数据库完整性", Level.FAIL, f"打不开或检查失败：{error}")
    if verdict != "ok":
        return _result(2, "数据库完整性", Level.FAIL, f"integrity_check={verdict}")
    return _result(2, "数据库完整性", Level.PASS, str(database))


def _check_migration_version(deps: DoctorDeps) -> CheckResult:
    """第 3 项：库迁移版本与代码一致。"""
    database = deps.data_root / DATABASE_FILENAME
    expected = MIGRATIONS[-1].version
    try:
        version = int(_readonly_query(database, "PRAGMA user_version") or "0")
    except sqlite3.Error as error:
        return _result(3, "迁移版本", Level.FAIL, f"打不开库或读版本失败：{error}")
    if version != expected:
        return _result(3, "迁移版本", Level.FAIL, f"库为 {version}，代码为 {expected}")
    return _result(3, "迁移版本", Level.PASS, f"user_version={version}")


def _check_defaults(deps: DoctorDeps) -> CheckResult:
    """第 4 项：默认值文件可加载、结构合法且 [host] 段齐全。"""
    try:
        data = load_defaults()
    except (OSError, ValueError) as error:
        return _result(4, "默认值基线", Level.FAIL, f"加载失败：{error}")
    host = data.get("host")
    required = (
        "heartbeat_interval_seconds",
        "stale_seconds",
        "acceptance_seconds",
        "give_up_window_minutes",
        "give_up_max_failures",
    )
    if not isinstance(host, dict) or any(key not in host for key in required):
        return _result(4, "默认值基线", Level.FAIL, "config/defaults.toml 缺 [host] 段或键不全")
    return _result(4, "默认值基线", Level.PASS, f"{len(DEFAULTS)} 个配置段")


def _check_app_current(deps: DoctorDeps) -> CheckResult:
    r"""第 5 项：app\current 存在且指向有效版本目录。"""
    current = deps.app_root / "current"
    if not current.is_dir():
        detail = f"{current} 不存在，计划任务与看门狗拉起都指向它"
        return _result(5, "当前版本目录", Level.FAIL, detail)
    return _result(5, "当前版本目录", Level.PASS, str(current.resolve()))


def _port_listening(host: str, port: int) -> bool:
    """非阻塞判端口是否有人在听：写就绪且 SO_ERROR 为 0 才算占用。

    阻塞 ``connect_ex`` 在端口无人监听时要等内核放弃重传（本机 2 秒），自检每次
    都付这笔时间；非阻塞探测只需确认「连接没被立即拒绝」，判据与阻塞版一致。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setblocking(False)
        code = probe.connect_ex((host, port))
        if code == 0:
            return True
        if code not in {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY}:
            return False
        _, writable, _ = select.select([], [probe], [], PORT_PROBE_SECONDS)
        if not writable:
            return False
        return probe.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0


def _check_port_free(deps: DoctorDeps) -> CheckResult:
    """第 6 项：API 端口未被任何进程监听（P0 只查不绑）。"""
    host, port = deps.api_address
    if _port_listening(host, port):
        return _result(6, "API 端口", Level.FAIL, f"{host}:{port} 已被占用")
    return _result(6, "API 端口", Level.PASS, f"{host}:{port} 空闲")


def _check_disk_watermark(deps: DoctorDeps) -> CheckResult:
    """第 7 项：data 所在卷可用空间水位（docs/07-行为-宿主与运维.md 磁盘与日志一节）。"""
    free = deps.disk_free(deps.data_root)
    if free is None:
        return _result(7, "磁盘水位", Level.FAIL, "查不到可用空间")
    gib = free / 1024**3
    if free < DISK_GUARD_BYTES:
        return _result(7, "磁盘水位", Level.FAIL, f"可用 {gib:.1f} GiB，低于 2 GiB")
    if free < DISK_WARN_BYTES:
        return _result(7, "磁盘水位", Level.WARN, f"可用 {gib:.1f} GiB，低于 5 GiB")
    return _result(7, "磁盘水位", Level.PASS, f"可用 {gib:.1f} GiB")


def _check_heartbeat_fresh(deps: DoctorDeps) -> CheckResult:
    """第 8 项：心跳文件新鲜；核心在跑时才应 PASS。"""
    path = deps.data_root / "run" / HEARTBEAT_FILENAME
    content = read_heartbeat(path)
    age = heartbeat_age_seconds(path, now=deps.now.timestamp())
    stale = float(DEFAULTS["host"]["stale_seconds"])
    if content is not None and age is not None and age < stale:
        return _result(8, "核心心跳", Level.PASS, f"age={age:.0f}s，pid={content['pid']}")
    return _result(8, "核心心跳", Level.WARN, "核心未运行或心跳已停")


def _check_lock_and_mutex(deps: DoctorDeps) -> CheckResult:
    """第 9 项：锁文件与互斥量状态对得上。"""
    lock_path = deps.data_root / "run" / instance.LOCK_FILENAME
    lock = instance.read_lock_file(lock_path)
    if lock is None:
        return _result(9, "单实例残留", Level.PASS, "无锁文件")
    if instance.is_pid_alive(lock["pid"]):
        handle = instance.acquire_named_mutex(instance.MUTEX_NAME)
        if handle is None:
            return _result(9, "单实例残留", Level.PASS, f"核心在跑（pid={lock['pid']}）")
        instance.release_named_mutex(handle)
        return _result(
            9,
            "单实例残留",
            Level.WARN,
            f"锁内 pid 活着但互斥量空闲（pid={lock['pid']}）",
        )
    return _result(9, "单实例残留", Level.WARN, f"锁文件残留，pid={lock['pid']} 已退出，可删除")


def _check_autologon(deps: DoctorDeps) -> CheckResult:
    """第 10 项：自动登录注册表配好（重启后无人按键的起点）。"""
    logon = deps.registry_get(WINLOGON_KEY, "AutoAdminLogon")
    user = deps.registry_get(WINLOGON_KEY, "DefaultUserName")
    if logon == "1" and user == "backstop":
        return _result(10, "自动登录", Level.PASS, "AutoAdminLogon=1，用户 backstop")
    detail = f"AutoAdminLogon={logon}，DefaultUserName={user}；重启后会停在登录界面"
    return _result(10, "自动登录", Level.WARN, detail)


def _check_scheduled_tasks(deps: DoctorDeps) -> CheckResult:
    """第 11 项：注册清单里的计划任务已注册且定义文件在位。

    schtasks 实际注册与登录触发按 docs/13-工程-门禁与交付.md 手工核对；这里查注册存在性，
    已注册任务的动作与本地 XML 的动作字段一致。
    """
    tasks_dir = deps.data_root / tasks.TASKS_DIRNAME
    fixable: list[str] = []
    drifted: list[str] = []
    # 检查范围就是注册清单：清单里的任务全部注册，没有「随后续里程碑启用」
    # 的观察项，缺失一律按可修复项报出。
    for name in tasks.REGISTERED_TASKS:
        completed = deps.runner(["schtasks", "/query", "/tn", name])
        local = tasks_dir / f"{name}.xml"
        if completed.returncode != 0 or not local.is_file():
            label = name if completed.returncode != 0 else f"{name}（无定义文件）"
            fixable.append(label)
        elif not _registered_action_matches(completed, local):
            drifted.append(name)
    problems = fixable + [f"{name} 动作漂移" for name in drifted]
    if not problems:
        return _result(11, "计划任务", Level.PASS, f"{len(tasks.REGISTERED_TASKS)} 个任务在位")
    detail = "、".join(problems) + "；跑 lap-backstop tasks register 修复"
    return _result(11, "计划任务", Level.WARN, detail)


def _check_time_service(deps: DoctorDeps) -> CheckResult:
    """第 12 项：Windows Time 在运行且 w32tm 状态可查。"""
    service = deps.runner(["sc", "query", "w32time"])
    if service.returncode != 0 or b"RUNNING" not in service.stdout:
        return _result(12, "时间服务", Level.WARN, "w32time 未运行，时钟漂移会干扰判死")
    status = deps.runner(["w32tm", "/query", "/status"])
    if status.returncode != 0:
        return _result(12, "时间服务", Level.WARN, "w32tm /query /status 失败，未与时间源同步")
    return _result(12, "时间服务", Level.PASS, "w32time 运行中")


def _check_tailscale_and_power(deps: DoctorDeps) -> CheckResult:
    """第 13 项：Tailscale 在 Running、交流供电下睡眠与休眠超时为 0。"""
    status = tailscale.probe(deps.runner)
    problems: list[str] = []
    if not status.is_running:
        problems.append(f"Tailscale BackendState={status.down_detail}")
    standby = _ac_timeout(deps, "STANDBYIDLE")
    hibernate = _ac_timeout(deps, "HIBERNATEIDLE")
    if standby is None or standby != 0:
        problems.append(f"交流睡眠超时={standby if standby is not None else '不可查'}")
    if hibernate is None or hibernate != 0:
        problems.append(f"交流休眠超时={hibernate if hibernate is not None else '不可查'}")
    if problems:
        return _result(13, "远程访问与电源", Level.WARN, "；".join(problems))
    return _result(13, "远程访问与电源", Level.PASS, "Tailscale Running，交流下不睡眠不休眠")


def _check_inbound_firewall(deps: DoctorDeps) -> CheckResult:
    """第 14 项：入站放行规则存在且只放行回环与 tailnet
    （docs/07-行为-宿主与运维.md Tailscale 一节）。

    只查不改：改防火墙是管理员手工步骤，规则缺失或范围越界都只给 WARN。
    """
    query = [
        "netsh",
        "advfirewall",
        "firewall",
        "show",
        "rule",
        f"name={FIREWALL_RULE_NAME}",
    ]
    completed = deps.runner(query)
    if completed.returncode != 0:
        detail = f"未找到规则 {FIREWALL_RULE_NAME}；需要时按 docs/07-行为-宿主与运维.md 手工配置"
        return _result(14, "入站防火墙", Level.WARN, detail)
    blocks = _rule_blocks(_decode_console(completed.stdout))
    if not blocks:
        detail = f"{FIREWALL_RULE_NAME} 的规则输出不可解析，人工核对 netsh advfirewall"
        return _result(14, "入站防火墙", Level.WARN, detail)
    problems = _rule_problems(blocks, port=deps.api_address[1])
    if problems:
        detail = f"{FIREWALL_RULE_NAME}：" + "；".join(problems)
        return _result(14, "入站防火墙", Level.WARN, detail)
    detail = f"{FIREWALL_RULE_NAME} 只放行回环与 tailnet，端口 {deps.api_address[1]}"
    return _result(14, "入站防火墙", Level.PASS, detail)


def _decode_console(raw: bytes) -> str:
    """netsh 输出解码：先 UTF-8，失败退 GBK（中文宿主的控制台代码页）。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def _rule_blocks(text: str) -> list[str]:
    """netsh show rule 输出按分隔线切块，返回含远端地址字段的规则块。"""
    blocks = re.split(r"-{8,}", text)
    return [block for block in blocks if _rule_field(block, "RemoteIP", "远程IP")]


def _rule_problems(blocks: list[str], *, port: int) -> list[str]:
    """逐块核对启用、方向、动作、端口与远端网段；只收集问题不修规则。"""
    problems: list[str] = []
    for block in blocks:
        enabled = _rule_field(block, "Enabled", "已启用")
        direction = _rule_field(block, "Direction", "方向")
        action = _rule_field(block, "Action", "操作")
        local = _rule_field(block, "LocalPort", "本地端口")
        if enabled and enabled not in ("Yes", "是"):
            problems.append("规则未启用")
        if direction and direction not in ("In", "入"):
            problems.append("方向不是入站")
        if action and action not in ("Allow", "允许"):
            problems.append("动作不是允许")
        if local and local not in ("Any", "*"):
            ports = _port_values(local)
            if ports and port not in ports:
                problems.append(f"本地端口不含 {port}")
        problems.extend(_remote_scope_problems(_rule_field(block, "RemoteIP", "远程IP")))
    return list(dict.fromkeys(problems))


def _rule_field(block: str, english: str, chinese: str) -> str:
    """取规则块里某字段的值；英中字段名都认，找不到返回空串。"""
    found = re.search(rf"^(?:{english}|{chinese})\s*[:：]\s*(.*)$", block, re.MULTILINE)
    return found.group(1).strip() if found else ""


def _port_values(field_value: str) -> set[int]:
    """本地端口字段解析成集合；解析不了的条目丢弃（端口核对是辅助项）。"""
    return {int(part) for part in field_value.split(",") if part.strip().isdigit()}


def _remote_scope_problems(field_value: str) -> list[str]:
    """远端地址核对：白名单外的条目都算越界，解析不了报不可核。"""
    if not field_value:
        return ["远程IP 不可解析"]
    if field_value in ("Any", "*"):
        return ["远程IP 为 Any，放行范围超出回环与 tailnet"]
    outside = [entry for entry in field_value.split(",") if not _is_allowed_remote(entry.strip())]
    if outside:
        return ["远程IP 越界：" + "、".join(outside)]
    return []


def _is_allowed_remote(entry: str) -> bool:
    """白名单比对：回环与 tailnet 网段；无掩码地址按所在网段判断。"""
    try:
        network = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    if isinstance(network, ipaddress.IPv4Network):
        return any(network.subnet_of(allowed) for allowed in _ALLOWED_REMOTE_V4)
    if isinstance(network, ipaddress.IPv6Network):
        return any(network.subnet_of(allowed) for allowed in _ALLOWED_REMOTE_V6)
    return False


def _registered_action_matches(completed: subprocess.CompletedProcess[bytes], local: Path) -> bool:
    """已注册任务的输出与本地定义的动作字段是否一致（注册输出编码容错）。"""
    try:
        registered = completed.stdout.decode("utf-16")
    except UnicodeDecodeError:
        registered = completed.stdout.decode("utf-8", errors="replace")
    return _action_text(registered) == _action_text(local.read_text(encoding="utf-16"))


def _action_text(task_xml: str) -> str:
    """抽取任务的命令与参数字段，作为一致性比对的最小口径。"""
    command = re.search(r"<Command>(.*?)</Command>", task_xml, re.DOTALL)
    arguments = re.search(r"<Arguments>(.*?)</Arguments>", task_xml, re.DOTALL)
    return f"{command.group(1) if command else ''}|{arguments.group(1) if arguments else ''}"


def _ac_timeout(deps: DoctorDeps, setting: str) -> int | None:
    """交流电源下某睡眠类超时的分钟值；powercfg 输出本地化，解析失败返回 None。"""
    completed = deps.runner(["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", setting])
    if completed.returncode != 0:
        return None
    text = completed.stdout.decode("utf-8", errors="replace")
    patterns = (
        r"交流电源设置索引.*?0x([0-9a-fA-F]+)",
        r"AC Power Setting Index.*?0x([0-9a-fA-F]+)",
    )
    for pattern in patterns:
        found = re.search(pattern, text, re.DOTALL)
        if found is not None:
            return int(found.group(1), 16)
    return None


def _result(number: int, name: str, level: Level, detail: str) -> CheckResult:
    return CheckResult(number=number, name=name, level=level, detail=detail)


__all__ = [
    "FIREWALL_RULE_NAME",
    "WINLOGON_KEY",
    "CheckResult",
    "DoctorDeps",
    "Level",
    "collect",
    "exit_code",
    "registry_get",
    "run_doctor",
]
