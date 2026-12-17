"""Create and populate account-owned private knowledge bases from chat."""
import asyncio
from hashlib import sha256
from io import BytesIO
import logging
from weakref import WeakValueDictionary

from fastapi import HTTPException, Request, UploadFile
from starlette.datastructures import Headers

log = logging.getLogger("office.knowledge")
_write_locks = WeakValueDictionary()
MARKDOWN_MAX_BYTES = 2 * 1024 * 1024


def markdown_error(content, *, optional=False):
    if not optional and not content.strip():
        return "请提供非空 Markdown 正文。"
    if len(content) > MARKDOWN_MAX_BYTES or len(content.encode("utf-8")) > MARKDOWN_MAX_BYTES:
        return "单次 Markdown 写入上限为 2 MiB（UTF-8），更大的文档请作为文件上传。"
    return None


async def _store_markdown(request, user, knowledge_id, content):
    import ftfy
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db
    from open_webui.models.files import File, Files
    from open_webui.models.knowledge import Knowledges
    from open_webui.routers.files import upload_file_handler
    from open_webui.routers.knowledge import KnowledgeFileIdForm, add_file_to_knowledge_by_id

    raw = content.encode("utf-8")
    # Match Open WebUI Loader.load after the extractor strips outer whitespace.
    text = await asyncio.to_thread(
        ftfy.fix_text, content.strip(), unescape_html=False, fix_character_width=False, uncurl_quotes=False
    )
    digest = sha256(raw).hexdigest()
    # Match both the original bytes' checksum and extracted text before reusing a prior upload.
    stmt = select(File.id).where(
        File.user_id == user.id,
        File.meta["data"]["knowledge_id"].as_string() == knowledge_id,
        File.meta["file_hash"].as_string() == digest,
        File.data["content"].as_string().in_([text, content.strip(), content]),
    ).order_by(File.created_at.desc()).limit(1)
    async with get_async_db() as db:
        file_id = await db.scalar(stmt)
    if file_id:
        if not await Knowledges.has_file(knowledge_id, file_id):
            async with get_async_db() as db:
                await add_file_to_knowledge_by_id(
                    request, knowledge_id, KnowledgeFileIdForm(file_id=file_id), user=user, db=db
                )
    else:
        upload = UploadFile(BytesIO(raw), size=len(raw), filename="对话内容.md",
                            headers=Headers({"content-type": "text/markdown"}))
        try:
            result = await upload_file_handler(request, upload, metadata={"knowledge_id": knowledge_id},
                                               process=True, process_in_background=False, user=user)
            file_id = result["id"]
        finally:
            await upload.close()

    file = await Files.get_file_by_id_and_user_id(file_id, user.id)
    data = (file.data or {}) if file else {}
    if (data.get("status") != "completed" or (data.get("content") or "").strip() not in (text, content.strip())
            or not await Knowledges.has_file(knowledge_id, file_id)):
        raise ValueError("Markdown readback failed")
    return {"file_id": file_id, "filename": file.filename, "content_saved": True}


async def save_knowledge_markdown(knowledge_id: str, content: str,
                                  __request__: Request = None, __user__: dict = None) -> dict:
    """Save Markdown as a document in the user's existing private knowledge base. Use this for requests to add content to an existing base. Return the link and only report success when content_saved is true.

    :param knowledge_id: Exact existing knowledge base ID, supplied by the user or found with search_knowledge_bases.
    :param content: Full Markdown document to store (up to 2 MiB in UTF-8).
    """
    from open_webui.models.config import Config
    from open_webui.models.knowledge import Knowledges
    from open_webui.models.users import UserModel
    from open_webui.utils.access_control import has_permission

    if error := markdown_error(content):
        return {"content_saved": False, "error": error}
    user = UserModel(**__user__)
    if user.role != "admin" and not await has_permission(
        user.id, "workspace.knowledge", await Config.get("user.permissions")
    ):
        return {"content_saved": False, "error": "当前账号没有知识库工作区权限。"}
    lock = _write_locks.setdefault(knowledge_id, asyncio.Lock())
    async with lock:
        knowledge = await Knowledges.get_knowledge_by_id(knowledge_id)
        if (not knowledge or knowledge.user_id != user.id or knowledge.access_grants
                or (knowledge.meta or {}).get("source") == "external"):
            return {"content_saved": False, "error": "找不到当前账号可写入的私有知识库。"}
        result = {"knowledge_id": knowledge.id, "name": knowledge.name, "url": f"/workspace/knowledge/{knowledge.id}"}
        try:
            result.update(await _store_markdown(__request__, user, knowledge_id, content))
        except Exception as exc:
            log.warning("Knowledge Markdown write failed (%s)", type(exc).__name__)
            result.update(content_saved=False, error="未确认文档入库，请检查文件处理状态。")
            if isinstance(exc, HTTPException) and exc.status_code == 413:
                result["error"] = "文档超出知识库容量限制。"
        return result


async def create_private_knowledge(name: str, description: str = "", content: str = "",
                                   __request__: Request = None, __user__: dict = None) -> dict:
    """Create a new private knowledge base when explicitly requested. For an existing base use save_knowledge_markdown. Return the supplied link.

    :param name: Name requested for the new private knowledge base.
    :param description: Brief description of its purpose.
    :param content: Optional initial Markdown document (up to 2 MiB in UTF-8).
    """
    from open_webui.models.knowledge import KnowledgeForm
    from open_webui.models.users import UserModel
    from open_webui.routers.knowledge import create_new_knowledge

    name = name.strip()
    if not name:
        return {"error": "请提供知识库名称。"}
    if error := markdown_error(content, optional=True):
        return {"error": error, "content_saved": False}
    user = UserModel(**__user__)
    form = KnowledgeForm(name=name, description=description, access_grants=[])
    knowledge = await create_new_knowledge(__request__, form, user=user)
    result = {"knowledge_id": knowledge.id, "name": name, "url": f"/workspace/knowledge/{knowledge.id}"}
    if content.strip():
        result.update(await save_knowledge_markdown(knowledge.id, content, __request__, __user__))
        if not result["content_saved"]:
            result["message"] = "知识库已创建，请在此库中重试保存正文。"
    return result
