"""A tiny stand-in for xdg-desktop-portal, for testing opendive.wayland without a desktop.

Runs on a private session bus (dbus-run-session). Answers RemoteDesktop, ScreenCast and
GlobalShortcuts requests the way GNOME's portal does, and records every Notify* call.
"""
from __future__ import annotations

import os
import threading

from jeepney import DBusAddress, HeaderFields, MessageType, new_error, new_method_return, new_signal
from jeepney.bus_messages import message_bus
from jeepney.fds import FileDescriptor
from jeepney.io.blocking import open_dbus_connection

BUS = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"


class FakePortal:
    def __init__(self, size=(1920, 1080), node=42, decline=False):
        self.size = size
        self.node = node
        self.decline = decline
        self.calls: list[tuple] = []
        self.restore_tokens_seen: list[str] = []
        self.conn = open_dbus_connection(bus="SESSION", enable_fds=True)
        self.conn.send_and_get_reply(message_bus.RequestName(BUS))
        self._stop = False
        self._sessions = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def activate(self, shortcut_id: str, session: str):
        sig = new_signal(DBusAddress(PATH, interface="org.freedesktop.portal.GlobalShortcuts"),
                         "Activated", "osta{sv}", (session, shortcut_id, 0, {}))
        self.conn.send(sig)

    def _respond(self, msg, results: dict, code=0):
        sender = msg.header.fields[HeaderFields.sender][1:].replace(".", "_")
        opts = [a for a in msg.body if isinstance(a, dict)][-1]
        token = opts["handle_token"][1]
        req = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        self.conn.send(new_method_return(msg, "o", (req,)))
        sig = new_signal(DBusAddress(req, interface="org.freedesktop.portal.Request"), "Response", "ua{sv}",
                         (code, results))
        self.conn.send(sig)

    def _loop(self):
        while not self._stop:
            try:
                msg = self.conn.receive(timeout=0.5)
            except TimeoutError:
                continue
            except Exception:
                return
            if msg.header.message_type != MessageType.method_call:
                continue
            member = msg.header.fields.get(HeaderFields.member)
            iface = msg.header.fields.get(HeaderFields.interface, "")
            self.calls.append((iface.rsplit(".", 1)[-1], member, msg.body))
            if member == "CreateSession":
                self._sessions += 1
                sess = f"/org/freedesktop/portal/desktop/session/x/s{self._sessions}"
                self._respond(msg, {"session_handle": ("s", sess)})
            elif member == "SelectDevices":
                tok = msg.body[1].get("restore_token", ("s", ""))[1]
                self.restore_tokens_seen.append(tok)
                self._respond(msg, {})
            elif member in ("SelectSources", "BindShortcuts"):
                self._respond(msg, {}, code=1 if (self.decline and member == "BindShortcuts") else 0)
            elif member == "Start":
                streams = [(self.node, {"size": ("(ii)", self.size), "position": ("(ii)", (0, 0))})]
                self._respond(msg, {"devices": ("u", 3), "streams": ("a(ua{sv})", streams),
                                    "restore_token": ("s", "tok-123")}, code=1 if self.decline else 0)
            elif member == "OpenPipeWireRemote":
                r, w = os.pipe()
                self.conn.send(new_method_return(msg, "h", (FileDescriptor(r),)))
                os.close(w)
            elif member and member.startswith("Notify"):
                self.conn.send(new_method_return(msg))
            elif member == "Close":
                self.conn.send(new_method_return(msg))
            elif member == "Get":   # Properties.Get(version)
                self.conn.send(new_method_return(msg, "v", (("u", 2),)))
            else:
                self.conn.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod"))

    def stop(self):
        self._stop = True
        self.thread.join(2)
        self.conn.close()
