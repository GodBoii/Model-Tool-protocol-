"""A legacy initialize result advertises experimental features by presence."""

import pytest

from mtp.mcp import MCPJsonRpcServer
from mtp.runtime import ToolRegistry


@pytest.mark.parametrize(
    "progress,cancellation,expected",
    [
        (True, True, {"progressNotifications": {}, "requestCancellation": {}}),
        (True, False, {"progressNotifications": {}}),
        (False, True, {"requestCancellation": {}}),
        (False, False, {}),
    ],
)
def test_legacy_experimental_capabilities(progress, cancellation, expected):
    server = MCPJsonRpcServer(
        tools=ToolRegistry(),
        support_progress=progress,
        support_cancellation=cancellation,
    )
    response = server.handle_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-11-25"},
    })
    assert response["result"]["capabilities"]["experimental"] == expected
