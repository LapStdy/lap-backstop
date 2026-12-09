"""advisor 网关的 RunContext 注入：三条件齐备才注入，standalone 保持缺席。

装配不变量直接调两处 `_standalone_context` 钉界：这两个构造点不新增依赖，
advisor 恒为 None。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from contracts import (
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    EnvironmentState,
)
from core.advisor.gateway import AdvisorFactoryDeps, build_advisor_factory
from core.api.store import put_settings
from core.clock import VirtualClock
from core.events.evidence import EvidenceService
from core.jobs.run_service import JobRunService
from core.logging import NullLogger
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.worker.executor_scope import RunScopeFactory
from core.worker.run_scope import CancelFlag, RunScope
from storage import migrate, open_database
from storage.repositories.environments import EnvironmentRow
from storage.repositories.events import EventLog
from storage.repositories.job_runs import NewRun
from storage.repositories.job_templates import JobTemplateRepository, JobTemplateRow

NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
TEMPLATE_ID = "template-1"
ENABLED: dict[str, Any] = {
    "advisor.enabled": True,
    "advisor.base_url": "https://api.example.com",
    "advisor.api_key": "key-1",
    "advisor.model": "m-1",
}


class _RecordingLog:
    """记录结构化日志调用的桩。"""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def info(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def error(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))


class _StubAdvisor:
    """Advisor 插件能力替身；多个实例按 name 区分，供多插件 WARN 断言。"""

    def __init__(self, name: str = "probe-advisor") -> None:
        self.name = name

    def advise(self, ctx: object, request: AdvisorRequest) -> AdvisorResponse:
        return AdvisorResponse(status=AdvisorStatus.OK, confidence=0.9, result={})


class _StubService:
    """A3 服务替身：记录请求与调用参数，回固定应答。"""

    def __init__(self) -> None:
        self.calls: list[tuple[AdvisorRequest, str | None, str | None]] = []

    def advise(
        self,
        request: AdvisorRequest,
        *,
        run_id: str | None = None,
        cache_key: str | None = None,
    ) -> AdvisorResponse:
        self.calls.append((request, run_id, cache_key))
        return AdvisorResponse(status=AdvisorStatus.OK, confidence=0.9, result={})


class _StubProvider:
    """服务构造替身：记录收到的配置与守卫包装的插件。"""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []
        self.service: _StubService | None = None

    def __call__(
        self,
        connection: object,
        clock: object,
        config: Any,
        advisor: Any,
    ) -> _StubService:
        self.calls.append((config, advisor))
        self.service = _StubService()
        return self.service


class _Resources:
    def ensure(self, resource_id: str, spec: object) -> None:
        return None


class _Environments:
    def register(self, environment_id: str, *, provider_id: str, name: str) -> None:
        return None


def make_environment(tmp_path: Path, db_name: str = "scope.db") -> tuple[Any, Any, JobTemplateRow]:
    """建库、模板与运行；模板行的 plugin_id 即调用方插件 id。"""
    connection = open_database(tmp_path / db_name)
    migrate(connection)
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'probe', 'env-1', '{}', '1', "
        "'{}', '{}', 1, ?, ?)",
        (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
    )
    clock = VirtualClock(NOW)
    record, _ = JobRunService(connection, clock).create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=None,
            created_at=NOW,
            idempotency_key=db_name,
            priority=0,
            deadline_at=None,
        )
    )
    template = JobTemplateRow(
        id=TEMPLATE_ID,
        name="模板",
        plugin_id="probe",
        environment_id="env-1",
        config={"scenario": "instant"},
        config_schema_version="1",
        verification_policy={},
        recovery_policy={},
        enabled=True,
    )
    return connection, record, template


def make_services(tmp_path: Path, connection: Any) -> SimpleNamespace:
    """执行器服务的同构替身：证据与事件用真实服务跑在测试连接上。"""
    clock = VirtualClock(NOW)
    return SimpleNamespace(
        resources=_Resources(),
        environments=_Environments(),
        evidence=EvidenceService(connection, tmp_path / "evidence", clock),
        events=EventLog(connection),
        clock=clock,
        log=_RecordingLog(),
    )


def _plugin_registry(
    advisor: bool = True, plugin_ids: tuple[str, ...] = ("probe",)
) -> PluginRegistry:
    """begin() 还要求 environment/script/verifier 能力存在，这里都用空桩。"""
    registry = PluginRegistry()
    for plugin_id in plugin_ids:
        registry.register(
            PluginCapabilities(
                plugin_id=plugin_id,
                environment=cast("Any", SimpleNamespace()),
                script=cast("Any", SimpleNamespace()),
                verifier=cast("Any", SimpleNamespace()),
                advisor=_StubAdvisor(plugin_id) if advisor else None,
            )
        )
    return registry


def make_scope(tmp_path: Path, factory: Any, db_name: str = "scope.db") -> RunScope:
    connection, run, template = make_environment(tmp_path, db_name)
    services = make_services(tmp_path, connection)
    services.advisor_factory = factory
    scope_factory = RunScopeFactory(
        cast("Any", services), cast("Any", _plugin_registry()), tmp_path, CancelFlag()
    )
    return scope_factory.begin(run, template)


@dataclass(frozen=True, slots=True)
class _FactoryOptions:
    """make_factory 的可选项；缺省即注册表带 advisor、替身服务与日志。"""

    registry: PluginRegistry | None = None
    provider: _StubProvider | None = None
    log: _RecordingLog | None = None
    db_name: str = "factory.db"


_DEFAULT_OPTIONS = _FactoryOptions()


def make_factory(
    tmp_path: Path, settings: Mapping[str, Any], options: _FactoryOptions = _DEFAULT_OPTIONS
) -> Any:
    """按 settings 装配网关工厂；依赖与执行器装配同构，服务用替身。"""
    connection, _, _ = make_environment(tmp_path, options.db_name)
    if settings:
        put_settings(connection, dict(settings), at=NOW)
    deps = AdvisorFactoryDeps(
        connection=connection,
        clock=VirtualClock(NOW),
        registry=options.registry if options.registry is not None else _plugin_registry(),
        templates=JobTemplateRepository(connection),
        evidence=EvidenceService(connection, tmp_path / "evidence", VirtualClock(NOW)),
        events=EventLog(connection),
        data_root=tmp_path,
        log=options.log if options.log is not None else _RecordingLog(),
        service_provider=options.provider if options.provider is not None else _StubProvider(),
    )
    return build_advisor_factory(deps)


def test_enabled_run_context_gets_gateway(tmp_path: Path) -> None:
    provider = _StubProvider()
    factory = make_factory(tmp_path, ENABLED, _FactoryOptions(provider=provider))
    scope = make_scope(tmp_path, factory)
    assert scope.context.advisor is not None
    response = scope.context.advisor.advise(AdvisorRequest(kind="screen_triage"))
    assert response.status is AdvisorStatus.OK
    assert provider.service is not None
    ((request, run_id, cache_key),) = provider.service.calls
    assert request.plugin_id == "probe"
    assert request.schema_version == 1
    assert request.job_run_id == scope.run_id
    assert request.deadline_ms > 0
    assert run_id == scope.run_id
    assert cache_key == ""


def test_disabled_unconfigured_and_no_plugin_inject_none(tmp_path: Path) -> None:
    disabled = {key: value for key, value in ENABLED.items() if key != "advisor.enabled"}
    disabled["advisor.enabled"] = False
    factories = {
        "disabled": make_factory(tmp_path, disabled, _FactoryOptions(db_name="disabled.db")),
        "unconfigured": make_factory(
            tmp_path, {"advisor.enabled": True}, _FactoryOptions(db_name="unconfigured.db")
        ),
        "no_plugin": make_factory(
            tmp_path,
            ENABLED,
            _FactoryOptions(registry=_plugin_registry(advisor=False), db_name="no-plugin.db"),
        ),
    }
    for index, (name, factory) in enumerate(factories.items()):
        scope = make_scope(tmp_path, factory, db_name=f"case-{index}.db")
        assert scope.context.advisor is None, name
    assert _default_scope(tmp_path).context.advisor is None


def _default_scope(tmp_path: Path) -> RunScope:
    """缺省装配（services 无 advisor 工厂）的上下文：advisor 保持 None。"""
    connection, run, template = make_environment(tmp_path, "default.db")
    scope_factory = RunScopeFactory(
        cast("Any", make_services(tmp_path, connection)),
        cast("Any", _plugin_registry()),
        tmp_path,
        CancelFlag(),
    )
    return scope_factory.begin(run, template)


def test_invalid_config_does_not_inject(tmp_path: Path) -> None:
    factory = make_factory(tmp_path, {**ENABLED, "advisor.timeout_ms": 0})
    scope = make_scope(tmp_path, factory, db_name="invalid.db")
    assert scope.context.advisor is None


def test_multiple_advisor_plugins_take_lexicographic_first_with_warn(tmp_path: Path) -> None:
    log = _RecordingLog()
    factory = make_factory(
        tmp_path,
        ENABLED,
        _FactoryOptions(
            registry=_plugin_registry(plugin_ids=("b-probe", "a-probe")),
            log=log,
            db_name="multi-factory.db",
        ),
    )
    scope = make_scope(tmp_path, factory, db_name="multi.db")
    assert scope.context.advisor is not None
    warns = [entry for entry in log.entries if entry.get("event") == "advisor.plugin_ambiguous"]
    assert len(warns) == 1
    assert warns[0]["chosen"] == "a-probe"
    assert warns[0]["candidates"] == ["a-probe", "b-probe"]


def test_standalone_contexts_keep_advisor_none(tmp_path: Path) -> None:
    from core.supervisor_environments import EnvironmentSupervision, SupervisionIo
    from core.supervisor_executor_settlement import (
        ExecutorFailureSettlement,
        ExecutorSettlementDeps,
    )

    row = EnvironmentRow(
        id="env-1",
        provider_id="probe",
        name="env-1",
        state=EnvironmentState.READY,
        last_probe_at=None,
        warm_until=None,
        detail={},
    )
    supervision = EnvironmentSupervision(
        cast("Any", SimpleNamespace()),
        _plugin_registry(),
        VirtualClock(NOW),
        io=SupervisionIo(
            data_root=tmp_path,
            log=NullLogger(),
            emit_global=lambda event, payload: None,
        ),
    )
    assert supervision._standalone_context(row, NOW, "probe").advisor is None
    settlement = ExecutorFailureSettlement(
        ExecutorSettlementDeps(
            clock=VirtualClock(NOW),
            registry=_plugin_registry(),
            data_root=tmp_path,
            log=NullLogger(),
        )
    )
    connection, _, _ = make_environment(tmp_path, "standalone.db")
    assert settlement._standalone_context(connection, row).advisor is None
