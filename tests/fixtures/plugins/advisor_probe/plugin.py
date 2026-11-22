"""测试插件：仅声明 advisor 能力；按配置决定是否经回调转发内核网关。"""

from __future__ import annotations

from contracts import AdvisorRequest, AdvisorResponse, AdvisorStatus


class Advisor:
    def advise(self, ctx, request):
        if bool(ctx.config.get("advise_via_callback")):
            if ctx.advisor is None:
                raise RuntimeError("worker 上下文没有 advisor 网关")
            reply = ctx.advisor.advise(
                AdvisorRequest(kind="probe", call_id="cb-1", context={})
            )
            return AdvisorResponse(
                status=reply.status,
                confidence=reply.confidence,
                result=dict(reply.result),
                call_id=request.call_id,
            )
        return AdvisorResponse(
            status=AdvisorStatus.OK,
            confidence=0.9,
            result={"echo": request.kind},
            call_id=request.call_id,
            model="probe",
            prompt_version="advisor/1",
        )


class Plugin:
    advisor = Advisor()


PLUGIN = Plugin()
