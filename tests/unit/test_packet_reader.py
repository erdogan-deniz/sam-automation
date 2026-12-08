"""Каждое сообщение Steam CM обрабатывается один раз.

steam 1.4.4: Connection._read_packets выходит на неполном пакете, не сохранив
остаток буфера, — разобранные пакеты остаются в нём и уходят в очередь снова
на каждой следующей порции. Список лицензий (~900 КБ) приходил по 58 раз,
процесс add_demos разрастался до 11 ГБ и терял связь (30.11.2026).
"""

import struct

import pytest
from steam.core.connection import TCPConnection

from app.steam.packet_reader import fix_packet_reader

_CHUNK = 16384  # размер recv в библиотеке


def _packet(body: bytes) -> bytes:
    header = struct.pack(TCPConnection.FMT, len(body), TCPConnection.MAGIC)
    return header + body


def _feed(conn: TCPConnection, stream: bytes, chunk: int) -> list[bytes]:
    """Повторяет _reader_loop: дописать порцию в буфер и разобрать пакеты."""
    for start in range(0, len(stream), chunk):
        conn._readbuf += stream[start : start + chunk]
        conn._read_packets()
    return list(conn.recv_queue.queue)


_SHORT = [b"a" * 10, b"b" * 20, b"c" * 30]


@pytest.mark.parametrize(
    ("bodies", "chunk"),
    [
        ([b"a" * 100, b"B" * 925_000], _CHUNK),
        ([b"a" * 100, b"B" * 925_000, b"C" * 925_000, b"d" * 100], _CHUNK),
        (_SHORT, _CHUNK),
        (_SHORT, 7),  # порция меньше заголовка пакета
    ],
)
def test_every_message_delivered_once(bodies, chunk):
    conn = TCPConnection()
    fix_packet_reader(conn)

    delivered = _feed(conn, b"".join(map(_packet, bodies)), chunk)

    assert delivered == bodies
    assert conn._readbuf == b""


def test_bad_magic_disconnects(monkeypatch):
    conn = TCPConnection()
    fix_packet_reader(conn)
    dropped: list[bool] = []
    monkeypatch.setattr(conn, "disconnect", lambda: dropped.append(True))
    conn._readbuf = struct.pack(TCPConnection.FMT, 4, b"XXXX") + b"body"

    conn._read_packets()

    assert dropped == [True]
    assert list(conn.recv_queue.queue) == []


def test_missing_connection_is_ignored():
    fix_packet_reader(None)


def test_cm_login_fixes_connection(monkeypatch):
    from app.steam import steam_cm

    class _Client:
        def __init__(self) -> None:
            self.connection = TCPConnection()

        def set_credential_location(self, *_a) -> None:
            pass

        def once(self, *_a) -> None:
            pass

        def disconnect(self) -> None:
            pass

    client = _Client()
    monkeypatch.setattr("steam.client.SteamClient", lambda: client)
    monkeypatch.setattr(steam_cm, "_steam_api_reachable", lambda *a, **k: True)

    def _stop():
        raise EOFError("дальше вход не нужен")

    monkeypatch.setattr(steam_cm, "_load_session", _stop)
    with pytest.raises(EOFError):
        steam_cm._cm_login("user")

    bodies = [b"a" * 100, b"B" * 50_000]
    stream = b"".join(map(_packet, bodies))

    assert _feed(client.connection, stream, _CHUNK) == bodies
