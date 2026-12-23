import pytest

from ticket_code import get_ticket_secret, is_valid_code, ticket_code


@pytest.fixture(autouse=True)
def ticket_secret(monkeypatch):
    monkeypatch.setenv("TICKET_SECRET", "test-ticket-secret-of-at-least-32-bytes")


def test_genuine_code_is_accepted():
    code = ticket_code("42-1-1")

    assert code.startswith("42-1-1:")
    assert is_valid_code(code)


@pytest.mark.parametrize("forged", ["", "42-1-1", "42-1-1:", "42-1-1:é", "42-1-1:" + "0" * 20])
def test_unsigned_code_is_refused(forged):
    assert not is_valid_code(forged)


def test_signature_cannot_be_reused_for_another_ticket():
    signature = ticket_code("42-1-1").partition(":")[2]

    assert not is_valid_code(f"42-1-2:{signature}")


def test_code_signed_with_another_secret_is_refused(monkeypatch):
    code = ticket_code("42-1-1")
    monkeypatch.setenv("TICKET_SECRET", "another-secret-of-at-least-32-bytes!!")

    assert not is_valid_code(code)


def test_short_secret_is_refused(monkeypatch):
    monkeypatch.setenv("TICKET_SECRET", "trop-court")

    with pytest.raises(RuntimeError):
        get_ticket_secret()
