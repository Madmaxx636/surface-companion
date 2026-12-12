"""Stop asking one person for their password before system changes made through this app.

A polkit rule, written by root, that answers "yes" to the app's admin action for that user while they are logged in
at the computer. It covers nothing else: other programs' password prompts are unaffected.
"""
from __future__ import annotations

import os
import pwd
import re
import sys
from pathlib import Path

RULES_DIR = Path(os.environ.get("SC_POLKIT_RULES", "/etc/polkit-1/rules.d"))
NAME = "49-surface-companion.rules"
RULE = """// Written by Surface Companion. Delete this file, or switch it off in the app, to be asked for a password again.
polkit.addRule(function(action, subject) {
    if (action.id == "org.surfacecompanion.admin" && subject.user == "@USER@" && subject.local && subject.active) {
        return polkit.Result.YES;
    }
});
"""


def _username(uid: int) -> str:
    name = pwd.getpwuid(uid).pw_name
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*\$?", name):   # it goes inside a quoted string in the rule
        raise ValueError("This user name can't be used in a polkit rule")
    return name


def asks(uid: int) -> bool:
    try:
        return f'subject.user == "{_username(uid)}"' not in (RULES_DIR / NAME).read_text()
    except (OSError, KeyError, ValueError):
        return True


def set_asks(uid: int, ask: bool) -> None:
    path = RULES_DIR / NAME
    if ask:
        path.unlink(missing_ok=True)
        return
    RULES_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(RULE.replace("@USER@", _username(uid)))
    path.chmod(0o644)                                                # polkitd has to be able to read it


if __name__ == "__main__":
    set_asks(int(sys.argv[1]), False)
