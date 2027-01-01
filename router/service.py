"""Fixed embedding routes. Never forward an inbound URL, headers or arbitrary model ID."""

import asyncio
import base64
import json
import logging
import math
import struct
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Literal

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NOMIC = "nomic-ai/nomic-embed-text-v1.5"
QWEN = "qwen3-8b"
TITAN = "amazon.titan-embed-text-v2:0"
TEI = "http://127.0.0.1:15362"
LLAMA = "http://127.0.0.1:15363"
DEFAULT_TASK = "Given a search query, retrieve relevant passages that answer the query"
DIMENSIONS = {NOMIC: 768, QWEN: 4096, TITAN: 1024}
LATENCY = Histogram("embedding_seconds", "Time including queueing", ["model"])
TOKENS = Counter("embedding_tokens", "Input tokens processed", ["model"])
ERRORS = Counter("embedding_errors", "Failed inference requests", ["model"])
log = logging.getLogger("uvicorn.error")


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: Literal[NOMIC, QWEN, TITAN] = NOMIC
    input: str | list[str]
    input_type: Literal["query", "document"] | None = None
    instruction: str | None = Field(default=None, max_length=1024)
    dimensions: int | None = None
    encoding_format: Literal["float", "base64"] = "float"
    user: str | None = None

    @field_validator("model", mode="before")
    @classmethod
    def canonical_model(cls, value):
        # oig-cdo uses the short name accepted by the old TEI endpoint.
        return NOMIC if value == "nomic-embed-text" else value

    @property
    def texts(self):
        return [self.input] if isinstance(self.input, str) else self.input

    @model_validator(mode="after")
    def check_request(self):
        if not 1 <= len(self.texts) <= 32 or any(
            not t.strip() or len(t) > 50000 for t in self.texts
        ):
            raise ValueError("expected 1–32 nonempty strings of up to 50000 characters")
        if self.instruction is not None and (
            self.model != QWEN or self.input_type != "query" or not self.instruction.strip()
        ):
            raise ValueError("instruction requires a Qwen query")
        if self.dimensions is not None:
            if self.model == TITAN and self.dimensions not in (256, 512, 1024):
                raise ValueError("Titan dimensions must be 256, 512 or 1024")
            if not 1 <= self.dimensions <= DIMENSIONS[self.model]:
                raise ValueError("unsupported dimensions")
            if self.model == QWEN and self.dimensions < 32:
                raise ValueError("Qwen requires at least 32 dimensions")
        return self

    def formatted(self):
        # Omitting input_type preserves the original, unprefixed Nomic index.
        if self.model == NOMIC and self.input_type:
            return [f"search_{self.input_type}: {t}" for t in self.texts]
        if self.model == QWEN and self.input_type == "query":
            return [f"Instruct: {self.instruction or DEFAULT_TASK}\nQuery: {t}" for t in self.texts]
        return self.texts


class Titan:
    def __init__(self):
        self.client = None
        self.pool = ThreadPoolExecutor(max_workers=8)
        self.lock = asyncio.Lock()

    @staticmethod
    def connect():
        # Never use an ambient access key or the NAS node's instance role.
        return boto3.Session(profile_name="embedding-router").client(
            "bedrock-runtime",
            region_name="us-east-1",
            endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com",
            config=Config(connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 2}),
        )

    def invoke(self, text, size):
        result = self.client.invoke_model(
            modelId=TITAN,
            contentType="application/json",
            accept="application/json",
            body=json.dumps({"inputText": text, "dimensions": size, "normalize": True}),
        )
        body = json.loads(result["body"].read())
        return body["embedding"], body["inputTextTokenCount"]

    async def embed(self, texts, size):
        loop = asyncio.get_running_loop()
        async with self.lock:
            if self.client is None:
                self.client = await loop.run_in_executor(self.pool, self.connect)
        results = await asyncio.gather(
            *(loop.run_in_executor(self.pool, self.invoke, t, size) for t in texts)
        )
        return [v for v, _ in results], sum(n for _, n in results)


@asynccontextmanager
async def lifespan(app):
    app.state.titan = Titan()
    app.state.qwen = asyncio.Semaphore(1)
    async with httpx.AsyncClient(trust_env=False, timeout=120) as client:
        app.state.client = client
        yield
    app.state.titan.pool.shutdown(cancel_futures=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


@app.exception_handler(RequestValidationError)
async def bad_request(request, exc):
    # Pydantic's default response echoes the submitted text.
    err = exc.errors()[0]
    message = err["msg"] if err["type"] == "value_error" else "Invalid embedding request"
    return JSONResponse({"detail": message}, status_code=422)


async def local_embeddings(url, model, texts, dimensions):
    payload = {"model": model, "input": texts, "encoding_format": "float"}
    if model == NOMIC:
        payload["dimensions"] = dimensions
    response = await app.state.client.post(url + "/v1/embeddings", json=payload)
    if response.status_code in (400, 413, 422):
        raise HTTPException(422, "Local model rejected input")
    result = response.raise_for_status().json()
    rows = sorted(result["data"], key=lambda item: item["index"])
    if result["model"] != model or [r["index"] for r in rows] != list(range(len(texts))):
        raise ValueError("unexpected model or batch")
    return [r["embedding"] for r in rows], result["usage"]["prompt_tokens"]


async def infer(req, size):
    texts = req.formatted()
    if req.model == TITAN:
        return await app.state.titan.embed(texts, size)
    if req.model == NOMIC:
        return await local_embeddings(TEI, NOMIC, texts, size)
    # A llama.cpp slot has a shared token budget. Submit one input per slot.
    vectors = []
    tokens = 0
    for text in texts:
        async with app.state.qwen:
            batch, count = await local_embeddings(LLAMA, QWEN, [text], DIMENSIONS[QWEN])
        vector = batch[0]
        if len(vector) != DIMENSIONS[QWEN]:
            raise ValueError("unexpected Qwen vector")
        vector = vector[:size]
        norm = math.hypot(*vector)
        if not norm:
            raise ValueError("zero Qwen vector")
        vectors.append([v / norm for v in vector])
        tokens += count
    return vectors, tokens


@app.post("/embeddings")
@app.post("/v1/embeddings")
async def embeddings(req: EmbeddingRequest):
    size = req.dimensions or DIMENSIONS[req.model]
    try:
        with LATENCY.labels(req.model).time():
            vectors, tokens = await infer(req, size)
            data = []
            for i, vector in enumerate(vectors):
                if (
                    len(vector) != size
                    or not all(math.isfinite(n) for n in vector)
                    or not any(vector)
                ):
                    raise ValueError("invalid embedding")
                if req.encoding_format == "base64":
                    vector = base64.b64encode(struct.pack(f"<{size}f", *vector)).decode()
                data.append({"object": "embedding", "index": i, "embedding": vector})
            TOKENS.labels(req.model).inc(tokens)
            return {
                "object": "list",
                "data": data,
                "model": req.model,
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            }
    except (BotoCoreError, ClientError, httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        ERRORS.labels(req.model).inc()
        code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else type(exc).__name__
        log.warning("Embedding failed model=%s error=%s", req.model, code)
        if code == "ValidationException":
            raise HTTPException(422, "Titan rejected input") from None
        raise HTTPException(503, "Selected embedding service unavailable") from None


@app.get("/v1/models")
async def models():
    return {
        "object": "list",
        "data": [
            {
                "id": name,
                "object": "model",
                "dimensions": dim,
                "location": "bedrock/us-east-1" if name == TITAN else "local",
            }
            for name, dim in DIMENSIONS.items()
        ],
    }


@app.get("/live")
async def live():
    return {"status": "ok"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), headers={"content-type": CONTENT_TYPE_LATEST})


@app.get("/info")
@app.get("/health")
@app.post("/embed")
@app.post("/tokenize")
@app.post("/decode")
async def tei(request: Request):
    # Native TEI routes always terminate at Nomic, regardless of request content.
    try:
        result = await app.state.client.request(
            request.method,
            TEI + request.scope["path"],
            content=await request.body(),
            headers={"content-type": "application/json"},
            params=request.query_params,
        )
        return Response(
            result.content, result.status_code, media_type=result.headers.get("content-type")
        )
    except httpx.HTTPError:
        raise HTTPException(503, "Nomic unavailable") from None
