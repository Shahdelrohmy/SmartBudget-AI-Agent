import threading

from app.config import get_settings
from app.graph import run_chat
from app.security import use_context
from app.tools import add_transaction
from tests.conftest import audit_rows, make_ctx


def test_same_request_twice_creates_one_record(ctx_a, fake):
    first = run_chat(ctx_a, "Lunch 120")
    second = run_chat(ctx_a, "Lunch 120")
    assert first["status"] == second["status"] == "ok"
    assert len(fake.expenses("userA")) == 1
    assert "duplicate" in second["reply"].lower()


def test_arabic_digits_and_ascii_digits_are_the_same_transaction(ctx_a, fake):
    run_chat(ctx_a, "غدا 120")
    run_chat(ctx_a, "غدا ١٢٠")
    assert len(fake.expenses("userA")) == 1                         # digits are normalised before hashing


def test_different_note_or_amount_is_a_new_transaction(ctx_a, fake):
    run_chat(ctx_a, "Lunch 120")
    run_chat(ctx_a, "Lunch 121")
    run_chat(ctx_a, "Dinner 120")
    assert len(fake.expenses("userA")) == 3


def test_tool_level_duplicate_flag(ctx_a, fake):
    args = add_transaction.Args(kind="expense", amount=50, category="Dining", note="tea")
    with use_context(ctx_a):
        a, b = add_transaction.execute(args), add_transaction.execute(args)
    assert (a.created, a.duplicate, b.created, b.duplicate) == (True, False, False, True)
    assert a.record_id == b.record_id and a.idempotency_key == b.idempotency_key


def test_window_expiry_allows_the_same_transaction_again(ctx_a, fake):
    get_settings().idempotency_window_s = 0
    run_chat(ctx_a, "Lunch 120")
    run_chat(ctx_a, "Lunch 120")
    assert len(fake.expenses("userA")) == 2


def test_parallel_requests_still_create_one_record(ctx_a, fake):
    args = add_transaction.Args(kind="expense", amount=75, category="Dining", note="race")
    out = []

    def go():
        with use_context(ctx_a):
            out.append(add_transaction.execute(args))
    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(fake.expenses("userA")) == 1 and sum(r.created for r in out) == 1


def test_failed_write_does_not_block_a_retry(ctx_a, fake):
    args = add_transaction.Args(kind="expense", amount=60, category="Dining", note="retry me")
    fake.down = True
    with use_context(ctx_a):
        try:
            add_transaction.execute(args)
        except Exception:
            pass
        fake.down = False
        assert add_transaction.execute(args).created is True
    assert len(fake.expenses("userA")) == 1


def test_same_transaction_for_two_users_is_not_a_duplicate(ctx_a, user_b, fake):
    run_chat(ctx_a, "Lunch 120")
    run_chat(make_ctx(user_b), "Lunch 120")
    assert len(fake.expenses("userA")) == len(fake.expenses("userB")) == 1
