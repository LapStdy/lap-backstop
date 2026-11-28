"""系统端点：health、status 快照、settings 读写与环境/插件只读（docs/_generated/endpoints.md）。"""

from __future__ import annotations

from typing import Any

from contracts import ContractError, ErrorCode
from core.api import registry_store, resource_store, run_store, store
from core.api.ctx import RequestCtx
from core.api.version import executable_version
from core.api.wire import ApiResponse
from core.listen_policy import settings_problem
from storage.db.transaction import transaction
from storage.repositories.credentials import is_credential_key


def health(ctx: RequestCtx) -> ApiResponse:
    """服务存活与自身信息；能力清单由路由表派生，端点与清单不会漂移。"""
    server_id = store.ensure_server_id(ctx.connection, at=ctx.clock.utc_now())
    return ApiResponse(
        status=200,
        payload={
            "status": "ok",
            "version": executable_version(),
            "server_id": server_id,
            "capabilities": list(ctx.capabilities),
        },
    )


def get_status(ctx: RequestCtx) -> ApiResponse:
    """当前运行、队列、环境状态与最近结论（docs/04-契约-接口.md GET /status）。"""
    connection = ctx.connection
    return ApiResponse(
        status=200,
        payload={
            "active_runs": run_store.active_run_rows(connection),
            "queue": run_store.queued_run_rows(connection),
            "environments": registry_store.environment_rows(connection),
            "recent_verdicts": run_store.recent_verdict_rows(connection),
        },
    )


def get_settings(ctx: RequestCtx) -> ApiResponse:
    """全部配置项；凭据键只回键名、值为 null（docs/04-契约-接口.md：token 不回显）。"""
    settings = _mask_secret_values(store.all_settings(ctx.connection))
    return ApiResponse(status=200, payload={"settings": settings})


def _mask_secret_values(settings: dict[str, Any]) -> dict[str, Any]:
    """GET/PUT /settings 的应答投影：凭据键的值置 null、键名保留。

    settings 的值是不透明 JSON 原文、PUT 逐键写入，投影按键整值置 null、
    不递归进值内部——递归会把嵌套值改坏，GET→PUT 往返即丢数据。判定与
    模板、插件配置、配置导出同源（storage.repositories.credentials），口径
    不漂移；投影只发生在端点应答这一层，鉴权、通知、deadman 等内部读取
    仍走 all_settings 拿原值。
    """
    return {key: None if is_credential_key(key) else value for key, value in settings.items()}


def put_settings(ctx: RequestCtx) -> ApiResponse:
    """整批写入配置项并按 GET 口径回读全量，写后即可见。

    凭据键的 null 是 GET 遮蔽应答的占位，不是新值：客户端把 GET 结果原样
    PUT 回来时跳过这些键，避免把 null 落库清空 token 致全部请求 401。
    监听三键取值越界整批拒绝，坏值不落库（docs/04-契约-接口.md 鉴权与网络）。
    """
    if not isinstance(ctx.body, dict):
        raise ContractError(ErrorCode.BAD_REQUEST, "settings 请求体必须是 JSON 对象")
    values = {
        key: value
        for key, value in ctx.body.items()
        if not (is_credential_key(key) and value is None)
    }
    problem = settings_problem(values)
    if problem is not None:
        raise ContractError(ErrorCode.BAD_REQUEST, problem)
    with transaction(ctx.connection):
        store.put_settings(ctx.connection, values, at=ctx.clock.utc_now())
    return get_settings(ctx)


def list_environments(ctx: RequestCtx) -> ApiResponse:
    """环境列表。"""
    rows = registry_store.environment_rows(ctx.connection)
    return ApiResponse(status=200, payload={"environments": rows})


def get_environment(ctx: RequestCtx) -> ApiResponse:
    """环境详情与状态。"""
    row = registry_store.environment_row(ctx.connection, ctx.params["id"])
    if row is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"环境不存在：{ctx.params['id']}")
    return ApiResponse(status=200, payload={"environment": row})


def list_plugins(ctx: RequestCtx) -> ApiResponse:
    """插件列表。"""
    return ApiResponse(status=200, payload={"plugins": registry_store.plugin_rows(ctx.connection)})


def get_plugin(ctx: RequestCtx) -> ApiResponse:
    """插件详情。"""
    row = registry_store.plugin_row(ctx.connection, ctx.params["id"])
    if row is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"插件不存在：{ctx.params['id']}")
    return ApiResponse(status=200, payload={"plugin": row})


def list_resources(ctx: RequestCtx) -> ApiResponse:
    """资源列表。"""
    return ApiResponse(
        status=200,
        payload={"resources": resource_store.resource_rows(ctx.connection)},
    )


def list_leases(ctx: RequestCtx) -> ApiResponse:
    """租约列表。"""
    return ApiResponse(
        status=200,
        payload={"leases": resource_store.lease_rows(ctx.connection)},
    )


__all__ = [
    "get_environment",
    "get_plugin",
    "get_settings",
    "get_status",
    "health",
    "list_environments",
    "list_leases",
    "list_plugins",
    "list_resources",
    "put_settings",
]
