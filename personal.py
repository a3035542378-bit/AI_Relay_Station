"""Account-owned OpenAI-compatible chat models."""
import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import os
from contextlib import asynccontextmanager
from time import monotonic
from pathlib import Path
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import Column, MetaData, String, Table, delete, insert, select, update
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.background import BackgroundTask

from personal_errors import provider_error
from personal_protocol import prepare_request

log = logging.getLogger("office.personal")
OVERSEAS_API_HOSTS = frozenset({
    "api.openai.com", "generativelanguage.googleapis.com", "api.anthropic.com",
    "api.x.ai", "openrouter.ai", "api.groq.com", "api.mistral.ai",
})
metadata = MetaData()
models = Table(
    "personal_model", metadata,
    Column("id", String, primary_key=True), Column("owner", String, nullable=False, index=True),
    Column("name", String, nullable=False), Column("endpoint", String, nullable=False),
    Column("model", String, nullable=False), Column("credential", String, nullable=False),
)


class ConnectionInput(BaseModel):
    endpoint: str = Field(max_length=1024)
    key: SecretStr | None = Field(default=None, max_length=8192)

    @field_validator("endpoint")
    @classmethod
    def public_https(cls, value):
        try:
            url = httpx.URL(value.strip())
        except httpx.InvalidURL as error:
            raise ValueError("无效的服务地址") from error
        if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
                or url.host.endswith(".") or "@" in url.netloc.decode()):
            raise ValueError("请填写公网 HTTPS Base URL，不含账号、查询参数或片段")
        return str(url).rstrip("/")


class DiscoveryInput(ConnectionInput):
    connection_id: str | None = Field(default=None, max_length=100)


class Settings(ConnectionInput):
    name: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)

    @field_validator("name", "model")
    @classmethod
    def clean(cls, value):
        if not value.strip():
            raise ValueError("不能为空")
        return value.strip()


class Repository:
    def __init__(self, path):
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{path}", hide_parameters=True)
        self.lock = asyncio.Lock()
        self.ready = False

    async def initialize(self):
        if not self.ready:
            async with self.lock:
                if not self.ready:
                    async with self.engine.begin() as db:
                        await db.run_sync(metadata.create_all)
                    self.ready = True

    async def records(self, owner, model_id=None):
        await self.initialize()
        query = select(models).where(models.c.owner == owner)
        if model_id is not None:
            query = query.where(models.c.id == model_id)
        async with self.engine.connect() as db:
            return (await db.execute(query)).mappings().all()

    async def save(self, owner, model_id, settings):
        await self.initialize()
        values = settings.model_dump(exclude={"key"})
        password = settings.key.get_secret_value() if settings.key else ""
        if password:
            values["credential"] = cipher().encrypt(password.encode()).decode()
        async with self.engine.begin() as db:
            if model_id is None:
                if not password:
                    raise HTTPException(422, "首次添加需要填写 API Key")
                model_id = "personal:" + uuid4().hex
                await db.execute(insert(models).values(**values, owner=owner, id=model_id))
            else:
                condition = (models.c.owner == owner) & (models.c.id == model_id)
                if not password:
                    # 一条原子更新，避免旧密钥被带到另一个服务地址。
                    condition &= models.c.endpoint == settings.endpoint
                result = await db.execute(update(models).where(condition).values(**values))
                if not result.rowcount:
                    raise HTTPException(404, "未找到模型，或更换地址时需要重新输入密钥")
        return model_id

    async def remove(self, owner, model_id):
        await self.initialize()
        async with self.engine.begin() as db:
            result = await db.execute(delete(models).where(models.c.owner == owner, models.c.id == model_id))
            if not result.rowcount:
                raise HTTPException(404, "未找到模型")


def cipher():
    material = b"office-personal-models/v1:" + os.environ["WEBUI_SECRET_KEY"].encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(material).digest()))


repo = Repository(Path(os.environ.get("DATA_DIR", ".")) / "personal-models.sqlite3")


def public_record(row):
    return {key: row[key] for key in ("id", "name", "endpoint", "model")}


async def catalog(user, model_id=None):
    rows = await repo.records(user.id, model_id)
    return [{"id": row["id"], "name": row["name"], "owner_id": user.id,
             "object": "model", "owned_by": "openai", "tags": [{"name": "个人模型"}]}
            for row in rows]


async def personal_model(user, model_id):
    entries = await catalog(user, model_id)
    return entries[0] if entries else None


PRESET_HOSTS = OVERSEAS_API_HOSTS | {
    "api.deepseek.com", "api.moonshot.cn", "api.xiaomimimo.com",
    "open.bigmodel.cn", "dashscope.aliyuncs.com", "api.siliconflow.cn",
}
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class ProviderPools(httpx.AsyncBaseTransport):
    """Pool connections by TLS name as well as IP. Each request gets its own cookie jar."""

    def __init__(self):
        self.transports = {}
        self.answers = {}

    async def handle_async_request(self, request):
        name = request.extensions.get("sni_hostname")
        if name not in self.transports:
            self.transports[name] = httpx.AsyncHTTPTransport(
                trust_env=False, limits=httpx.Limits(max_connections=16, max_keepalive_connections=4,
                                                     keepalive_expiry=30)
            )
        return await self.transports[name].handle_async_request(request)

    async def shutdown(self):
        # Client.aclose() calls the base transport's no-op aclose after each request.
        await asyncio.gather(*(pool.aclose() for pool in self.transports.values()))


_pools = None


@asynccontextmanager
async def provider_lifespan():
    global _pools
    _pools = ProviderPools()
    try:
        yield
    finally:
        pools, _pools = _pools, None
        await pools.shutdown()


def provider_client(endpoint, timeout):
    shared = _pools if httpx.URL(endpoint).host in PRESET_HOSTS else None
    if shared is not None:
        return httpx.AsyncClient(timeout=timeout, trust_env=False, transport=shared)
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


async def public_addresses(client, host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if not valid_address(address):
            raise HTTPException(422, "模型服务地址必须是公网地址")
        return [str(address)]

    cache = _pools.answers if _pools and host in PRESET_HOSTS else None
    if cache is not None and host in cache:
        expires, addresses = cache[host]
        if expires > monotonic():
            return addresses
    resolver = "https://dns.google/resolve" if host in OVERSEAS_API_HOSTS else "https://223.5.5.5/resolve"
    for attempt in range(2):
        try:
            dns = await client.get(resolver, params={"name": host, "type": "A"}, timeout=5)
            break
        except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError):
            if attempt:
                raise
            log.warning("Retrying public DNS lookup after transport failure")
    dns.raise_for_status()
    records = [a for a in dns.json().get("Answer", []) if a.get("type") == 1]
    answers = [ipaddress.IPv4Address(a["data"]) for a in records]
    if not answers or not all(valid_address(ip) for ip in answers):
        raise HTTPException(422, "服务地址需要解析到公网 IPv4")
    addresses = list(dict.fromkeys(str(ip) for ip in answers))
    ttl = min(30, *(int(a.get("TTL") or 0) for a in records))
    if cache is not None and ttl > 0:
        cache[host] = (monotonic() + ttl, addresses)
    return addresses


async def public_target(client, endpoint):
    url = httpx.URL(endpoint)
    host = url.raw_host.decode()
    addresses = await public_addresses(client, host)
    return [url.copy_with(host=address) for address in addresses], url.netloc.decode(), host


async def send_pinned(client, urls, hostname, headers, payload=None):
    # Only retry failures before HTTP delivery. Never replay a partial completion.
    for attempt in range(2):
        url = urls[attempt % len(urls)]
        request = client.build_request("GET" if payload is None else "POST", url, json=payload,
                                       headers=headers, extensions={"sni_hostname": hostname})
        try:
            return await client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if attempt:
                if _pools:
                    _pools.answers.pop(hostname, None)
                raise
            log.warning("Retrying private model connection before request delivery")


async def read_limited(response, limit, message):
    content = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        if len(content) + len(chunk) > limit:
            raise HTTPException(502, message)
        content.extend(chunk)
    return json.loads(content)


async def stream_events(response):
    finished = False
    try:
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw == "[DONE]":
                    finished = True
                elif raw.startswith("{"):
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        event = {}
                    if event.get("type") in {"response.completed", "response.failed", "response.incomplete", "error"} or event.get("error"):
                        finished = True
                    if any(choice.get("finish_reason") for choice in event.get("choices") or []):
                        finished = True
            yield (line + "\n").encode()
    except httpx.HTTPError as exc:
        log.warning("Private model stream interrupted (%s)", type(exc).__name__)
    finally:
        await response.aclose()
    if not finished:
        error = {"error": {"message": "模型回复中断，已保留收到的部分，请继续提问。", "code": "stream_interrupted"}}
        yield b"\n"
        yield ("data: " + json.dumps(error, ensure_ascii=False) + "\n").encode()
        yield b"\n"


def valid_address(address):
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not getattr(address, "ipv4_mapped", None))


def provider_headers(hostname, key, *, listing=False):
    if hostname == "api.xiaomimimo.com":
        return {"api-key": key}
    if listing and hostname == "api.anthropic.com":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": "Bearer " + key}


class ProviderAdapter:
    async def list_models(self, endpoint, key):
        try:
            async with asyncio.timeout(15), provider_client(endpoint, 10) as client:
                urls, authority, hostname = await public_target(client, endpoint + "/models")
                headers = provider_headers(hostname, key, listing=True)
                headers.update({"Host": authority, "Accept": "application/json", "Accept-Encoding": "identity"})
                response = await send_pinned(client, urls, hostname, headers)
                try:
                    if not response.is_success:
                        raise await provider_error(response)
                    payload = await read_limited(response, 4 * 1024 * 1024, "服务商模型列表过大")
                finally:
                    await response.aclose()
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise ValueError("model list format")
            ids = {row["id"].strip() for row in rows if isinstance(row, dict)
                   and isinstance(row.get("id"), str) and 0 < len(row["id"].strip()) <= 200}
            return sorted(ids)
        except (httpx.HTTPError, ValueError, TimeoutError, RecursionError) as error:
            log.warning("Model discovery failed (%s)", type(error).__name__)
            raise HTTPException(502, "服务商未返回可读取的模型列表") from error

    async def complete(self, row, body):
        client = provider_client(row["endpoint"], httpx.Timeout(180, connect=15))
        response = None
        streaming = False
        stage = "resolve"
        try:
            route, payload = prepare_request(row["endpoint"], row["model"], body)
            urls, authority, hostname = await public_target(client, row["endpoint"] + route)
            key = cipher().decrypt(row["credential"].encode()).decode()
            headers = {"Host": authority, **provider_headers(hostname, key), "Accept-Encoding": "identity"}
            stage = "send"
            response = await send_pinned(client, urls, hostname, headers, payload)
            if not response.is_success:
                log.warning("Private model returned status %d", response.status_code)
                raise await provider_error(response)
            if body.get("stream"):
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise HTTPException(502, "模型服务未返回聊天事件流")
                async def close_stream():
                    try:
                        await response.aclose()
                    finally:
                        await client.aclose()

                async def events():
                    try:
                        async for line in stream_events(response):
                            yield line
                    finally:
                        await close_stream()
                event_lines = events()
                if route == "/responses" and not body.get("metadata"):
                    # 直接访问兼容 API 的客户端需要聊天分块。网页聊天由 WebUI 中间件处理。
                    from open_webui.utils.response import convert_responses_stream_to_chat_completions
                    event_lines = convert_responses_stream_to_chat_completions(event_lines)
                streaming = True
                return StreamingResponse(event_lines, media_type="text/event-stream",
                                         background=BackgroundTask(close_stream))
            stage = "read"
            result = await read_limited(response, MAX_RESPONSE_BYTES, "模型回复超过 16 MiB，请缩短输出。")
            if route == "/responses":
                from open_webui.routers.openai import convert_responses_result
                return convert_responses_result(result)
            return result
        except httpx.HTTPError as exc:
            log.warning("Private model transport failed at %s (%s)", stage, type(exc).__name__)
            if stage == "resolve":
                detail = "无法完成服务地址的公网 DNS 查询，请稍后重试。"
            elif isinstance(exc, httpx.RemoteProtocolError):
                detail = "上游连接意外关闭，未收到完整回复，请稍后重试。"
            elif isinstance(exc, httpx.TimeoutException):
                detail = "等待个人模型服务超时，请稍后重试。"
            else:
                detail = "个人模型网络连接失败，请稍后重试。"
            raise HTTPException(502, detail) from exc
        except ValueError as exc:
            log.warning("Invalid private model data at %s (%s)", stage, type(exc).__name__)
            raise HTTPException(502, "个人模型请求或响应数据格式有误。") from exc
        finally:
            if not streaming:
                if response is not None:
                    await response.aclose()
                await client.aclose()


async def complete(user, body):
    rows = await repo.records(user.id, body["model"])
    if not rows:
        raise HTTPException(404, "未找到个人模型")
    return await ProviderAdapter().complete(rows[0], body)


async def discover_models(user, form):
    key = form.key.get_secret_value() if form.key else ""
    if not key:
        if not form.connection_id:
            raise HTTPException(422, "请先输入此服务商的 API Key")
        rows = await repo.records(user.id, form.connection_id)
        if not rows or rows[0]["endpoint"] != form.endpoint:
            raise HTTPException(404, "未找到此账号下地址匹配的连接")
        key = cipher().decrypt(rows[0]["credential"].encode()).decode()
    return await ProviderAdapter().list_models(form.endpoint, key)


def personal_router(verified_user):
    router = APIRouter()

    @router.get("/personal-models", include_in_schema=False)
    async def page():
        return RedirectResponse("/?settings=connections", status_code=307)

    @router.get("/api/office/personal-models")
    async def list_models(user=Depends(verified_user)):
        return [public_record(row) for row in await repo.records(user.id)]

    @router.post("/api/office/personal-models/discover")
    async def discover(form: DiscoveryInput, user=Depends(verified_user)):
        return {"models": await discover_models(user, form)}

    @router.post("/api/office/personal-models")
    async def add(settings: Settings, user=Depends(verified_user)):
        return {"id": await repo.save(user.id, None, settings)}

    @router.put("/api/office/personal-models/{model_id}")
    async def edit(model_id: str, settings: Settings, user=Depends(verified_user)):
        return {"id": await repo.save(user.id, model_id, settings)}

    @router.delete("/api/office/personal-models/{model_id}")
    async def remove(model_id: str, user=Depends(verified_user)):
        await repo.remove(user.id, model_id)
        return {"deleted": True}

    return router
