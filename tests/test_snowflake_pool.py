import snowflake.connector as connector
import pytest

FakeSnowflakeError = connector.errors.Error

from scripts.lib import snowflake_client
from scripts.lib.snowflake_client import SnowflakeClient

CONFIG = {"user": "u", "account": "a"}


@pytest.fixture(autouse=True)
def fresh_pool():
    snowflake_client.reset_pools()
    connector.connections_made.clear()
    yield
    snowflake_client.reset_pools()


def test_sequential_context_managers_reuse_one_connection():
    for _ in range(5):
        with SnowflakeClient(CONFIG) as client:
            assert client.cursor is not None
    assert len(connector.connections_made) == 1
    assert not connector.connections_made[0].is_closed()


def test_concurrent_borrows_get_distinct_connections():
    with SnowflakeClient(CONFIG) as a, SnowflakeClient(CONFIG) as b:
        assert a.conn is not b.conn
    assert len(connector.connections_made) == 2


def test_cursor_closed_on_exit():
    with SnowflakeClient(CONFIG) as client:
        cursor = client.cursor
    assert cursor.closed


def test_snowflake_error_discards_connection():
    with pytest.raises(FakeSnowflakeError):
        with SnowflakeClient(CONFIG):
            raise FakeSnowflakeError("session expired")
    assert connector.connections_made[0].is_closed()
    with SnowflakeClient(CONFIG):
        pass
    assert len(connector.connections_made) == 2


def test_application_error_keeps_connection():
    with pytest.raises(KeyError):
        with SnowflakeClient(CONFIG):
            raise KeyError("bug in handler, not in Snowflake")
    with SnowflakeClient(CONFIG):
        pass
    assert len(connector.connections_made) == 1


def test_closed_connection_is_not_handed_out_again():
    with SnowflakeClient(CONFIG) as client:
        conn = client.conn
    conn.close()  # e.g. server dropped it while idle
    with SnowflakeClient(CONFIG) as client2:
        assert not client2.conn.is_closed()
    assert len(connector.connections_made) == 2


def test_idle_connections_expire(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(snowflake_client.time, "monotonic", lambda: clock[0])
    with SnowflakeClient(CONFIG):
        pass
    clock[0] += snowflake_client.IDLE_TIMEOUT_SECONDS + 1
    with SnowflakeClient(CONFIG):
        pass
    assert connector.connections_made[0].is_closed()
    assert len(connector.connections_made) == 2


def test_idle_pool_is_capped():
    clients = [SnowflakeClient(CONFIG).__enter__() for _ in range(snowflake_client.POOL_MAX_IDLE + 2)]
    for c in clients:
        c.__exit__(None, None, None)
    open_conns = [c for c in connector.connections_made if not c.is_closed()]
    assert len(open_conns) == snowflake_client.POOL_MAX_IDLE


def test_explicit_connect_close_is_unpooled():
    client = SnowflakeClient(CONFIG).connect()
    client.close()
    assert connector.connections_made[0].is_closed()
