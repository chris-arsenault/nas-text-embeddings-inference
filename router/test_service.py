import base64
import io
import json
import struct
from unittest.mock import Mock

import httpx
import pytest
from botocore.exceptions import ClientError

from service import DEFAULT_TASK, DIMENSIONS, LLAMA, NOMIC, QWEN, TEI, TITAN, app

pytestmark = pytest.mark.anyio
URL = "/v1/embeddings"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def router(monkeypatch):
    # All model traffic must hit these explicit fakes, including error cases.
    session = Mock()
    monkeypatch.setattr("service.boto3.Session", session)
    local = Mock()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(local)) as engine,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
    ):
        app.state.client = engine
        yield api, local, session


def result(model, size, count=1):
    return httpx.Response(
        200,
        json={
            "model": model,
            "usage": {"prompt_tokens": count * 3},
            "data": [
                {"index": i, "embedding": [3 + i, 4] + [0] * (size - 2)}
                for i in reversed(range(count))
            ],
        },
    )


@pytest.mark.parametrize(
    "extra,expected",
    [
        ({}, "item"),
        ({"model": "nomic-embed-text"}, "item"),
        ({"model": NOMIC, "dimensions": 768, "encoding_format": "float"}, "item"),
        ({"input_type": "query"}, "search_query: item"),
        ({"input_type": "document"}, "search_document: item"),
    ],
)
async def test_nomic(router, extra, expected):
    api, local, session = router
    local.return_value = result(NOMIC, 768, 2)
    response = await api.post(URL, json={"input": ["item", "item"], **extra})
    response.raise_for_status()
    request = local.call_args.args[0]
    assert str(request.url) == TEI + URL
    assert json.loads(request.content) == {
        "model": NOMIC,
        "input": [expected] * 2,
        "dimensions": 768,
        "encoding_format": "float",
    }
    data = response.json()
    assert data["model"] == NOMIC
    assert [r["embedding"][0] for r in data["data"]] == [3, 4]
    session.assert_not_called()


@pytest.mark.parametrize(
    "extra,prefix",
    [
        ({"input_type": "query"}, f"Instruct: {DEFAULT_TASK}\nQuery: "),
        ({"input_type": "query", "instruction": "Find code"}, "Instruct: Find code\nQuery: "),
        ({"input_type": "document"}, ""),
    ],
)
async def test_qwen(router, extra, prefix):
    api, local, session = router
    local.side_effect = [result(QWEN, 4096), result(QWEN, 4096)]
    response = await api.post(
        URL,
        json={
            "model": QWEN,
            "input": ["a", "b"],
            "dimensions": 32,
            "encoding_format": "base64",
            **extra,
        },
    )
    response.raise_for_status()
    requests = [call.args[0] for call in local.call_args_list]
    assert all(str(r.url) == LLAMA + URL for r in requests)
    assert [json.loads(r.content)["input"] for r in requests] == [[prefix + "a"], [prefix + "b"]]
    data = response.json()
    assert data["usage"] == {"prompt_tokens": 6, "total_tokens": 6}
    assert [r["index"] for r in data["data"]] == [0, 1]
    vector = struct.unpack("<32f", base64.b64decode(data["data"][0]["embedding"]))
    assert vector == pytest.approx([0.6, 0.8] + [0] * 30)
    session.assert_not_called()


async def test_titan_regional_role_and_payload(router):
    api, local, session = router

    def invoke(**kwargs):
        assert kwargs["modelId"] == TITAN
        payload = json.loads(kwargs["body"])
        i = ["a", "b"].index(payload["inputText"])
        assert payload == {"inputText": ["a", "b"][i], "dimensions": 256, "normalize": True}
        data = {
            "embedding": [float(i == 0), float(i == 1)] + [0] * 254,
            "inputTextTokenCount": i + 3,
        }
        return {"body": io.BytesIO(json.dumps(data).encode())}

    client = session.return_value.client
    client.return_value.invoke_model.side_effect = invoke
    response = await api.post(
        URL,
        json={
            "model": TITAN,
            "input": ["a", "b"],
            "input_type": "query",
            "dimensions": 256,
            "user": "never forward",
        },
    )
    response.raise_for_status()
    session.assert_called_once_with(profile_name="embedding-router")
    assert client.call_args.args == ("bedrock-runtime",)
    assert client.call_args.kwargs["region_name"] == "us-east-1"
    assert (
        client.call_args.kwargs["endpoint_url"] == "https://bedrock-runtime.us-east-1.amazonaws.com"
    )
    assert response.json()["usage"]["total_tokens"] == 7
    assert [r["embedding"][0] for r in response.json()["data"]] == [1, 0]
    local.assert_not_called()


@pytest.mark.parametrize(
    "extra",
    [
        {"model": "other"},
        {"model": TITAN, "dimensions": 768},
        {"model": QWEN, "dimensions": 31},
        {"model": QWEN, "instruction": "custom"},
        {"model": TITAN, "instruction": "custom", "input_type": "query"},
        {"dimensions": 769},
        {"input": []},
        {"input": ["a"] * 33},
        {"input": " "},
        {"model": TITAN, "endpoint": "elsewhere"},
    ],
)
async def test_reject_before_dispatch(router, extra):
    api, local, session = router
    response = await api.post(URL, json={"input": "sensitive", **extra})
    assert response.status_code == 422 and "sensitive" not in response.text
    local.assert_not_called()
    session.assert_not_called()


@pytest.mark.parametrize(
    "bad", [result(QWEN, 768), result(NOMIC, 768, 2), result(NOMIC, 10), httpx.Response(503)]
)
async def test_local_failure_never_falls_back(router, bad):
    api, local, session = router
    local.return_value = bad
    response = await api.post(URL, json={"input": "sensitive"})
    assert response.status_code == 503
    assert local.call_count == 1
    session.assert_not_called()


@pytest.mark.parametrize(
    "code,status", [("ValidationException", 422), ("AccessDeniedException", 503)]
)
async def test_titan_errors_redacted(router, caplog, code, status):
    api, local, session = router
    session.return_value.client.return_value.invoke_model.side_effect = ClientError(
        {"Error": {"Code": code, "Message": "sensitive"}}, "InvokeModel"
    )
    response = await api.post(URL, json={"model": TITAN, "input": "sensitive"})
    assert response.status_code == status
    local.assert_not_called()
    assert "sensitive" not in response.text + caplog.text + (await api.get("/metrics")).text


async def test_native_and_discovery(router):
    api, local, session = router
    models = (await api.get("/v1/models")).json()["data"]
    assert {m["id"]: m["dimensions"] for m in models} == DIMENSIONS
    assert (await api.get("/live")).is_success
    local.assert_not_called()
    for path in ["/info", "/health", "/embed", "/tokenize", "/decode"]:
        local.return_value = httpx.Response(200, content=b"[]")
        method = "GET" if path in ("/info", "/health") else "POST"
        response = await api.request(
            method, path, json={"model": TITAN}, headers={"Authorization": "secret"}
        )
        assert response.json() == []
        req = local.call_args.args[0]
        assert str(req.url) == TEI + path and "authorization" not in req.headers
    session.assert_not_called()
