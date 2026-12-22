"""Notifications sent the desktop's own way.

The tray icon can show a message by itself, but then the desktop doesn't know which application sent it: it can't be
set up in the system's notification settings, and clicking it does nothing. Sent with the application's desktop entry
it behaves like any other program's.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import QMetaType, QObject, pyqtSlot
from PyQt6.QtDBus import QDBus, QDBusArgument, QDBusConnection, QDBusMessage

SERVICE = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"


class Notifier(QObject):
    """Sends notifications and calls `open_app` when one of them is clicked."""

    def __init__(self, open_app, bus: QDBusConnection | None = None, parent=None):
        super().__init__(parent)
        self.bus = bus or QDBusConnection.sessionBus()
        self.open_app, self.sent = open_app, set()
        self.buttons: dict = {}        # notification -> {button key: what it does}
        self.bus.connect("", PATH, SERVICE, "ActivationToken", self.permit)
        self.bus.connect("", PATH, SERVICE, "ActionInvoked", self.clicked)

    @staticmethod
    def arguments(title: str, body: str, buttons=()) -> list:
        """For Notify: name, notification to replace, icon, title, text, buttons, hints, how long.
        `buttons` are (key, label, what to do) besides the usual click to open the app."""
        keys = ["default", "Open"] + [part for key, label, _ in buttons for part in (key, label)]
        return ["Surface Companion", QDBusArgument(0, QMetaType.Type.UInt.value), "surface-companion", title, body,
                QDBusArgument(keys, QMetaType.Type.QStringList.value),
                {"desktop-entry": "surface-companion"}, -1]

    def send(self, title: str, body: str, buttons=()) -> bool:
        """False when there is nobody to show it, so the caller can fall back."""
        msg = QDBusMessage.createMethodCall(SERVICE, PATH, SERVICE, "Notify")
        msg.setArguments(self.arguments(title, body, buttons))
        reply = self.bus.call(msg, QDBus.CallMode.Block, 2000)
        if reply.type() != QDBusMessage.MessageType.ReplyMessage:
            return False
        nid = reply.arguments()[0]
        self.sent.add(nid)
        self.buttons[nid] = {key: do for key, _, do in buttons}
        return True

    @pyqtSlot(QDBusMessage)
    def permit(self, message: QDBusMessage) -> None:
        """Wayland: the permission to come forward that goes with a click, sent just before the click itself."""
        args = message.arguments()
        if len(args) == 2 and args[0] in self.sent and args[1]:
            os.environ["XDG_ACTIVATION_TOKEN"] = str(args[1])

    @pyqtSlot(QDBusMessage)
    def clicked(self, message: QDBusMessage) -> None:
        args = message.arguments()
        if len(args) == 2 and args[0] in self.sent:
            self.sent.discard(args[0])
            self.buttons.pop(args[0], {}).get(args[1], self.open_app)()
