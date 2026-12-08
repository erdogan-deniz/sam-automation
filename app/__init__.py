"""Пакет app — ядро SAM Automation: конфигурация, кэш, логирование, исключения."""

import os

# steam 1.4.4 ships older generated descriptors. Select the compatible
# implementation before any submodule can import Steam or protobuf.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
