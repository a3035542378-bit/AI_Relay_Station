"""Add the account-model hooks to the pinned Open WebUI wheel, before service restart."""
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def edit(path, before, after):
    original = path.read_text()
    if after in original:
        return
    if original.count(before) != 1:
        raise RuntimeError(f"Unexpected Open WebUI source in {path.name}")
    content = original.replace(before, after)
    if path.suffix == ".py":
        compile(content, str(path), "exec")
    backup = path.with_suffix(path.suffix + ".office-original")
    if not backup.exists():
        shutil.copy2(path, backup)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(content.encode())
        temp = Path(stream.name)
    temp.chmod(path.stat().st_mode)
    os.replace(temp, path)


def install_patch(root, filename):
    patch = Path(__file__).resolve().with_name(filename)
    command = ["git", "apply", "--whitespace=nowarn"]
    applied = subprocess.run([*command, "--reverse", "--check", patch], cwd=root,
                             stderr=subprocess.DEVNULL)
    if applied.returncode == 0:
        return
    subprocess.run([*command, "--check", patch], cwd=root, check=True)
    subprocess.run([*command, patch], cwd=root, check=True)


def install():
    if importlib.metadata.version("open-webui") != "0.13.5":
        raise RuntimeError("Verify personal-model integration before upgrading Open WebUI")
    root = Path(importlib.util.find_spec("open_webui").origin).parent
    install_patch(root, "fulltext.patch")
    install_patch(root, "attachments.patch")
    tools = root / "utils" / "tools.py"
    line = "    # Time utilities - available for date calculations"
    edit(tools, line, """    if (is_builtin_tool_enabled('files') and get_model_capability('file_upload')
            and await has_user_chat_permission('file_upload')):
        from workbook_export import create_excel_file
        builtin_functions.append(create_excel_file)

""" + line)
    line = "    # Knowledge base tools - conditional injection based on model knowledge"
    old_registration = """        from private_knowledge import create_private_knowledge
        builtin_functions.append(create_private_knowledge)"""
    registration = """        from private_knowledge import create_private_knowledge, save_knowledge_markdown
        builtin_functions.extend([create_private_knowledge, save_knowledge_markdown])"""
    if old_registration in tools.read_text():
        edit(tools, old_registration, registration)
    edit(tools, line, """    if is_builtin_tool_enabled('knowledge') and (
        user.get('role') == 'admin' or await has_permission(
            user.get('id', ''), 'workspace.knowledge', await Config.get('user.permissions')
        )
    ):
""" + registration + "\n\n" + line)
    retrieval = root / "routers" / "retrieval.py"
    query = """                file_result = await ASYNC_VECTOR_DB_CLIENT.query(
                    collection_name=file_collection_name, filter={'file_id': file.id}
                )"""
    edit(retrieval, query, """                file_result = None
                if not config['rag.bypass_embedding_and_retrieval']:
""" + "\n".join("    " + part for part in query.splitlines()))
    knowledge = root / "routers" / "knowledge.py"
    line = "        content = f'{name}\\n\\n{description}' if description else name"
    edit(knowledge, line, """        if await Config.get('rag.bypass_embedding_and_retrieval'):
            return False
""" + line)
    line = "    # Remove content from the vector database\n    await ASYNC_VECTOR_DB_CLIENT.delete(collection_name=knowledge.id, filter={'file_id': form_data.file_id})"
    edit(knowledge, line, """    # Remove content from the vector database
    if not await Config.get('rag.bypass_embedding_and_retrieval'):
        await ASYNC_VECTOR_DB_CLIENT.delete(collection_name=knowledge.id, filter={'file_id': form_data.file_id})""")
    base = root / "main.py"
    api = root / "routers" / "openai.py"
    line = "    models.extend(model for model in (await get_tether_models(user)).values() if model['id'] not in known)"
    edit(base, line, line + "\n    from personal import catalog\n    models.extend(await catalog(user))")
    line = "    return (await get_tether_models(user)).get(model_id)"
    edit(api, line, """    if model_id.startswith('personal:'):
        from personal import personal_model
        return await personal_model(user, model_id)
""" + line)
    line = """async def generate_chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):"""
    edit(api, line, line + """
    if str(form_data.get('model', '')).startswith('personal:'):
        from personal import complete
        return await complete(user, form_data)
""")


if __name__ == "__main__":
    install()
