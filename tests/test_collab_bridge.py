"""协作桥接层：委托写入、委托检索与记忆段落注入去重。

协作模式下长期记忆的读写交给权威记忆层（LivingMemory），
本插件只保留认知工具与笔记。这里钉住三条边界：

- 没有权威记忆源时一律退回本地实现，行为与协作改造前一致；
- 权威记忆源不可用或调用失败时返回 None，由调用方降级；
- 同一轮请求里记忆段落只允许一个插件注入，笔记段落不受影响。
"""

import logging
from types import SimpleNamespace

import pytest
from astrbot.api.provider import ProviderRequest

from astrbot_plugin_angel_memory.collab import memory_collab
from astrbot_plugin_angel_memory.core.collab import bridge
from astrbot_plugin_angel_memory.core.services.injection_service import (
    DeepMindInjectionService,
)
from astrbot_plugin_angel_memory.core.services.sleep_service import DeepMindSleepService
from astrbot_plugin_angel_memory.tools.angel_recall import CoreMemoryRecallTool
from astrbot_plugin_angel_memory.tools.angel_remember import CoreMemoryRememberTool


class _FakePluginContext:
    """只提供桥接层用到的配置读取。"""

    def __init__(self, config=None):
        self.config = dict(config or {})

    def get_config(self, key=None, default=None, *, umo=None):
        if key is None:
            return dict(self.config)
        return self.config.get(key, default)

    def get_all_config(self):
        return dict(self.config)


class _FakeMemoryService:
    """记录调用参数的假权威记忆服务。"""

    def __init__(self, memory_id="lm-7", error=None, fragments=None, stats=None):
        self.memory_id = memory_id
        self.error = error
        self.fragments = fragments if fragments is not None else []
        self.stats = stats if stats is not None else {}
        self.write_calls: list[dict] = []
        self.recall_calls: list[dict] = []
        self.consolidate_calls: list[dict] = []

    async def write(self, *, content, scope="", persona_id="", source="", metadata=None, event=None):
        self.write_calls.append(
            {
                "content": content,
                "scope": scope,
                "persona_id": persona_id,
                "source": source,
                "metadata": dict(metadata or {}),
                "event": event,
            }
        )
        if self.error is not None:
            raise self.error
        return self.memory_id

    async def recall(self, *, query, scope="", persona_id="", k=5, event=None):
        self.recall_calls.append(
            {
                "query": query,
                "scope": scope,
                "persona_id": persona_id,
                "k": k,
                "event": event,
            }
        )
        if self.error is not None:
            raise self.error
        return list(self.fragments)

    async def consolidate(self, *, event=None):
        self.consolidate_calls.append({"event": event})
        if self.error is not None:
            raise self.error
        return dict(self.stats)


@pytest.fixture(autouse=True)
def _reset_collab():
    """每个用例前后清掉进程内注册表与绑定的上下文，避免互相污染。"""
    memory_collab.get_collab().reset()
    bridge.attach_plugin_context(None)
    yield
    memory_collab.get_collab().reset()
    bridge.attach_plugin_context(None)


def _enable_collab(**flags):
    """默认开启协作模式，个别开关可单独关掉。"""
    config = {"enabled": True}
    config.update(flags)
    bridge.attach_plugin_context(_FakePluginContext({"collab": config}))


# --------------------------------------------------------------------------
# 委托开关与降级
# --------------------------------------------------------------------------


def test_delegation_is_off_without_memory_service():
    """没有权威记忆源时没有委托对象，全部退回本地实现。"""
    _enable_collab()

    assert bridge.should_delegate_write() is False
    assert bridge.should_delegate_recall() is False
    assert bridge.should_skip_memory_injection() is False


def test_delegation_is_off_when_collab_disabled():
    """协作总开关关掉时，即使有权威源也不委托。"""
    bridge.attach_plugin_context(_FakePluginContext({"collab": {"enabled": False}}))
    memory_collab.get_collab().register_memory_service(_FakeMemoryService())

    assert bridge.should_delegate_write() is False
    assert bridge.should_delegate_recall() is False
    assert bridge.should_skip_memory_injection() is False


def test_delegation_switches_are_read_separately():
    """三个开关各自独立，单独关掉一个不影响另外两个。"""
    memory_collab.get_collab().register_memory_service(_FakeMemoryService())
    _enable_collab(delegate_write=False)

    assert bridge.should_delegate_write() is False
    assert bridge.should_delegate_recall() is True
    assert bridge.should_skip_memory_injection() is True


@pytest.mark.asyncio
async def test_delegated_remember_returns_none_without_memory_service():
    """服务不可用时返回 None，调用方据此降级到本地写入。"""
    assert await bridge.delegated_remember(None, content="用户偏好简短回复") is None


@pytest.mark.asyncio
async def test_delegated_remember_writes_through_memory_service():
    """接上权威记忆层后，语义适配成契约里的写入调用。"""
    service = _FakeMemoryService(memory_id="lm-7")
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    memory_id = await bridge.delegated_remember(
        None,
        content="用户偏好简短回复",
        memory_type="knowledge",
        reasoning="多次要求",
        tags=["偏好", "回复风格"],
        memory_scope="public",
    )

    assert memory_id == "lm-7"
    assert len(service.write_calls) == 1
    call = service.write_calls[0]
    assert call["content"] == "用户偏好简短回复"
    assert call["source"] == "angel_memory"
    assert call["scope"] == "public"
    assert call["metadata"]["memory_type"] == "knowledge"
    assert call["metadata"]["reasoning"] == "多次要求"
    assert call["metadata"]["tags"] == ["偏好", "回复风格"]


@pytest.mark.asyncio
async def test_delegated_remember_returns_none_when_service_fails():
    """服务抛异常时返回 None 而不是把异常抛给调用方。"""
    service = _FakeMemoryService(error=RuntimeError("写库炸了"))
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    assert await bridge.delegated_remember(None, content="用户偏好简短回复") is None


@pytest.mark.asyncio
async def test_delegated_recall_returns_fragments():
    """检索结果统一成 MemoryFragment 列表。"""
    service = _FakeMemoryService(
        fragments=[{"id": "lm-1", "content": "用户喜欢简短回复", "score": 0.8}]
    )
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    fragments = await bridge.delegated_recall(None, query="回复风格", limit=5, memory_scope="public")

    assert fragments is not None
    assert len(fragments) == 1
    assert fragments[0].id == "lm-1"
    assert fragments[0].content == "用户喜欢简短回复"
    assert service.recall_calls[0]["query"] == "回复风格"


@pytest.mark.asyncio
async def test_delegated_recall_returns_none_when_service_fails():
    """检索失败时返回 None，调用方退回本地检索。"""
    service = _FakeMemoryService(error=RuntimeError("检索炸了"))
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    assert await bridge.delegated_recall(None, query="回复风格") is None


# --------------------------------------------------------------------------
# 记忆段落注入去重
# --------------------------------------------------------------------------


class _FakeMemoryInjector:
    @staticmethod
    def format_session_memories_for_prompt(memories, short_id_registry=None):
        ids = [str(getattr(memory, "id", "")) for memory in memories or []]
        return "\n".join(f"- 记忆{mid}" for mid in ids)


class _FakeSessionMemoryManager:
    def __init__(self, memories=None):
        self.items = list(memories or [])

    def get_session_memories(self, session_id):
        return list(self.items)


class _FakeDeepMind:
    def __init__(self):
        self.config = SimpleNamespace(enable_soul_system=False)
        self.session_memory_manager = _FakeSessionMemoryManager()
        self.user_profile_service = None
        self.memory_injector = _FakeMemoryInjector()
        self.logger = logging.getLogger("collab-bridge-test")


def _session(memory_id):
    return SimpleNamespace(
        id=memory_id,
        recalled_message_id="",
        recalled_message_text="",
        memory=SimpleNamespace(id=memory_id),
    )


def _text_of(request):
    for block in reversed(request.contexts or []):
        content = block.get("content") if isinstance(block, dict) else ""
        if isinstance(content, str) and "<system_reminder>" in content:
            return content
    return ""


@pytest.mark.asyncio
async def test_memory_paragraph_is_skipped_when_authoritative_source_exists():
    """接上权威记忆层后，本插件不再注入记忆段落，笔记段落照旧保留。"""
    memory_collab.get_collab().register_memory_service(_FakeMemoryService())
    _enable_collab()

    deepmind = _FakeDeepMind()
    deepmind.session_memory_manager.items = [_session("a")]
    service = DeepMindInjectionService(deepmind)
    request = ProviderRequest()

    await service.inject_memories_to_request(request, "sess", "笔记正文")

    text = _text_of(request)
    assert "<memories>" not in text
    assert "<notes>" in text
    assert "笔记正文" in text
    # 本轮确实处理过注入，既有语义保留
    assert getattr(request, "_angel_memory_injected", False) is True


@pytest.mark.asyncio
async def test_memory_paragraph_is_injected_without_authoritative_source():
    """没有权威记忆源时行为不变：记忆段落照旧注入。"""
    deepmind = _FakeDeepMind()
    deepmind.session_memory_manager.items = [_session("a")]
    service = DeepMindInjectionService(deepmind)
    request = ProviderRequest()

    await service.inject_memories_to_request(request, "sess", "笔记正文")

    text = _text_of(request)
    assert "<memories>" in text
    assert "记忆a" in text
    assert "<notes>" in text


@pytest.mark.asyncio
async def test_memory_paragraph_is_skipped_when_another_plugin_already_injected():
    """本轮已有别的插件拿到注入权时，本插件不再重复注入记忆段落。"""
    request = ProviderRequest()
    assert memory_collab.claim_memory_injection(request, "livingmemory") is True

    deepmind = _FakeDeepMind()
    deepmind.session_memory_manager.items = [_session("a")]
    service = DeepMindInjectionService(deepmind)

    await service.inject_memories_to_request(request, "sess", "笔记正文")

    text = _text_of(request)
    assert "<memories>" not in text
    assert "<notes>" in text
    assert "笔记正文" in text


# --------------------------------------------------------------------------
# 工具层：angel_remember / angel_recall
# --------------------------------------------------------------------------


class _FakeRuntime:
    """记忆运行时替身：记录 remember 收到的参数。"""

    def __init__(self):
        self.calls: list[dict] = []

    async def remember(self, **kwargs):
        self.calls.append(kwargs)
        return 42

    async def comprehensive_recall(self, **kwargs):
        self.calls.append(kwargs)
        return []


class _FakeEvent:
    def __init__(self, plugin_context):
        self.plugin_context = plugin_context


def _tool_plugin_context(runtime):
    """工具用的插件上下文：只提供记忆运行时与 scope 解析。"""

    class _Ctx:
        def get_component(self, name):
            if name == "memory_runtime":
                return runtime
            return None

        async def resolve_memory_scope_from_event(self, event):
            return "public"

    return _Ctx()


@pytest.mark.asyncio
async def test_angel_remember_writes_to_shared_memory_layer():
    """接上权威记忆层后，angel_remember 不再写本地记忆库。"""
    service = _FakeMemoryService(memory_id="lm-9")
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    runtime = _FakeRuntime()
    tool = CoreMemoryRememberTool()
    event = _FakeEvent(_tool_plugin_context(runtime))

    result = await tool.run(
        event=event,
        action="create",
        memory={
            "judgment": "用户偏好简短回复",
            "memory_type": "knowledge",
            "reasoning": "多次要求",
            "tags": ["偏好"],
        },
    )

    assert runtime.calls == []
    assert len(service.write_calls) == 1
    assert service.write_calls[0]["content"] == "用户偏好简短回复"
    assert "写入共享记忆层" in result
    assert "写入本地记忆库" not in result


@pytest.mark.asyncio
async def test_angel_remember_falls_back_to_local_when_service_fails():
    """共享记忆层写失败时降级到本地记忆库，工具仍然可用。"""
    service = _FakeMemoryService(error=RuntimeError("写库炸了"))
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    runtime = _FakeRuntime()
    tool = CoreMemoryRememberTool()
    event = _FakeEvent(_tool_plugin_context(runtime))

    result = await tool.run(
        event=event,
        action="create",
        memory={"judgment": "用户偏好简短回复", "memory_type": "knowledge", "tags": ["偏好"]},
    )

    assert len(runtime.calls) == 1
    assert "写入本地记忆库" in result


@pytest.mark.asyncio
async def test_angel_recall_uses_shared_memory_layer():
    """接上权威记忆层后，angel_recall 的记忆段来自共享记忆层。"""
    service = _FakeMemoryService(
        fragments=[{"id": "lm-1", "content": "用户喜欢简短回复", "score": 0.8}]
    )
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    runtime = _FakeRuntime()
    tool = CoreMemoryRecallTool()
    event = _FakeEvent(_tool_plugin_context(runtime))

    result = await tool.run(event=event, query="回复风格")

    assert runtime.calls == []
    assert len(service.recall_calls) == 1
    assert service.recall_calls[0]["query"] == "回复风格"
    assert "[记忆检索结果 (1条)]" in result
    assert "用户喜欢简短回复" in result
    # 笔记检索不受委托影响，段落结构保持原样
    assert "[笔记检索结果]" in result


# --------------------------------------------------------------------------
# 睡眠巩固：委托整理与本地降级
# --------------------------------------------------------------------------


class _FakeSleepMemorySystem:
    """本地 TMD 路径的替身：只记录衰减有没有被调用。"""

    def __init__(self):
        self.decay_calls = 0

    async def decay_tier0_memories(self):
        self.decay_calls += 1
        return 0

    async def list_retirement_candidates(self):
        return []


class _FakeSleepDeepMind:
    """睡眠服务用到的最小替身。"""

    def __init__(self):
        self.logger = logging.getLogger("collab-bridge-test")
        self.plugin_context = None
        self.context = None
        self.provider_id = ""
        self.memory_system = _FakeSleepMemorySystem()


@pytest.mark.asyncio
async def test_sleep_delegates_consolidate_to_memory_service():
    """有权威记忆层时，睡眠的衰减与整理交给它做。"""
    service = _FakeMemoryService(stats={"candidates": 3, "deleted": 2, "promoted": 1})
    memory_collab.get_collab().register_memory_service(service)
    _enable_collab()

    deepmind = _FakeSleepDeepMind()
    sleep_service = DeepMindSleepService(deepmind)

    result = await sleep_service._recycle_memories()

    assert result["delegated"] is True
    assert result["candidates"] == 3
    assert result["deleted"] == 2
    assert result["promoted"] == 1
    assert len(service.consolidate_calls) == 1
    # 本地衰减不再重复跑一遍
    assert deepmind.memory_system.decay_calls == 0


@pytest.mark.asyncio
async def test_sleep_falls_back_to_local_without_memory_service():
    """没有权威记忆层时，睡眠照旧走本地 TMD 路径。"""
    deepmind = _FakeSleepDeepMind()
    sleep_service = DeepMindSleepService(deepmind)

    result = await sleep_service._recycle_memories()

    assert result["delegated"] is False
    assert deepmind.memory_system.decay_calls == 1
