"""四插件记忆/情感协作契约（memory-collab 1.0，ADR-0001）。

本文件在 LivingMemory / AngelMemory / AngelHeart / EmotionAI Pro 四个插件中
保持**逐字节一致**。四个插件各自持有一份副本，通过固定 sys.modules 键把
进程内收敛到同一个 MemoryCollab 单例。

这样做的理由：

- 不依赖 AstrBot 内部 API（star_map / get_registered_star），也不会读取
  另一个插件的内部文件或未公开变量；
- 任一插件缺失时，其余插件自动退回到各自原有的单插件行为（软依赖）；
- 契约可以被单独导入做离线测试，不需要 astrbot 运行时。

数据传递分两条通道：

- **拉取（pull）**：决策发生在 on_llm_request 之前时（例如 AngelHeart 判断
  要不要接话），消费者通过注册表主动调用记忆服务 / 情感提供者。
- **推送（push）**：同一轮请求内，发布方通过 AstrMessageEvent.set_extra 与
  ProviderRequest 自定义属性把上下文交给下游钩子。

版权：MIT。与四个上游仓库的许可证兼容。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Optional

# --------------------------------------------------------------------------
# 契约常量
# --------------------------------------------------------------------------

CONTRACT_VERSION = "1.0"

#: 进程内单例在 sys.modules 中的键。四个插件的副本都用这个键。
REGISTRY_MODULE_KEY = "astrbot_memory_collab_v1"

#: 事件级共享总线键（AstrMessageEvent.set_extra / get_extra）
EVENT_MEMORY_KEY = "astrbot.collab.memory"
EVENT_EMOTION_KEY = "astrbot.collab.emotion"

#: 请求级标记（ProviderRequest 自定义属性）。
#: 与 AngelMemory 既有的 _angel_memory_injected 同一模式，只是换了命名空间。
REQ_MEMORY_INJECTED_ATTR = "_collab_memory_injected"
REQ_MEMORY_OWNER_ATTR = "_collab_memory_owner"
REQ_EMOTION_INJECTED_ATTR = "_collab_emotion_injected"

#: 注入仲裁的插件标识
OWNER_LIVING_MEMORY = "livingmemory"
OWNER_ANGEL_MEMORY = "angel_memory"
OWNER_EMOTIONAI_PRO = "emotionai_pro"
OWNER_ANGEL_HEART = "angel_heart"

#: 注入所有者的优先级：数值小 = 优先获得记忆段落的注入权。
INJECTION_OWNER_RANK = {
    OWNER_LIVING_MEMORY: 0,
    OWNER_ANGEL_MEMORY: 1,
    OWNER_EMOTIONAI_PRO: 2,
}


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------


@dataclass
class MemoryFragment:
    """一条可被注入上下文的记忆片段。"""

    id: str = ""
    content: str = ""
    score: float = 0.0
    scope: str = ""
    persona_id: str = ""
    source: str = ""
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "score": self.score,
            "scope": self.scope,
            "persona_id": self.persona_id,
            "source": self.source,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MemoryFragment":
        data = data or {}
        return cls(
            id=str(data.get("id", "") or ""),
            content=str(data.get("content", "") or ""),
            score=float(data.get("score", 0.0) or 0.0),
            scope=str(data.get("scope", "") or ""),
            persona_id=str(data.get("persona_id", "") or ""),
            source=str(data.get("source", "") or ""),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class MemoryContext:
    """本轮可用的记忆上下文。

    injection_text 是已经渲染好的自然语言记忆段落。injected 为真表示本轮
    请求里已经有插件把这段文字放进 ProviderRequest，其它插件不应重复追加。
    """

    contract_version: str = CONTRACT_VERSION
    provider: str = ""
    fragments: list = field(default_factory=list)
    injection_text: str = ""
    injected: bool = False
    scope: str = ""
    persona_id: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "contract_version": self.contract_version,
            "provider": self.provider,
            "fragments": [
                f.to_dict() if isinstance(f, MemoryFragment) else dict(f)
                for f in self.fragments
            ],
            "injection_text": self.injection_text,
            "injected": self.injected,
            "scope": self.scope,
            "persona_id": self.persona_id,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "MemoryContext":
        data = data or {}
        return cls(
            contract_version=str(
                data.get("contract_version", CONTRACT_VERSION) or CONTRACT_VERSION
            ),
            provider=str(data.get("provider", "") or ""),
            fragments=[
                MemoryFragment.from_dict(f)
                for f in (data.get("fragments") or [])
                if isinstance(f, dict)
            ],
            injection_text=str(data.get("injection_text", "") or ""),
            injected=bool(data.get("injected", False)),
            scope=str(data.get("scope", "") or ""),
            persona_id=str(data.get("persona_id", "") or ""),
            note=str(data.get("note", "") or ""),
        )

    def digest(self, max_items: int = 3, max_chars: int = 240) -> str:
        """给决策层用的紧凑摘要：只给要点，不给完整记忆段落。

        决策层（如 AngelHeart 判断要不要接话）需要知道当前有没有可用的记忆，
        但不应该把整段记忆原文塞进决策提示词——那会让记忆在上下文里出现两次。
        """
        if not self.fragments:
            return ""
        lines = []
        for frag in self.fragments[:max_items]:
            content = getattr(frag, "content", "") or ""
            content = " ".join(str(content).split())
            if not content:
                continue
            if len(content) > max_chars:
                content = content[: max_chars - 1] + "..."
            lines.append("- " + content)
        if not lines:
            return ""
        return "\n".join(lines)


@dataclass
class EmotionContext:
    """情感状态上下文。

    EmotionAI Pro 是唯一持有者。其余插件只读，不回写。
    recall_limit / write_threshold_delta / per_user_limit 是**建议值**：
    记忆层可以选择采纳，也可以忽略；情感插件自身不再直接改动记忆记录。
    """

    contract_version: str = CONTRACT_VERSION
    available: bool = False
    favor: int = 0
    intimacy: int = 0
    stage: str = ""
    mood: str = ""
    mood_valence: int = 0
    bias: str = "neutral"
    recall_limit: int = 0
    write_threshold_delta: int = 0
    per_user_limit: int = 0
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "contract_version": self.contract_version,
            "available": self.available,
            "favor": self.favor,
            "intimacy": self.intimacy,
            "stage": self.stage,
            "mood": self.mood,
            "mood_valence": self.mood_valence,
            "bias": self.bias,
            "recall_limit": self.recall_limit,
            "write_threshold_delta": self.write_threshold_delta,
            "per_user_limit": self.per_user_limit,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "EmotionContext":
        data = data or {}
        return cls(
            contract_version=str(
                data.get("contract_version", CONTRACT_VERSION) or CONTRACT_VERSION
            ),
            available=bool(data.get("available", False)),
            favor=int(data.get("favor", 0) or 0),
            intimacy=int(data.get("intimacy", 0) or 0),
            stage=str(data.get("stage", "") or ""),
            mood=str(data.get("mood", "") or ""),
            mood_valence=int(data.get("mood_valence", 0) or 0),
            bias=str(data.get("bias", "neutral") or "neutral"),
            recall_limit=int(data.get("recall_limit", 0) or 0),
            write_threshold_delta=int(data.get("write_threshold_delta", 0) or 0),
            per_user_limit=int(data.get("per_user_limit", 0) or 0),
            note=str(data.get("note", "") or ""),
        )

    def digest(self, max_chars: int = 200) -> str:
        """给决策层用的紧凑摘要。"""
        if not self.available:
            return ""
        bits = []
        if self.stage:
            bits.append("关系阶段=" + self.stage)
        bits.append("好感=" + str(self.favor))
        bits.append("亲密=" + str(self.intimacy))
        if self.mood:
            bits.append("心情=" + self.mood)
        text = "；".join(bits)
        if len(text) > max_chars:
            text = text[: max_chars - 1] + "..."
        return text


# --------------------------------------------------------------------------
# 事件级 / 请求级读写助手
# --------------------------------------------------------------------------


def _event_extra(event: Any, key: str) -> Any:
    getter = getattr(event, "get_extra", None)
    if not callable(getter):
        return None
    try:
        return getter(key, None)
    except TypeError:
        try:
            return getter(key)
        except Exception:
            return None
    except Exception:
        return None


def publish_memory_context(event: Any, ctx: MemoryContext) -> None:
    """把记忆上下文写进事件总线。下游钩子与工具都能读到。"""
    setter = getattr(event, "set_extra", None)
    if not callable(setter):
        return
    try:
        setter(EVENT_MEMORY_KEY, ctx)
    except Exception:
        pass


def read_memory_context(event: Any) -> Optional[MemoryContext]:
    """从事件总线读记忆上下文。拿不到返回 None。"""
    raw = _event_extra(event, EVENT_MEMORY_KEY)
    if raw is None:
        return None
    if isinstance(raw, MemoryContext):
        return raw
    if isinstance(raw, dict):
        return MemoryContext.from_dict(raw)
    return None


def publish_emotion_context(event: Any, ctx: EmotionContext) -> None:
    """把情感上下文写进事件总线。"""
    setter = getattr(event, "set_extra", None)
    if not callable(setter):
        return
    try:
        setter(EVENT_EMOTION_KEY, ctx)
    except Exception:
        pass


def read_emotion_context(event: Any) -> Optional[EmotionContext]:
    """从事件总线读情感上下文。拿不到返回 None。"""
    raw = _event_extra(event, EVENT_EMOTION_KEY)
    if raw is None:
        return None
    if isinstance(raw, EmotionContext):
        return raw
    if isinstance(raw, dict):
        return EmotionContext.from_dict(raw)
    return None


# --------------------------------------------------------------------------
# 注入仲裁
# --------------------------------------------------------------------------


def claim_memory_injection(request: Any, owner: str) -> bool:
    """尝试成为本轮记忆段落的唯一注入者。

    返回 True 表示获得注入权；False 表示已经有别的插件注入过了。

    这是**兜底**仲裁。正常情况下由 get_collab().get_injection_owner() 决定
    权威源；这里再加一道请求级锁，防止将来新增插件时不小心重复注入。
    """
    if request is None:
        return True
    try:
        if bool(getattr(request, REQ_MEMORY_INJECTED_ATTR, False)):
            return False
        setattr(request, REQ_MEMORY_INJECTED_ATTR, True)
        setattr(request, REQ_MEMORY_OWNER_ATTR, owner)
    except Exception:
        return True
    return True


def memory_injection_owner(request: Any) -> Optional[str]:
    """本轮已经获得注入权的插件名。"""
    if request is None:
        return None
    try:
        return getattr(request, REQ_MEMORY_OWNER_ATTR, None)
    except Exception:
        return None


def is_memory_injected(request: Any) -> bool:
    """本轮是否已经有插件注入过记忆段落。"""
    if request is None:
        return False
    try:
        return bool(getattr(request, REQ_MEMORY_INJECTED_ATTR, False))
    except Exception:
        return False


# --------------------------------------------------------------------------
# 注册表
# --------------------------------------------------------------------------


class MemoryCollab:
    """进程内协作注册表。

    只保存**服务句柄**，不保存任何数据。所有数据仍然由各自的插件自己持久化，
    四个插件的数据目录互不相交。
    """

    def __init__(self) -> None:
        self._memory_service: Any = None
        self._emotion_provider: Any = None
        self._injection_owner: Optional[str] = None
        self._notes: dict = {}

    # -- 记忆服务 ---------------------------------------------------------

    def register_memory_service(self, service: Any) -> None:
        """登记记忆存储/检索服务（LivingMemory 实现）。"""
        self._memory_service = service

    def get_memory_service(self) -> Any:
        """取记忆服务。没有登记返回 None——调用方必须处理降级。"""
        return self._memory_service

    def has_memory_service(self) -> bool:
        return self._memory_service is not None

    # -- 情感提供者 -------------------------------------------------------

    def register_emotion_provider(self, provider: Any) -> None:
        """登记情感上下文提供者（EmotionAI Pro 实现）。

        provider 接受 (event) 并返回 EmotionContext（或 await 返回）。
        """
        self._emotion_provider = provider

    def get_emotion_provider(self) -> Any:
        return self._emotion_provider

    def has_emotion_provider(self) -> bool:
        return self._emotion_provider is not None

    # -- 注入所有者 -------------------------------------------------------

    def set_injection_owner(self, owner: str) -> None:
        """声明本轮记忆段落的权威注入者。"""
        self._injection_owner = owner or None

    def get_injection_owner(self) -> Optional[str]:
        return self._injection_owner

    def resolve_injection_owner(self, fallback: str = "") -> Optional[str]:
        """返回权威注入者；没有登记时回退到 fallback。"""
        return self._injection_owner or (fallback or None)

    # -- 备注 -------------------------------------------------------------

    def set_note(self, key: str, value: Any) -> None:
        self._notes[str(key)] = value

    def get_note(self, key: str, default: Any = None) -> Any:
        return self._notes.get(str(key), default)

    # -- 状态 -------------------------------------------------------------

    def status(self) -> dict:
        return {
            "contract_version": CONTRACT_VERSION,
            "memory_service": bool(self._memory_service),
            "emotion_provider": bool(self._emotion_provider),
            "injection_owner": self._injection_owner,
        }

    def reset(self) -> None:
        """清空注册表。仅供测试使用。"""
        self._memory_service = None
        self._emotion_provider = None
        self._injection_owner = None
        self._notes = {}


#: sys.modules 不可写时的兜底单例。
_FALLBACK = MemoryCollab()


def get_collab() -> MemoryCollab:
    """取进程内单例。

    四个插件各自持有一份本文件的副本，通过固定 sys.modules 键收敛到同一实例。
    """
    try:
        existing = sys.modules.get(REGISTRY_MODULE_KEY)
        # 注意：四个插件各持有一份本文件的副本，各自的 MemoryCollab 是
        # **不同的类对象**，所以这里必须用鸭子类型判定，不能用 isinstance——
        # 否则每个副本都会判定“不是自己的类”，从而各建一个实例，永远不收敛。
        if (
            existing is not None
            and hasattr(existing, "get_memory_service")
            and hasattr(existing, "register_memory_service")
            and hasattr(existing, "status")
        ):
            return existing
        collab = MemoryCollab()
        sys.modules[REGISTRY_MODULE_KEY] = collab
        return collab
    except Exception:
        # sys.modules 不可写时退回到模块级单例（至少保证单插件内一致）。
        return _FALLBACK


# --------------------------------------------------------------------------
# 便捷函数
# --------------------------------------------------------------------------


def collab_enabled(config: Any, key: str = "collab.enabled", default: bool = True) -> bool:
    """读配置里的协作开关，兼容 dict 与对象两种形态。

    key 支持点号路径，例如 "collab.enabled" / "collab.decision_context"。
    之前这个参数被忽略、永远只读 collab.enabled，导致调用方想读别的协作
    开关时只能绕过契约自己读配置。现在按路径逐段下钻，取不到时返回 default。
    """
    if config is None:
        return default
    parts = [x for x in str(key or "").split(".") if x]
    if not parts:
        return default
    try:
        node = config
        for part in parts:
            if isinstance(node, dict):
                if part not in node:
                    return default
                node = node[part]
            else:
                node = getattr(node, part, None)
                if node is None:
                    return default
        return bool(node)
    except Exception:
        return default


async def collect_memory_context(
    event: Any = None,
    request: Any = None,
    query: str = "",
    scope: str = "",
    persona_id: str = "",
    k: int = 3,
) -> MemoryContext:
    """拉取一份记忆上下文摘要。

    决策层（AngelHeart）在 on_llm_request 之前就需要知道当前有没有可用的
    记忆，此时事件总线里还没有推送，只能主动向记忆服务查询。没有登记记忆服务
    时返回空上下文——调用方必须能接受空结果。
    """
    collab = get_collab()
    service = collab.get_memory_service()
    if service is None:
        return MemoryContext(provider="", note="no memory service registered")
    try:
        frags = await service.recall(
            query=query,
            scope=scope,
            persona_id=persona_id,
            k=k,
            event=event,
        )
    except TypeError:
        try:
            frags = await service.recall(query=query, k=k)
        except Exception:
            return MemoryContext(provider="", note="recall failed")
    except Exception:
        return MemoryContext(provider="", note="recall failed")
    out = []
    for frag in frags or []:
        if isinstance(frag, MemoryFragment):
            out.append(frag)
        elif isinstance(frag, dict):
            out.append(MemoryFragment.from_dict(frag))
        else:
            out.append(
                MemoryFragment(
                    id=str(getattr(frag, "doc_id", "") or getattr(frag, "id", "") or ""),
                    content=str(getattr(frag, "content", "") or ""),
                    score=float(getattr(frag, "final_score", 0.0) or 0.0),
                    scope=scope,
                    persona_id=persona_id,
                    source=OWNER_LIVING_MEMORY,
                )
            )
    return MemoryContext(
        provider=OWNER_LIVING_MEMORY,
        fragments=out,
        scope=scope,
        persona_id=persona_id,
    )


async def collect_emotion_context(event: Any = None) -> EmotionContext:
    """拉取一份情感上下文。没有登记情感提供者时返回空上下文。"""
    collab = get_collab()
    provider = collab.get_emotion_provider()
    if provider is None:
        return EmotionContext(available=False, note="no emotion provider registered")
    try:
        result = provider(event)
        if hasattr(result, "__await__"):
            result = await result
    except Exception:
        return EmotionContext(available=False, note="emotion provider failed")
    if isinstance(result, EmotionContext):
        return result
    if isinstance(result, dict):
        return EmotionContext.from_dict(result)
    return EmotionContext(available=False, note="emotion provider returned bad type")
