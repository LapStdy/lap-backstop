"""调度发生点、补跑策略与幂等键。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from core.scheduler import occurrences
from core.scheduler.cron import CronSpec
from core.scheduler.occurrences import (
    CatchUp,
    Occurrence,
    ScheduleError,
    ScheduleKind,
    ScheduleSpec,
    manual_idempotency_key,
    next_occurrence,
    occurrences_between,
    plan_missed,
    scheduled_idempotency_key,
)


def make_cron(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {
        "id": "arknights_daily",
        "kind": ScheduleKind.CRON,
        "timezone": "Asia/Shanghai",
        "expr": "0 3,15 * * *",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(overrides)
    return ScheduleSpec(**values)  # type: ignore[arg-type]


def make_interval(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {
        "id": "every_hour",
        "kind": ScheduleKind.INTERVAL,
        "timezone": "UTC",
        "every_minutes": 60,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(overrides)
    return ScheduleSpec(**values)  # type: ignore[arg-type]


def test_cron_occurrences_follow_local_wall_clock() -> None:
    spec = make_cron()
    found = occurrences_between(
        spec,
        datetime(2026, 10, 22, 12, 0, tzinfo=UTC),
        datetime(2026, 10, 23, 12, 0, tzinfo=UTC),
    )
    assert found == (
        datetime(2026, 10, 22, 19, 0, tzinfo=UTC),  # 10-23 03:00 +08
        datetime(2026, 10, 23, 7, 0, tzinfo=UTC),  # 10-23 15:00 +08
    )


def test_cron_skips_nonexistent_local_time_on_spring_forward() -> None:
    spec = make_cron(timezone="America/New_York", expr="30 2 * * *")
    found = occurrences_between(
        spec,
        datetime(2026, 3, 8, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 8, 12, 0, tzinfo=UTC),
    )
    assert found == ()


def test_cron_runs_once_for_repeated_local_time_on_fall_back() -> None:
    spec = make_cron(timezone="America/New_York", expr="30 1 * * *")
    found = occurrences_between(
        spec,
        datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 1, 23, 59, tzinfo=UTC),
    )
    assert found == (datetime(2026, 11, 1, 5, 30, tzinfo=UTC),)


def test_interval_occurrences_align_to_created_at() -> None:
    spec = make_interval()
    found = occurrences_between(
        spec,
        datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
        datetime(2026, 1, 1, 2, 30, tzinfo=UTC),
    )
    assert found == (
        datetime(2026, 1, 1, 1, 0, tzinfo=UTC),
        datetime(2026, 1, 1, 2, 0, tzinfo=UTC),
    )


def test_at_occurrence_is_a_single_point() -> None:
    moment = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    spec = ScheduleSpec(id="once", kind=ScheduleKind.AT, timezone="UTC", at=moment)
    found = occurrences_between(
        spec,
        datetime(2026, 11, 30, tzinfo=UTC),
        datetime(2026, 12, 2, tzinfo=UTC),
    )
    assert found == (moment,)
    assert next_occurrence(spec, datetime(2026, 11, 30, tzinfo=UTC)) == moment
    assert next_occurrence(spec, moment) is None


def test_next_occurrence_is_strictly_later() -> None:
    spec = make_interval()
    assert next_occurrence(spec, datetime(2026, 1, 1, tzinfo=UTC)) == datetime(
        2026, 1, 1, 1, 0, tzinfo=UTC
    )


def test_catch_up_run_once_keeps_only_latest_point() -> None:
    spec = make_interval(next_run_at=datetime(2026, 1, 1, tzinfo=UTC))
    runs = plan_missed(spec, datetime(2026, 1, 1, 3, tzinfo=UTC))
    assert [run.scheduled_at for run in runs] == [datetime(2026, 1, 1, 3, tzinfo=UTC)]
    assert runs[0].merged_scheduled_ats == ()


def test_catch_up_window_with_coalesce_merges_into_latest() -> None:
    spec = make_interval(
        catch_up=CatchUp.WINDOW,
        window_minutes=60,
        next_run_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    runs = plan_missed(spec, datetime(2026, 1, 1, 3, tzinfo=UTC))
    assert len(runs) == 1
    assert runs[0].scheduled_at == datetime(2026, 1, 1, 3, tzinfo=UTC)
    assert runs[0].merged_scheduled_ats == (datetime(2026, 1, 1, 2, tzinfo=UTC),)


def test_catch_up_window_without_coalesce_keeps_each_point() -> None:
    spec = make_interval(
        catch_up=CatchUp.WINDOW,
        window_minutes=60,
        coalesce=False,
        next_run_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    runs = plan_missed(spec, datetime(2026, 1, 1, 3, tzinfo=UTC))
    assert [run.scheduled_at for run in runs] == [
        datetime(2026, 1, 1, 2, tzinfo=UTC),
        datetime(2026, 1, 1, 3, tzinfo=UTC),
    ]


def test_catch_up_skip_produces_no_run() -> None:
    spec = make_interval(
        catch_up=CatchUp.SKIP,
        next_run_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert plan_missed(spec, datetime(2026, 1, 1, 3, tzinfo=UTC)) == ()


def test_catch_up_ignores_future_and_disabled_schedules() -> None:
    future = make_interval(next_run_at=datetime(2026, 1, 1, 4, tzinfo=UTC))
    assert plan_missed(future, datetime(2026, 1, 1, 3, tzinfo=UTC)) == ()
    disabled = make_interval(
        enabled=False,
        next_run_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert plan_missed(disabled, datetime(2026, 1, 1, 3, tzinfo=UTC)) == ()


def test_cron_catch_up_uses_persisted_next_run() -> None:
    spec = make_cron(next_run_at=datetime(2026, 10, 23, 7, 0, tzinfo=UTC))
    runs = plan_missed(spec, datetime(2026, 10, 23, 20, 0, tzinfo=UTC))
    assert [run.scheduled_at for run in runs] == [datetime(2026, 10, 23, 19, 0, tzinfo=UTC)]


def test_window_must_fit_inside_deadline() -> None:
    with pytest.raises(ScheduleError):
        make_cron(window_minutes=240, deadline_minutes=180)


def test_unknown_timezone_is_rejected() -> None:
    with pytest.raises(ScheduleError):
        make_cron(timezone="Mars/Olympus")


def test_bad_cron_expression_is_rejected() -> None:
    with pytest.raises(ScheduleError):
        make_cron(expr="0 3 * *")


def test_interval_requires_anchor() -> None:
    with pytest.raises(ScheduleError):
        ScheduleSpec(id="x", kind=ScheduleKind.INTERVAL, timezone="UTC", every_minutes=10)


def test_naive_at_is_rejected() -> None:
    with pytest.raises(ScheduleError):
        ScheduleSpec(
            id="x",
            kind=ScheduleKind.AT,
            timezone="UTC",
            at=datetime(2026, 1, 1),
        )


def test_scheduled_idempotency_key_truncates_to_whole_seconds() -> None:
    moment = datetime(2026, 1, 1, 0, 0, 0, 500000, tzinfo=UTC)
    assert scheduled_idempotency_key("daily", moment) == "daily:2026-01-01T00:00:00+00:00"
    with pytest.raises(ValueError):
        scheduled_idempotency_key("daily", datetime(2026, 1, 1))


def test_manual_idempotency_key_prefixes_request_key() -> None:
    assert manual_idempotency_key("abc-123") == "manual:abc-123"
    with pytest.raises(ValueError):
        manual_idempotency_key("")


def test_occurrence_times_stay_utc() -> None:
    spec = make_cron(next_run_at=datetime(2026, 10, 23, 7, 0, tzinfo=UTC))
    runs = plan_missed(spec, datetime(2026, 10, 23, 20, 0, tzinfo=UTC))
    assert all(run.scheduled_at.utcoffset() == timedelta(0) for run in runs)


def make_at(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {
        "id": "one_shot",
        "kind": ScheduleKind.AT,
        "timezone": "UTC",
        "at": datetime(2026, 12, 1, 4, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return ScheduleSpec(**values)  # type: ignore[arg-type]


JUMP_NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
JUMP_START = JUMP_NOW - timedelta(days=365)
WINDOW_START = JUMP_NOW - timedelta(minutes=120)
CROSS_NOW = datetime(2026, 12, 1, 16, 0, tzinfo=UTC)  # 上海本地已是次日零点
CROSS_START = CROSS_NOW - timedelta(days=365)
FOLD_NOW = datetime(2026, 11, 1, 7, 0, tzinfo=UTC)  # 纽约回拨日 02:00 EST
AT_PAST = datetime(2026, 11, 20, 4, 0, tzinfo=UTC)
INTERVAL_ANCHOR = datetime(2025, 1, 1, tzinfo=UTC)
INTERVAL_JUMP_START = datetime(2025, 12, 1, 4, 0, tzinfo=UTC)
FUTURE_ANCHOR = datetime(2027, 1, 1, tzinfo=UTC)
INTERVAL_WINDOW_POINTS = (
    datetime(2026, 12, 1, 2, 0, tzinfo=UTC),
    datetime(2026, 12, 1, 3, 0, tzinfo=UTC),
    datetime(2026, 12, 1, 4, 0, tzinfo=UTC),
)


def _record_starts(monkeypatch: pytest.MonkeyPatch, target: str) -> list[datetime]:
    """记下 occurrences 枚举入口每次收到的 start，其余行为不变。"""
    starts: list[datetime] = []
    original = getattr(occurrences, target)

    def spy(spec: ScheduleSpec, start: datetime, end: datetime) -> tuple[datetime, ...]:
        starts.append(start)
        return original(spec, start, end)

    monkeypatch.setattr(occurrences, target, spy)
    return starts


def _refuse_between(monkeypatch: pytest.MonkeyPatch) -> None:
    """occurrences_between 一被调用就失败，用断言证明 skip 零枚举。"""

    def refuse(spec: ScheduleSpec, start: datetime, end: datetime) -> tuple[datetime, ...]:
        raise AssertionError("catch_up=skip 不应调用 occurrences_between")

    monkeypatch.setattr(occurrences, "occurrences_between", refuse)


def _count_day_expansions(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """给 _day_occurrences 计数（一次调用＝展开一个本地日）并照常委托。"""
    calls = [0]
    original = occurrences._day_occurrences

    def spy(cron: CronSpec, day: date, timezone: ZoneInfo) -> list[datetime]:
        calls[0] += 1
        return original(cron, day, timezone)

    monkeypatch.setattr(occurrences, "_day_occurrences", spy)
    return calls


def _minutes(start: datetime, count: int) -> tuple[datetime, ...]:
    return tuple(start + timedelta(minutes=offset) for offset in range(count))


def _points(moments: tuple[datetime, ...]) -> tuple[Occurrence, ...]:
    return tuple(Occurrence(scheduled_at=moment) for moment in moments)


def _point(moment: datetime) -> tuple[Occurrence, ...]:
    return (Occurrence(scheduled_at=moment),)


def _merged(moment: datetime, merged: tuple[datetime, ...]) -> tuple[Occurrence, ...]:
    return (Occurrence(scheduled_at=moment, merged_scheduled_ats=merged),)


def test_catch_up_skip_does_not_expand_missed_range(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = make_cron(expr="* * * * *", catch_up=CatchUp.SKIP, next_run_at=JUMP_START)
    _refuse_between(monkeypatch)
    assert plan_missed(spec, JUMP_NOW) == ()


def test_catch_up_window_clips_expansion_to_window(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = make_cron(
        expr="* * * * *",
        catch_up=CatchUp.WINDOW,
        window_minutes=120,
        coalesce=False,
        next_run_at=JUMP_START,
    )
    day_calls = _count_day_expansions(monkeypatch)
    starts = _record_starts(monkeypatch, "occurrences_between")
    runs = plan_missed(spec, JUMP_NOW)
    assert day_calls[0] <= 3
    assert starts == [WINDOW_START]
    assert runs == _points(_minutes(WINDOW_START, 121))


def test_catch_up_run_once_scans_backwards_within_lookback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = make_cron(expr="* * * * *", next_run_at=JUMP_START)
    day_calls = _count_day_expansions(monkeypatch)
    runs = plan_missed(spec, JUMP_NOW)
    assert day_calls[0] <= 3
    assert runs == (Occurrence(scheduled_at=JUMP_NOW),)


def test_catch_up_run_once_interval_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = make_interval(created_at=INTERVAL_ANCHOR, next_run_at=INTERVAL_JUMP_START)
    starts = _record_starts(monkeypatch, "_interval_occurrences")
    runs = plan_missed(spec, JUMP_NOW)
    assert all(start >= JUMP_NOW - timedelta(days=1) for start in starts)
    assert runs == (Occurrence(scheduled_at=JUMP_NOW),)


def test_catch_up_run_once_respects_dst_fall_back() -> None:
    spec = make_cron(
        timezone="America/New_York",
        expr="30 1 * * *",
        next_run_at=datetime(2026, 10, 1, 5, 30, tzinfo=UTC),
    )
    runs = plan_missed(spec, datetime(2026, 11, 1, 12, 0, tzinfo=UTC))
    assert [run.scheduled_at for run in runs] == [datetime(2026, 11, 1, 5, 30, tzinfo=UTC)]


@pytest.mark.parametrize("catch_up", list(CatchUp))
def test_plan_missed_naive_now_is_rejected(catch_up: CatchUp) -> None:
    spec = make_interval(catch_up=catch_up, next_run_at=datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError):
        plan_missed(spec, datetime(2026, 12, 1, 4, 0))


def _cron_jump(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {"expr": "* * * * *", "next_run_at": JUMP_START}
    values.update(overrides)
    return make_cron(**values)


def _cron_window(window_minutes: int, **overrides: object) -> ScheduleSpec:
    return _cron_jump(catch_up=CatchUp.WINDOW, window_minutes=window_minutes, **overrides)


def _interval_jump(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {
        "created_at": INTERVAL_ANCHOR,
        "next_run_at": INTERVAL_JUMP_START,
    }
    values.update(overrides)
    return make_interval(**values)


def _at_jump(**overrides: object) -> ScheduleSpec:
    values: dict[str, object] = {"at": AT_PAST, "next_run_at": AT_PAST}
    values.update(overrides)
    return make_at(**values)


LONG_JUMP_REFERENCES = [
    pytest.param(_cron_jump(catch_up=CatchUp.SKIP), JUMP_NOW, (), id="cron-skip"),
    pytest.param(_cron_jump(), JUMP_NOW, _point(JUMP_NOW), id="cron-run-once"),
    pytest.param(
        _cron_jump(next_run_at=JUMP_NOW),
        JUMP_NOW,
        _point(JUMP_NOW),
        id="cron-run-once-next-run-at-is-occurrence",
    ),
    pytest.param(
        _cron_window(120, coalesce=False),
        JUMP_NOW,
        _points(_minutes(WINDOW_START, 121)),
        id="cron-window-without-coalesce",
    ),
    pytest.param(
        _cron_window(120, coalesce=True),
        JUMP_NOW,
        _merged(JUMP_NOW, _minutes(WINDOW_START, 120)),
        id="cron-window-with-coalesce",
    ),
    pytest.param(_cron_window(0), JUMP_NOW, _point(JUMP_NOW), id="cron-window-zero"),
    pytest.param(
        _cron_window(120, coalesce=False, next_run_at=CROSS_START),
        CROSS_NOW,
        _points(_minutes(CROSS_NOW - timedelta(minutes=120), 121)),
        id="cron-window-crosses-local-midnight",
    ),
    pytest.param(
        _cron_window(
            120,
            coalesce=False,
            timezone="America/New_York",
            expr="30 1 * * *",
            next_run_at=datetime(2026, 10, 2, 7, 0, tzinfo=UTC),
        ),
        FOLD_NOW,
        _point(datetime(2026, 11, 1, 5, 30, tzinfo=UTC)),
        id="cron-window-dst-fall-back",
    ),
    pytest.param(
        make_cron(expr="0 3 31 2 *", catch_up=CatchUp.RUN_ONCE, next_run_at=JUMP_START),
        JUMP_NOW,
        (),
        id="cron-impossible-run-once",
    ),
    pytest.param(_interval_jump(catch_up=CatchUp.SKIP), JUMP_NOW, (), id="interval-skip"),
    pytest.param(_interval_jump(), JUMP_NOW, _point(JUMP_NOW), id="interval-run-once"),
    pytest.param(
        _interval_jump(catch_up=CatchUp.WINDOW, window_minutes=120, coalesce=False),
        JUMP_NOW,
        _points(INTERVAL_WINDOW_POINTS),
        id="interval-window-without-coalesce",
    ),
    pytest.param(
        _interval_jump(catch_up=CatchUp.WINDOW, window_minutes=120, coalesce=True),
        JUMP_NOW,
        _merged(INTERVAL_WINDOW_POINTS[-1], INTERVAL_WINDOW_POINTS[:-1]),
        id="interval-window-with-coalesce",
    ),
    pytest.param(
        _interval_jump(
            created_at=FUTURE_ANCHOR,
            next_run_at=FUTURE_ANCHOR,
            catch_up=CatchUp.RUN_ONCE,
        ),
        JUMP_NOW,
        (),
        id="interval-anchor-after-now-run-once",
    ),
    pytest.param(
        _interval_jump(
            catch_up=CatchUp.WINDOW,
            window_minutes=120,
            coalesce=False,
            created_at=FUTURE_ANCHOR,
            next_run_at=FUTURE_ANCHOR,
        ),
        JUMP_NOW,
        (),
        id="interval-anchor-after-now-window",
    ),
    pytest.param(_at_jump(catch_up=CatchUp.SKIP), JUMP_NOW, (), id="at-skip"),
    pytest.param(_at_jump(), JUMP_NOW, _point(AT_PAST), id="at-run-once"),
    pytest.param(
        _at_jump(catch_up=CatchUp.WINDOW, window_minutes=120, coalesce=False),
        JUMP_NOW,
        (),
        id="at-window-drops-older-than-window",
    ),
]


@pytest.mark.parametrize(("spec", "now", "expected"), LONG_JUMP_REFERENCES)
def test_catch_up_long_jump_matches_reference(
    spec: ScheduleSpec,
    now: datetime,
    expected: tuple[Occurrence, ...],
) -> None:
    """长跳下各策略的返回与显式参考逐点一致；参考值是窗口语义的实测结果。"""
    assert plan_missed(spec, now) == expected
