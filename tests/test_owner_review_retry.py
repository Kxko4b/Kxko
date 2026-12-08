"""Regression tests for resumable active-goal owner-review holds."""

from kxko import _v2_owner_review_retry_due

RAIL_GOAL = (
    "goal-1",
    "Rail Builder: snap highlight, parallel track, signal snapping, "
    "ramp numeric input, S-curve connector and grass clearing",
)


def test_active_rail_builder_goal_retries_after_review_hold():
    task = {"status": "paused", "checkpoint": {
        "owner_review_hold_reported": True, "owner_review_retry_after": 100,
    }}
    assert _v2_owner_review_retry_due(task, RAIL_GOAL, current_time=100)


def test_active_rail_builder_goal_waits_for_retry_cooldown():
    task = {"status": "paused", "checkpoint": {
        "owner_review_hold_reported": True, "owner_review_retry_after": 101,
    }}
    assert not _v2_owner_review_retry_due(task, RAIL_GOAL, current_time=100)


def test_unrelated_goal_does_not_bypass_review_hold():
    task = {"status": "paused", "checkpoint": {"owner_review_hold_reported": True}}
    assert not _v2_owner_review_retry_due(task, ("goal-2", "Unrelated task"), current_time=100)


def test_paused_status_and_review_marker_are_required():
    task = {"status": "active", "checkpoint": {"owner_review_retry_after": 0}}
    assert not _v2_owner_review_retry_due(task, RAIL_GOAL, current_time=100)
    task["status"] = "paused"
    task["checkpoint"] = {}
    assert not _v2_owner_review_retry_due(task, RAIL_GOAL, current_time=100)
