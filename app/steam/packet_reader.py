"""Исправление разбора пакетов в steam.core.connection (библиотека 1.4.4).

Connection._read_packets выходит на неполном пакете, не сохранив остаток
буфера: разобранные пакеты остаются в нём и уходят в очередь снова на каждой
следующей порции в 16 КБ. Список лицензий (~900 КБ), за которым в потоке идёт
ещё один, обрабатывался 58 раз. Живьём 30.11.2026: add_demos занял 11,6 ГБ,
паузы в 30с растягивались до 206с, и сессия Steam обрывалась на 5–20-й минуте.
"""

from __future__ import annotations

import logging
import struct
from types import MethodType
from typing import Any

log = logging.getLogger("sam_automation")


def _read_packets(conn: Any) -> None:
    header_size = conn.FMT_SIZE
    buf = conn._readbuf

    while len(buf) > header_size:
        message_length, magic = struct.unpack_from(conn.FMT, buf)

        if magic != conn.MAGIC:
            log.warning("Steam CM: повреждённый поток — разрываю соединение")
            conn.disconnect()
            return

        packet_length = header_size + message_length
        if len(buf) < packet_length:
            break  # неполный пакет ждёт следующей порции

        conn.recv_queue.put(buf[header_size:packet_length])
        buf = buf[packet_length:]

    conn._readbuf = buf


def fix_packet_reader(connection: Any) -> None:
    """Подменяет разбор пакетов у конкретного соединения."""
    if connection is not None:
        connection._read_packets = MethodType(_read_packets, connection)
