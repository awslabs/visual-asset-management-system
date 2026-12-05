"""A client that disconnects cancels its request at the gate (#1721).

The gate hands the SDK app a request whose cancellation scope the client's disconnect cancels, so a tool
call still waiting for a worker is abandoned and gives its slot back. The inner app here stands in for the
SDK: it waits until it is cancelled or answers.
"""

import anyio
import pytest

from vams_mcp.http_app import RemoteGate


class _Identity:
    user_id = "alice"
    client_id = "client-1"


class _Verifier:
    def verify(self, token):
        return _Identity()


class _Settings:
    resource_path = "/mcp"
    metadata_url = "http://localhost/.well-known/oauth-protected-resource"

    def protected_resource_metadata(self):
        return {}


def _scope():
    return {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"authorization", b"Bearer t"), (b"content-type", b"application/json")],
    }


def _gate(inner):
    return RemoteGate(inner, _Verifier(), _Settings())


@pytest.mark.anyio
async def test_a_disconnect_cancels_the_request_still_waiting_inside_the_app():
    state = {"cancelled": False, "finished": False}

    async def inner(scope, receive, send):
        await receive()  # the body
        try:
            await anyio.sleep(30)  # a tool call waiting for a worker
            state["finished"] = True
        except BaseException:
            state["cancelled"] = True
            raise

    messages = [
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.disconnect"},
    ]

    async def receive():
        message = messages.pop(0)
        if not messages:
            await anyio.sleep(0.05)  # the client goes away shortly after sending
        return message

    async def send(message):
        return None

    with anyio.fail_after(5):
        await _gate(inner)(_scope(), receive, send)

    assert state == {"cancelled": True, "finished": False}


@pytest.mark.anyio
async def test_a_request_that_stays_connected_runs_to_its_answer():
    answered = []

    async def inner(scope, receive, send):
        await receive()
        await anyio.sleep(0.05)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    gate_messages = [{"type": "http.request", "body": b"{}", "more_body": False}]

    async def receive():
        if gate_messages:
            return gate_messages.pop(0)
        await anyio.sleep(30)  # the connection stays open until the app has answered

    async def send(message):
        answered.append(message["type"])

    with anyio.fail_after(5):
        await _gate(inner)(_scope(), receive, send)

    assert answered == ["http.response.start", "http.response.body"]
