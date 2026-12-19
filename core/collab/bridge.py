"""AngelMemory 侧的协作桥接层。

把「要不要委托、委托给谁、委托失败怎么降级」收在这一处，
工具类、注入钩子与睡眠流程只管调用，不各自去读契约文件。

跨插件交互只走 `collab/memory_collab.py` 暴露的注册表：
不读其它插件的内部文件，也不碰它们的未公开变量。
权威记忆层没接上时，本插件的行为与协作改造前完全一致。
"""

from __future__ import annotations

import inspect
from typing import Any, Optional

from ...collab.memory_collab import (
    OWNER_ANGEL_MEMORY,
    MemoryFragment,
    claim_memory_injection,
    collab_enabled,
    get_collab,
)

#: 委托写入 / 检索时在 source 与 metadata 里留下的来源标识
SOURCE_TAG = "angel_memory"

#: 绑定进来的 PluginContext：配置从这里现读，WebUI 保存后即时生效
_PLUGIN_CONTEXT: Any = None


# --------------------------------------------------------------------------
# 配置读取
# --------------------------------------------------------------------------


def attach_plugin_context(plugin_context: Any) -> None:
    """绑定 PluginContext。插件启动时调用一次即可。"""
    global _PLUGIN_CONTEXT
    _PLUGIN_CONTEXT = plugin_context


def _full_config() -> dict:
    """取插件完整配置；没绑定上下文时返回空字典。"""
    ctx = _PLUGIN_CONTEXT
    if ctx is None:
        return {}
    try:
        config = ctx.get_all_config()
    except Exception:
        return {}
    return config if isinstance(config, dict) else {}


def get_collab_config() -> dict:
    """取 collab 配置段；没有这一段时返回空字典。"""
    config = _full_config().get("collab")
    return config if isinstance(config, dict) else {}


def is_collab_enabled() -> bool:
    """协作总开关。没配置时默认开启——没有权威源时行为不变。"""
    return bool(collab_enabled(_full_config()))


def _collab_flag(key: str, default: bool = True) -> bool:
    """读一个协作开关；总开关关掉时一律为 False。"""
    if not is_collab_enabled():
        return False
    value = get_collab_config().get(key, default)
    if isinstance(value, bool):
        return value
    return default


# --------------------------------------------------------------------------
# 权威记忆层
# --------------------------------------------------------------------------


def get_memory_service() -> Any:
    """取权威记忆服务；没有登记返回 None。"""
    try:
        return get_collab().get_memory_service()
    except Exception:
        return None


def has_memory_service() -> bool:
    """是否已经接上权威记忆层。"""
    try:
        return bool(get_collab().has_memory_service())
    except Exception:
        return False


def should_delegate_write() -> bool:
    """angel_remember 是否写入权威记忆层。

    没有权威源时返回 False——没有委托对象时谈委托没有意义，
    调用方直接走本地写入路径。
    """
    return _collab_flag("delegate_write") and has_memory_service()


def should_delegate_recall() -> bool:
    """angel_recall 是否检索权威记忆层。"""
    return _collab_flag("delegate_recall") and has_memory_service()


def should_skip_memory_injection() -> bool:
    """有权威记忆源时，是否跳过本插件的记忆段落。

    笔记段落与状态条不属于记忆段落，不受这个开关影响。
    """
    return _collab_flag("skip_memory_injection") and has_memory_service()


def resolve_memory_paragraph_permission(request: Any) -> tuple[bool, str]:
    """判断本轮本插件能不能注入记忆段落。返回 (允许, 原因)。

    规则见 ADR-0001 第 4.2 节：

    - 有权威记忆源时，记忆段落归它注入，本插件不重复注入；
    - 没有权威源时靠请求级 claim 兜底，本轮已有别人注入过就不再注入。
    """
    if should_skip_memory_injection():
        return False, "权威记忆层已接管记忆段落"
    try:
        claimed = bool(claim_memory_injection(request, OWNER_ANGEL_MEMORY))
    except Exception:
        claimed = True
    if not claimed:
        return False, "本轮已有其它插件注入记忆段落"
    return True, ""


# --------------------------------------------------------------------------
# 委托写入 / 委托检索
# --------------------------------------------------------------------------


def _scope_and_persona(memory_scope: str) -> tuple[str, str]:
    """把本插件的 memory_scope 映射到权威记忆层的 scope / persona_id。

    本插件的 scope 本身就是「人格键或会话键」，公共池固定叫 public；
    权威记忆层把人格单列在 persona_id 上，这里按同一语义拆开。
    """
    scope = str(memory_scope or "").strip()
    if not scope or scope == "public":
        return "public", ""
    return scope, scope


def _supported_kwargs(func: Any, candidates: dict) -> dict:
    """按服务实现的真实签名裁剪关键字参数。

    服务实现可能比契约窄（例如不收 event）。这里按签名裁剪，
    免得因为参数对不上而抛异常，也免得重复调用造成重复写入。
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return dict(candidates)
    parameters = signature.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return dict(candidates)
    allowed = {
        name
        for name, p in parameters.items()
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    return {key: value for key, value in candidates.items() if key in allowed}


async def delegated_remember(
    event: Any,
    content: str,
    memory_type: str = "knowledge",
    reasoning: str = "",
    tags: list | None = None,
    memory_scope: str = "public",
) -> Optional[str]:
    """把一条记忆写入权威记忆层。

    成功返回写入得到的 id；服务不可用、调用失败或没拿到 id 时返回 None，
    由调用方降级到本地实现。
    """
    service = get_memory_service()
    if service is None:
        return None
    text = str(content or "").strip()
    if not text:
        return None

    scope, persona_id = _scope_and_persona(memory_scope)
    metadata = {
        "judgment": text,
        "memory_type": str(memory_type or "knowledge"),
        "reasoning": str(reasoning or ""),
        "tags": [str(tag) for tag in (tags or [])],
        "memory_scope": scope,
        "source_plugin": SOURCE_TAG,
    }
    write = getattr(service, "write", None)
    if not callable(write):
        return None
    kwargs = _supported_kwargs(
        write,
        {
            "content": text,
            "scope": scope,
            "persona_id": persona_id,
            "source": SOURCE_TAG,
            "metadata": metadata,
            "event": event,
        },
    )
    if "content" not in kwargs:
        return None
    try:
        memory_id = await write(**kwargs)
    except Exception:
        return None
    return str(memory_id or "").strip() or None


def _int_stats(stats: Any) -> dict[str, int]:
    """把服务返回的统计整理成整数字典，非整数的项直接丢掉。"""
    output: dict[str, int] = {}
    for key, value in dict(stats or {}).items():
        try:
            output[str(key)] = int(value)
        except (TypeError, ValueError):
            continue
    return output


async def delegated_consolidate(event: Any = None) -> Optional[dict[str, int]]:
    """让权威记忆层做「衰减 + 整理」。

    返回服务给出的统计；服务不可用、协作关闭或调用失败时返回 None，
    由调用方继续走本地的衰减路径。
    """
    service = get_memory_service()
    if service is None or not is_collab_enabled():
        return None
    consolidate = getattr(service, "consolidate", None)
    if not callable(consolidate):
        return None
    kwargs = _supported_kwargs(consolidate, {"event": event})
    try:
        stats = await consolidate(**kwargs)
    except Exception:
        return None
    return _int_stats(stats)


def _normalize_fragments(fragments: Any, scope: str = "", persona_id: str = "") -> list[MemoryFragment]:
    """把服务返回的记忆片段统一成 MemoryFragment。"""
    output: list[MemoryFragment] = []
    for fragment in fragments or []:
        if isinstance(fragment, MemoryFragment):
            output.append(fragment)
        elif isinstance(fragment, dict):
            data = dict(fragment)
            if not data.get("content") and data.get("judgment"):
                data["content"] = data.get("judgment")
            if not data.get("score") and data.get("final_score") is not None:
                data["score"] = data.get("final_score")
            output.append(MemoryFragment.from_dict(data))
        else:
            output.append(
                MemoryFragment(
                    id=str(getattr(fragment, "doc_id", "") or getattr(fragment, "id", "") or ""),
                    content=str(getattr(fragment, "content", "") or getattr(fragment, "judgment", "") or ""),
                    score=float(getattr(fragment, "final_score", 0.0) or getattr(fragment, "score", 0.0) or 0.0),
                    scope=scope,
                    persona_id=persona_id,
                    source=SOURCE_TAG,
                    metadata=dict(getattr(fragment, "metadata", None) or {}),
                )
            )
    return output


async def delegated_recall(
    event: Any,
    query: str,
    limit: int = 5,
    memory_scope: str = "public",
) -> Optional[list[MemoryFragment]]:
    """在权威记忆层里检索记忆。

    返回 MemoryFragment 列表；服务不可用或调用失败时返回 None，
    由调用方降级到本地检索。
    """
    service = get_memory_service()
    if service is None:
        return None
    text = str(query or "").strip()
    if not text:
        return None

    scope, persona_id = _scope_and_persona(memory_scope)
    recall = getattr(service, "recall", None)
    if not callable(recall):
        return None
    kwargs = _supported_kwargs(
        recall,
        {
            "query": text,
            "scope": scope,
            "persona_id": persona_id,
            "k": int(limit or 5),
            "event": event,
        },
    )
    if "query" not in kwargs:
        return None
    try:
        fragments = await recall(**kwargs)
    except Exception:
        return None
    return _normalize_fragments(fragments, scope=scope, persona_id=persona_id)
