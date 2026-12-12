import os

import pytest

from surface_companion import actions, passwordless


@pytest.fixture(autouse=True)
def rules(tmp_path, monkeypatch):
    monkeypatch.setattr(passwordless, "RULES_DIR", tmp_path / "rules.d")
    return tmp_path / "rules.d" / passwordless.NAME


def test_switching_off_and_back_on(rules):
    uid = os.getuid()
    assert passwordless.asks(uid)
    passwordless.set_asks(uid, False)
    text = rules.read_text()
    assert not passwordless.asks(uid) and "org.surfacecompanion.admin" in text
    assert "subject.local && subject.active" in text and rules.stat().st_mode & 0o777 == 0o644
    passwordless.set_asks(uid, True)
    assert passwordless.asks(uid) and not rules.exists()


def test_turning_it_on_needs_the_admin_password():
    acts = actions.build(actions.Settings())
    assert acts["set_password_prompts"].polkit == actions.POLKIT_ADMIN


def test_names_that_could_break_out_of_the_rule_are_refused(monkeypatch):
    monkeypatch.setattr(passwordless.pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": 'a" || true || "'}))
    with pytest.raises(ValueError):
        passwordless.set_asks(1000, False)
