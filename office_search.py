"""Local retrieval for the pinned WebUI's full-text installation."""
import asyncio
import heapq
import re

CHUNK_SIZE = 2400
OVERLAP = 192
CONTEXT_LIMIT = 48000


def query_terms(query):
    phrase = (query or "").strip().casefold()[:256]
    terms = list(dict.fromkeys(re.findall(r"[\u3400-\u9fff]+|[a-z0-9_.-]+", phrase)))
    for term in terms.copy():
        if len(term) > 3 and "\u3400" <= term[0] <= "\u9fff":
            terms.extend(term[i:i + 2] for i in range(len(term) - 1))
    return phrase, list(dict.fromkeys(terms))[:32]


def score_text(text, terms):
    phrase, words = terms
    lower = text.casefold()
    return (1000 if phrase and phrase in lower else 0) + sum(
        min(len(word), 16) for word in words if word in lower
    )


def passages(text, query, limit, *, preview=False):
    """Return scored excerpts and character offsets for follow-up view_file calls."""
    if not text:
        return []
    terms = query_terms(query)
    def candidates():
        for start in range(0, len(text), CHUNK_SIZE - OVERLAP):
            part = text[start:start + CHUNK_SIZE]
            score = score_text(part, terms)
            if score or not start and preview:
                yield score, start, part
            if start + CHUNK_SIZE >= len(text):
                break

    return heapq.nlargest(limit, candidates(), key=lambda item: item[0])


def search_files(files, query, count, *, preview=False):
    limit = max(1, min(count, 10))
    results = []
    for file in files:
        text = (file.data or {}).get("content") or ""
        for score, offset, part in passages(text, query, limit, preview=preview):
            results.append((score, {
                "file_id": file.id, "source": file.filename, "content": part,
                "offset": offset, "total_chars": len(text), "partial": len(part) < len(text),
                "match": "keyword" if score else "preview",
            }))
    return heapq.nlargest(limit, results, key=lambda item: item[0])


async def search_collections(collection_names, query, count):
    """Only expand collections already authorized by query_knowledge_files."""
    from sqlalchemy import select
    from open_webui.internal.db import get_async_db
    from open_webui.models.knowledge import KnowledgeFile
    from open_webui.models.files import Files

    limit = max(1, min(count, 10))
    kb_ids = [name for name in collection_names if not name.startswith("file-")]
    ids = {name[5:] for name in collection_names if name.startswith("file-")}
    if kb_ids:
        async with get_async_db() as db:
            ids.update(await db.scalars(select(KnowledgeFile.file_id).where(
                KnowledgeFile.knowledge_id.in_(kb_ids)
            )))
    best = []
    for file_id in sorted(ids):
        file = await Files.get_file_by_id(file_id)
        if file:
            best.extend(await asyncio.to_thread(search_files, [file], query, limit))
            best = heapq.nlargest(limit, best, key=lambda item: item[0])
    return [item for _, item in best]


def limit_sources(sources, query):
    """Keep short attachments intact. Label excerpts in legacy full-context prompts."""
    docs = [(source, i, doc) for source in sources or []
            for i, doc in enumerate(source.get("document") or []) if isinstance(doc, str)]
    if not docs or sum(len(doc) for _, _, doc in docs) <= CONTEXT_LIMIT:
        return sources
    budget = CONTEXT_LIMIT // len(docs)
    for source, i, text in docs:
        if len(text) <= budget:
            continue
        # Reserve room for headings so the last match is not sliced off by the budget.
        hits = passages(text, query, max(1, (budget - 40) // (CHUNK_SIZE + 32)), preview=True)
        snippets = [f"[字符偏移 {start}] {part}" for _, start, part in sorted(hits, key=lambda hit: hit[1])]
        source["document"][i] = ("[仅为长文档节选，不能据此声称已核对全文]\n" + "\n".join(snippets))[:budget]
    return sources
