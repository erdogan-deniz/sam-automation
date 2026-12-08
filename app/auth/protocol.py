"""Совместимость сообщений Authentication из steam 1.4.4 с protobuf 6."""

from __future__ import annotations

import ast
from functools import cache
from importlib.resources import files


@cache
def register_auth_messages() -> None:
    # Сгенерированный модуль импортирует удалённый google.protobuf.service.
    # Берём только литерал схемы из установленного пакета, без исполнения файла.
    from google.protobuf import (  # type: ignore[import-untyped]
        descriptor_pb2,
        descriptor_pool,
        message_factory,
    )
    from steam.core.msg.unified import method_lookup
    from steam.protobufs import (
        enums_pb2,
        steammessages_base_pb2,
        steammessages_unified_base_pb2,
    )

    source = files("steam.protobufs").joinpath("steammessages_auth_pb2.py")
    schemas = [
        node.value.value
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.keyword)
        and node.arg == "serialized_pb"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, bytes)
    ]
    if len(schemas) != 1:
        raise ImportError("Не найдена схема сообщений авторизации Steam")

    # Отдельный пул не меняет глобальные дескрипторы других служб Steam.
    pool = descriptor_pool.DescriptorPool()
    for dep in (
        descriptor_pb2,
        steammessages_base_pb2,
        steammessages_unified_base_pb2,
        enums_pb2,
    ):
        pool.AddSerializedFile(dep.DESCRIPTOR.serialized_pb)
    schema = pool.AddSerializedFile(schemas[0])
    service = schema.services_by_name["Authentication"]
    for method in service.methods:
        key = f"Authentication.{method.name}#1"
        method_lookup[key, False] = message_factory.GetMessageClass(
            method.input_type
        )
        method_lookup[key, True] = message_factory.GetMessageClass(
            method.output_type
        )
