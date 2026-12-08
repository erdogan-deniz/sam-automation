"""Проверка настоящего кодека Steam в чистом процессе без сети."""

import os
import subprocess
import sys


def test_client_logon_round_trip():
    env = os.environ.copy()
    env.pop("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", None)
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import app
from steam.client import SteamClient
from steam.core.msg import MsgProto
from steam.enums.emsg import EMsg
from steam.utils.proto import proto_to_dict
message=MsgProto(EMsg.ClientLogon)
message.body.account_name="offline-test"
assert message.serialize()
copy=MsgProto(EMsg.ClientLogon)
copy.body.ParseFromString(message.body.SerializeToString())
assert proto_to_dict(copy.body)["account_name"]=="offline-test"
""",
        ],
        env=env,
        check=True,
        timeout=30,
    )
