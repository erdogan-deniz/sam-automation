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


def test_auth_requests_and_responses_round_trip_without_network():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import app
from app.auth.protocol import register_auth_messages
from steam.core.msg.unified import get_um
from steam.utils.proto import proto_fill_from_dict

register_auth_messages()
register_auth_messages()
cases = [
    ("BeginAuthSessionViaCredentials",
     dict(account_name="offline", encrypted_password="test", encryption_timestamp=1,
          remember_login=True, persistence=1, guard_data="", platform_type=1,
          device_details=dict(device_friendly_name="test", platform_type=1, os_type=16)),
     dict(client_id=7, request_id=b"request", steamid=10)),
    ("UpdateAuthSessionWithSteamGuardCode",
     dict(client_id=7, steamid=10, code="test", code_type=3), {}),
    ("BeginAuthSessionViaQR", dict(device_friendly_name="SAM Automation", platform_type=1,
     device_details=dict(device_friendly_name="SAM Automation",platform_type=1,os_type=16)),
     dict(challenge_url="https://s.team/q/1/test",client_id=7,request_id=b"request")),
    ("PollAuthSessionStatus", dict(client_id=7, request_id=b"request"),
     dict(access_token="test", refresh_token="test")),
    ("GenerateAccessTokenForApp", dict(steamid=10, refresh_token="test"),
     dict(access_token="test")),
]
for name, request, response in cases:
    for reply, fields in [(False, request), (True, response)]:
        cls = get_um("Authentication." + name + "#1", response=reply)
        message = cls()
        proto_fill_from_dict(message, fields)
        assert cls.FromString(message.SerializeToString()) == message
""",
        ],
        check=True,
        timeout=30,
    )
