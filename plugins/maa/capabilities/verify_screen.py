"""screen 档画面判定与 dual 档合成：截帧 → 主界面判定 → 结论与证据。

帧源注入供测试用；不注入时按本次运行的插件配置装配，与环境门控同一通道。
判定依赖缺失、模板缺失、截帧失败、分辨率不符都按 unknown 收口并留说明证据，
不降级为完成；dual 档失败优先口径不变，脚本完成时画面判成交接档（主界面）
才保持 completed。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from contracts import CheckResult, CheckStatus, RunContext, Verdict, VerdictStatus
from plugins.maa.capabilities.environment import build_frames

# 判定明细载荷与门控同源：证据消费方对两种来源读同一份字段。
from plugins.maa.capabilities.page_gate import _probe_payload
from plugins.maa.vision.frames import Frame, FrameSource
from plugins.maa.vision.judge import HomeJudge, VisionResult

SCREEN_MISSING_DETAIL = "画面证据未判成主界面，不判完成"
SCREEN_MISSING_SUFFIX = "；" + SCREEN_MISSING_DETAIL
SCREEN_NOTE_NAME = "maa-verify-screen-unknown.txt"
SCREEN_CHECK_NAME = "maa-screen"
_SCREEN_EVIDENCE_PREFIX = "maa-verify-screen"
# script 档与 screen 档判成结论共用的置信口径，改一处两档同变。
CONFIRMED_CONFIDENCE = 0.9


def frames_for(ctx: RunContext, injected: FrameSource | None) -> FrameSource:
    """帧源：注入件优先；生产按本次运行配置装配，与环境门控同一通道。"""
    if injected is not None:
        return injected
    return build_frames(ctx.config, ctx.emit)


def screen_verdict(ctx: RunContext, frames: FrameSource, policy_id: str) -> Verdict:
    """screen 档结论：画面判成交接档才 completed，其余随检查项记 unknown。"""
    check = _screen_check(ctx, frames)
    completed = check.status is CheckStatus.OK
    return Verdict(
        status=VerdictStatus.COMPLETED if completed else VerdictStatus.UNKNOWN,
        policy_id=policy_id,
        confidence=CONFIRMED_CONFIDENCE if completed else 0.0,
        reason=check.detail,
        checks=(check,),
        evidence_ids=check.evidence_ids,
        created_at=check.at,
    )


def merge_with_screen(ctx: RunContext, verdict: Verdict, frames: FrameSource) -> Verdict:
    """dual 档合成：画面判成交接档才保持完成，否则压 unknown 并补画面检查项。"""
    screen = _screen_check(ctx, frames)
    merged = replace(
        verdict,
        checks=(*verdict.checks, screen),
        evidence_ids=(*verdict.evidence_ids, *screen.evidence_ids),
    )
    if screen.status is CheckStatus.OK:
        return merged
    return replace(
        merged,
        status=VerdictStatus.UNKNOWN,
        confidence=0.0,
        reason=verdict.reason + SCREEN_MISSING_SUFFIX,
    )


def _screen_check(ctx: RunContext, frames: FrameSource) -> CheckResult:
    """画面检查项：截一帧判主界面；判不了或不是主界面都记 unknown 并留证据。"""
    try:
        judge = HomeJudge()
    except RuntimeError as error:
        return _note_check(ctx, f"判定器不可用：{error}")
    except (FileNotFoundError, ValueError) as error:
        return _note_check(ctx, f"判定模板不可用：{error}")
    try:
        frame = frames.capture()
    except Exception as error:  # 帧源实现（含超时事件写入口）的意外异常按截帧失败收口，不打断验证
        return _note_check(ctx, f"截帧异常：{error}")
    if frame is None:
        return _note_check(ctx, "截帧失败：帧源未返回帧")
    started = ctx.clock.monotonic()
    result = judge.judge(frame.image, frame.captured_at)
    judge_ms = (ctx.clock.monotonic() - started) * 1000.0
    return CheckResult(
        name=SCREEN_CHECK_NAME,
        status=_screen_status(result),
        detail=_screen_detail(frame, result),
        evidence_ids=_write_screen_evidence(ctx, frame, result, judge_ms),
        at=ctx.clock.utc_now(),
    )


def _screen_status(result: VisionResult) -> CheckStatus:
    """画面结论：判成交接档记 ok；非主界面与环境不符都记 unknown，不判失败。"""
    if result.error_code is None and result.handover_hit:
        return CheckStatus.OK
    return CheckStatus.UNKNOWN


def _screen_detail(frame: Frame, result: VisionResult) -> str:
    """给人看的画面说明：环境不符给原因，判得了给页面状态与得分。"""
    if result.error_code is not None:
        # 判定器当前唯一的环境错误是分辨率不符：报实测宽高，不缩放不猜。
        return f"分辨率不符：{frame.width}x{frame.height}，期望 1280x720，不缩放"
    state = "主界面" if result.handover_hit else "非主界面"
    return f"画面判定{state}：总分 {result.total_score}，外观命中 {result.appearance_hits}"


def _note_check(ctx: RunContext, reason: str) -> CheckResult:
    """画面口径不可判定的收口：写说明证据，检查项记 unknown。"""
    ctx.evidence_dir.mkdir(parents=True, exist_ok=True)
    (ctx.evidence_dir / SCREEN_NOTE_NAME).write_text(f"{reason}\n", encoding="utf-8")
    evidence_id = ctx.record_evidence("log", Path(SCREEN_NOTE_NAME), "画面口径不可判定的原因")
    return CheckResult(
        name=SCREEN_CHECK_NAME,
        status=CheckStatus.UNKNOWN,
        detail=reason,
        evidence_ids=(evidence_id,),
        at=ctx.clock.utc_now(),
    )


def _write_screen_evidence(
    ctx: RunContext, frame: Frame, result: VisionResult, judge_ms: float
) -> tuple[str, str]:
    """这一帧的两条证据：截图 PNG 用原始字节，判定明细沿用门控的载荷 schema。"""
    ctx.evidence_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{_SCREEN_EVIDENCE_PREFIX}-{frame.sha256[:12]}"
    (ctx.evidence_dir / f"{stem}.png").write_bytes(frame.png)
    payload = json.dumps(_probe_payload(frame, result, judge_ms), ensure_ascii=False, indent=2)
    (ctx.evidence_dir / f"{stem}.json").write_text(payload + "\n", encoding="utf-8")
    state, total, hits = result.page_state.value, result.total_score, result.appearance_hits
    png_id = ctx.record_evidence(
        "screenshot", Path(f"{stem}.png"), f"验证阶段截帧：{state} 总分 {total}"
    )
    probe_id = ctx.record_evidence(
        "probe",
        Path(f"{stem}.json"),
        f"验证画面判定：{state} 总分 {total}，外观命中 {hits}",
    )
    return png_id, probe_id
