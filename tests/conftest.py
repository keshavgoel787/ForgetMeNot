"""Test setup: stub third-party clients so tests run without credentials or network."""

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class FakeCursor:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self._closed = False

    def cursor(self):
        return FakeCursor()

    def is_closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def commit(self):
        pass


class FakeSnowflakeError(Exception):
    pass


def _install_stubs():
    connector = types.ModuleType("snowflake.connector")
    connector.connections_made = []

    def connect(**kwargs):
        conn = FakeConnection()
        connector.connections_made.append(conn)
        return conn

    connector.connect = connect
    errors = types.ModuleType("snowflake.connector.errors")
    errors.Error = FakeSnowflakeError
    connector.errors = errors

    snowflake = types.ModuleType("snowflake")
    snowflake.connector = connector
    sys.modules.setdefault("snowflake", snowflake)
    sys.modules.setdefault("snowflake.connector", connector)
    sys.modules.setdefault("snowflake.connector.errors", errors)

    genai = types.ModuleType("google.generativeai")
    genai.configure = lambda **kw: None
    genai.GenerativeModel = lambda name: None
    google = sys.modules.get("google") or types.ModuleType("google")
    google.generativeai = genai
    sys.modules.setdefault("google", google)
    sys.modules.setdefault("google.generativeai", genai)


_install_stubs()
