from datetime import timedelta

from app.config import Settings
from app.metrics import Metrics
from app.models import PushMessage
from app.push_router import PushRouter


def test_cooldown_suppresses_second_medium_push():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    first = PushMessage(urgency=3, category="direct_question", body="Nami Nori")
    second = PushMessage(urgency=3, category="other", body="There are 365 days in a year.")
    router._recent_pushes.append(first)
    ok, reason = router.validate_push_allowed(second)
    assert not ok
    assert reason == "cooldown"


def test_fresh_fact_answer_bypasses_global_cooldown():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    first = PushMessage(urgency=3, category="direct_question", body="Nami Nori")
    second = PushMessage(
        urgency=3,
        category="direct_question",
        body="The capital of Estonia is Tallinn.",
    )
    router._recent_pushes.append(first)
    ok, reason = router.validate_push_allowed(second)
    assert ok
    assert reason == "ok"


def test_repeated_fact_answer_still_suppressed_inside_cooldown():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    first = PushMessage(urgency=3, category="direct_question", body="The capital is Tallinn.")
    second = PushMessage(urgency=3, category="fact_help", body="The capital is Tallinn.")
    router._recent_pushes.append(first)
    ok, reason = router.validate_push_allowed(second)
    assert not ok
    assert reason == "cooldown"


def test_urgency_five_bypasses_cooldown():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    first = PushMessage(urgency=3, category="direct_question", body="Nami Nori")
    second = PushMessage(urgency=5, category="correction", body="The dosage is 5 mg, not 50 mg.")
    router._recent_pushes.append(first)
    ok, reason = router.validate_push_allowed(second)
    assert ok
    assert reason == "ok"


def test_max_three_pushes_per_ten_minutes():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    for idx in range(3):
        push = PushMessage(urgency=3, category="other", body=f"Message {idx}")
        push.created_at = push.created_at - timedelta(minutes=idx)
        router._recent_pushes.append(push)
    ok, reason = router.validate_push_allowed(
        PushMessage(urgency=3, category="other", body="Another message")
    )
    assert not ok
    assert reason == "max_pushes_per_window"


def test_fact_answer_bypasses_max_pushes_window():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    for idx in range(3):
        push = PushMessage(urgency=3, category="other", body=f"Message {idx}")
        push.created_at = push.created_at - timedelta(minutes=idx)
        router._recent_pushes.append(push)
    ok, reason = router.validate_push_allowed(
        PushMessage(urgency=3, category="fact_help", body="The capital of Estonia is Tallinn.")
    )
    assert ok
    assert reason == "ok"


def test_fresh_correction_bypasses_global_cooldown():
    router = PushRouter(settings=Settings(auth_token="test"), metrics=Metrics())
    first = PushMessage(urgency=3, category="direct_question", body="Nami Nori")
    second = PushMessage(
        urgency=4,
        category="correction",
        body="BTW, a common year has 365 days.",
    )
    router._recent_pushes.append(first)
    ok, reason = router.validate_push_allowed(second)
    assert ok
    assert reason == "ok"
