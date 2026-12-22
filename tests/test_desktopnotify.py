from PyQt6.QtDBus import QDBusMessage

from surface_companion.ui import desktopnotify


class Bus:
    """Stands in for the session bus: nothing is sent to the real desktop."""

    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def connect(self, *args):
        return True

    def call(self, msg, *args):
        self.calls.append(msg)
        return msg.createReply([7]) if self.ok else msg.createErrorReply("org.freedesktop.DBus.Error.ServiceUnknown", "none")


def _signal(*args):
    msg = QDBusMessage.createSignal(desktopnotify.PATH, desktopnotify.SERVICE, "ActionInvoked")
    msg.setArguments(list(args))
    return msg


def test_a_notification_names_the_app_and_a_click_opens_it():
    opened = []
    bus = Bus()
    n = desktopnotify.Notifier(lambda: opened.append(True), bus=bus)
    assert n.send("An update failed", "No network")
    assert bus.calls[0].member() == "Notify"
    sent = desktopnotify.Notifier.arguments("An update failed", "No network")
    assert sent[0] == "Surface Companion" and sent[3:5] == ["An update failed", "No network"]
    assert sent[6] == {"desktop-entry": "surface-companion"}       # listed under the app in the system's settings
    n.clicked(_signal(99, "default"))                               # somebody else's notification
    assert not opened
    n.clicked(_signal(7, "default"))
    n.clicked(_signal(7, "default"))
    assert opened == [True]


def test_with_no_notification_service_the_caller_is_told_to_fall_back():
    assert not desktopnotify.Notifier(lambda: None, bus=Bus(ok=False)).send("t", "b")


def test_a_click_brings_the_permission_to_come_forward(monkeypatch):
    import os
    monkeypatch.setenv("XDG_ACTIVATION_TOKEN", "")          # whatever the test leaves is undone afterwards
    n = desktopnotify.Notifier(lambda: None, bus=Bus())
    n.send("An update failed", "No network")
    n.permit(_signal(99, "somebody else's"))
    assert not os.environ["XDG_ACTIVATION_TOKEN"]
    n.permit(_signal(7, "token-9"))
    assert os.environ["XDG_ACTIVATION_TOKEN"] == "token-9"
