# ADR-0001：四插件记忆/情感职责去重与协作架构

| 项 | 值 |
|---|---|
| 状态 | Accepted（分三阶段实施） |
| 日期 | 2026-12-19 |
| 契约版本 | `memory-collab 1.0` |
| 涉及仓库 | `astrbot_plugin_livingmemory`、`astrbot_plugin_angel_memory`、`astrbot_plugin_angel_heart`、`astrbot_plugin_emotionai_pro` |
| 相关文档 | `docs/adr/ADR-0001-verification.md`、`docs/adr/examples/collaboration-minimal.json` |

---

## 1. 背景

四个 AstrBot 插件在同一运行时并存时，**各自**实现了长期记忆的写入、检索、衰减与上下文注入。
本 ADR 记录跨仓库功能重叠分析结论、目标职责边界、跨插件接口契约与迁移顺序。

分析对象取自各仓库默认分支；AngelHeart 取 `feature/jev-decision-backend` 分支。

---

## 2. 阶段一：功能重叠分析结论

### 2.1 注入点矩阵 —— 四个插件全部往同一个 `ProviderRequest` 写上下文

| 插件 | 钩子（文件:行） | priority | 实际执行序 | 注入通道 | 注入内容 |
|---|---|---|---|---|---|
| EmotionAI Pro | `inject_enhanced_context`（`main.py:1091`） | 100000 | 1 | `req.extra_user_content_parts`（temp part） | 关系阶段 + 好感 + 亲密 + 心情 + **自建记忆召回** |
| AngelHeart | `delegate_prompt_rewriting`（`main.py:194`） | 50 | 2 | 重写 `req.contexts` / `system_prompt` | 决策后的完整上下文重建 |
| AngelMemory | `on_llm_request`（`main.py:213`） | 40 | 3 | `req.contexts` 追加 `<system_reminder>` | 记忆 + 笔记 + 状态条 |
| LivingMemory | `handle_memory_recall`（`main.py:511`） | 0 | 4 | `req.extra_user_content_parts`（temp part） | BM25 + 向量 + 图谱召回 + 用户档案 |
| AngelHeart | `inject_oneshot_decision_on_llm_request`（`main.py:162`） | 0 | 5 | 只读不写 | 决策快照 |

AstrBot 钩子语义：**数值越大优先级越高，越先执行；默认 0；同优先级按注册顺序执行**
（`skill-astrbot-dev/references/plugin_config/hooks.md` L115-127）。

结论：四个插件各自往同一个请求追加自然语言记忆段落，**没有任何仲裁**。
四开时同一段事实会被注入 2~3 次；且 AngelHeart 在 priority 50 重建 `req.contexts`，
AngelMemory 在 priority 40 追加 context 条目，两者对 `contexts` 的写入顺序敏感。

### 2.2 存储模型矩阵

| 插件 | 存储后端 | 记录粒度 | 作用域 |
|---|---|---|---|
| LivingMemory | SQLite + FAISS（`astrbot.core.db.vec_db.faiss_impl`）+ 图谱表 | 原子事实（memory atom）+ 文档 + 图谱节点 | session / persona / channel 多级 scope（`core/memory_scope.py`） |
| AngelMemory | SQLite：`memory_records` / `global_tags` / `memory_tag_rel` / `user_ledger` / `group_ledger`（`llm_memory/components/memory_sql_manager.py` L45-81）+ p-memory 向量 | 判断句（judgment）+ tags + reasoning | `memory_scope`（public / 分人格） |
| EmotionAI Pro | `storage.UserStateRepository` 持久化的 `InteractionRecord` 列表 | 交互对（user_msg + ai_response） | per-user（`user_key`） |
| AngelHeart | SQLite `conversation_ledger`（仅 caption / image 缓存）+ JSON | 对话账本 | per `chat_id` |

四套存储互不相通，**没有任何共享表**。

### 2.3 记忆写入路径

| 插件 | 自动写入 | Agent 工具 | 手动命令 |
|---|---|---|---|
| LivingMemory | `handle_memory_reflection`（`on_llm_response`）→ 反思写库；`memory_consolidation` | `memorize_long_term_memory`、`recall_long_term_memory`、`forget_long_term_memory`、`update_user_profile`、`read_memory_evidence` | `/lmem` 命令组 |
| AngelMemory | `on_agent_done(priority=-100)` → 反思；`sleep_service` 睡眠巩固 | `angel_remember`、`angel_recall`、`angel_note_create`、`angel_note_read` | `/记忆` 系命令 + web_api |
| EmotionAI Pro | `on_agent_done` → 显著性判定后写 `InteractionRecord` | 无 | `/好感度`、`/调试记忆` 等 |
| AngelHeart | 不写记忆（只写对话账本） | 无 | 无 |

### 2.4 遗忘 / 衰减机制

| 插件 | 机制 |
|---|---|
| LivingMemory | `apply_daily_decay(decay_rate, days)` + 访问计数强化（`access_decay_window_days` / `access_count_decay_multiplier`）+ `cleanup_importance_threshold` 清理 + `atom_lifecycle_manager` 原子事实生命周期 |
| AngelMemory | 三档衰减 TMD（T0 时间衰减 / T1 召回判定遗忘 / T2 永久保留，见 `docs/三档记忆衰减算法.md`）；睡眠三步 `decay_tier0_memories` → `list_retirement_candidates` → `apply_retirement_decisions` |
| EmotionAI Pro | `RECALL_HALF_LIFE_DAYS = 45` 半衰期 + `HARD_MAX_PER_USER = 100` 硬上限 + 短期记忆 10 条 / 72 小时 |
| AngelHeart | 无 |

### 2.5 情感状态与记忆的耦合 —— 确认存在第二套记忆管理逻辑

`emotionai_pro/relationship_style.py::memory_policy(favor, intimacy, max_items)`（L207-241）
直接返回四个**记忆管理**参数：

- `max_items`：本轮召回条数（`k_base + favor/20`，夹在 1..10）
- `bias`：`positive` / `neutral` / `negative` 情绪偏置
- `write_delta`：写入阈值偏移（正数 = 更难记）
- `per_user_limit`：该用户长期记忆保留上限

即：EmotionAI Pro 不只是情感状态持有者，它**内嵌了一套记忆管理逻辑**，
与 LivingMemory / AngelMemory 的衰减与保留策略对同一条记忆给出互不一致的判断。

### 2.6 交互决策层

AngelHeart 承担“不要不要接话 / 如何回复”：前台（front_desk）/ 秘书（secretary）/ 助理（assistant）
三角色 + Jev 决策后端（`core/jev_decider.py`、`docs/architecture/jev_decision_backend.md`）。

**关键发现**：在 `angel_heart/roles/front_desk.py` 中检索
`记忆|memory|情感|emotion|favor|好感` **零命中** —— AngelHeart 当前**完全不消费**
记忆与情感数据，其决策只能依赖对话账本与自身 LLM 分析。这正是缺失的衔接层。

### 2.7 跨插件依赖

四者之间**零直接依赖**（`star_map` / `get_registered_star` / 共享服务注册均未使用），
全部靠“各自往 `ProviderRequest` 上写”间接耦合 —— 这是最弱的耦合方式，也是所有问题的根源。

---

## 3. 重叠分类

### 3.1 完全冗余

1. **三套独立的长期记忆写入管道**（LivingMemory 反思写库 / AngelMemory 反思 + 睡眠写库 /
   EmotionAI Pro 显著性写库）：同一事实可被写入三个库，且三个库的检索结果互不可见。
2. **三套独立的衰减 / 保留策略**（每日衰减 / TMD 三档 / 半衰期 + 硬上限）。
3. **EmotionAI Pro 的记忆管理策略**（`memory_policy`）与记忆层的保留 / 召回策略重复实现。
4. **注入去重缺失**：同一轮请求，LivingMemory / AngelMemory / EmotionAI Pro 各注入一段记忆。

### 3.2 互补而非冗余

1. LivingMemory 的**图谱检索 + 原子事实生命周期 + FAISS 向量** vs AngelMemory 的
   **Active/Passive 分层与 T0/T1/T2 淘汰**：后者的“基于使用价值的累积升档”是前者没有的信号，
   值得保留，但应改造为对记忆层的**反馈信号**，而不是独立存储。
2. AngelMemory 的**笔记系统**（`angel_note_create` / `angel_note_read`、`note_index_service`）
   与记忆系统是两种不同实体（知识切片 vs 主观记忆），**不合并**。
3. AngelHeart 的**决策 / 调度层**与记忆、情感正交。
4. EmotionAI Pro 的**情感状态与关系阶段**是记忆层的输入，不是记忆层的替代。

### 3.3 危险的重叠

- **注入重复**：四开时同一事实出现 2~3 次；EmotionAI Pro 与 LivingMemory 注入通道相同
  （`extra_user_content_parts`），顺序是“先情感后记忆”两段并列。
- **事实冲突**：EmotionAI Pro 的 `per_user_limit` 可能裁掉 LivingMemory 刚写下的高价值事实；
  LivingMemory 的 `cleanup_importance_threshold` 会清掉 EmotionAI Pro 认为重要的情绪化事件。
- **写入竞争**：LivingMemory 的反思写入（`on_llm_response`）与 AngelMemory 的反思写入
  （`on_agent_done`）相邻触发，无幂等键、无跨库去重源。

### 3.4 缺失的衔接层

- AngelHeart 决策层没有读取记忆与情感的接口。
- 情感状态没有标准化的“情感上下文”出口。
- 记忆层没有“谁负责注入”的仲裁点。

---

## 4. 目标架构
## 4. 目标架构

```
                    +----------------------------------------------+
  ProviderRequest <-| 注入仲裁：记忆段落每轮只允许一个插件注入          |
                    +---------------------+------------------------+
                                          |
        +---------------------------------+---------------------------------+
        |                                 |                                 |
+-------v------------------+  +----------v--------------+  +-----------v-------------+
| LivingMemory             |  | AngelMemory            |  | EmotionAI Pro           |
| 记忆存储与检索权威源      |  | 认知工具 + 笔记          |  | 情感/好感/心情状态源     |
| SQLite + FAISS + 图谱     |  | 写入委托记忆层           |  | 只发布情感上下文         |
| 注册 MemoryService        |  | 睡眠巩固调用记忆层 API    |  | 不再管记忆门槛/保留数     |
+-------+------------------+  +----------+--------------+  +-----------+-------------+
        |  MemoryService                   |  angel_remember / angel_recall | EmotionContext
        +-----------------+------------------+------------------+-------------+
                          |                                     |
              +-----------v------------------------------------v-----------+
              | AngelHeart（决策消费者，只读）                            |
              | 拉取 MemoryContext + EmotionContext 摘要 -> 接话决策        |
              +------------------------------------------------------------+
```

### 4.1 重构后职责边界

| 插件 | 重构后职责 | 明确不再做 |
|---|---|---|
| LivingMemory | 长期记忆的**唯一权威存储与检索层**：写入、去重、索引、召回、衰减、整理；对外提供 `MemoryService`；**唯一**的记忆段落注入者 | 不再让别的插件重复注入记忆文本 |
| AngelMemory | **认知工具层 + 笔记层**：保留 `angel_remember` / `angel_recall` 工具接口与全部笔记能力；长期记忆写入委托记忆层；睡眠巩固调用记忆层整理 API | 不再自建独立的长期记忆写入路径与独立衰减算法（过渡期保留本地实现作为降级） |
| EmotionAI Pro | **情感状态唯一持有者**：好感 / 亲密 / 关系阶段 / 心情 / 偏置；通过 `EmotionContext` 对外发布 | 不再实现 `per_user_limit` / `write_delta` / `max_items` 的记忆管理；不再把自建记忆作为“记忆段落”注入 |
| AngelHeart | **决策消费者**：接话判断 + prompt 重建；只读记忆与情感上下文 | 不存储记忆 / 情感；不注入记忆原文 |

> EmotionAI Pro 的 `InteractionRecord` 交互历史**保留**：它是好感度演化与关系阶段的
> 计算底座，不是“长期记忆”语义的同义反复。它不再作为记忆段落注入，也不再用于
> 裁剪其它插件的保留数量。

### 4.2 注入去重规则

每轮 `on_llm_request` 中，自然语言**记忆段落**只允许一个插件注入：

1. 权威源存在（注册表里有 `MemoryService`）-> **LivingMemory** 注入，其余插件不追加记忆段落。
2. 权威源不存在 -> 按优先级回退：LivingMemory -> AngelMemory -> EmotionAI Pro。
3. 无论走哪条路径，请求级 `claim_memory_injection()` 兜底加锁，防止将来新增插件重复注入。

以下段落**不属于**记忆段落，各自保留、互不冲突：
情感段落（EmotionAI Pro）、笔记段落（AngelMemory）、用户档案（LivingMemory）、决策上下文（AngelHeart）。

### 4.3 钩子优先级契约

| 钩子 | 插件 | priority | 职责 |
|---|---|---|---|
| `on_llm_request` | EmotionAI Pro | 100000（不变） | 发布 `EmotionContext`；注入情感段落；有权威源时**不**做自己的记忆召回 |
| `on_llm_request` | LivingMemory | **200**（原 0） | 读 `EmotionContext` 决定召回偏置；注入记忆段落；发布 `MemoryContext` |
| `on_llm_request` | AngelHeart | 50（不变） | 读记忆 / 情感上下文；重建 prompt |
| `on_llm_request` | AngelMemory | 40（不变） | 有权威源时跳过记忆段落，只注入笔记 / 状态条 |

LivingMemory 由 0 提升到 200 的原因：必须早于 AngelMemory(40) 与 AngelHeart(50) 注入，
否则无法充当唯一注入者；仍晚于 EmotionAI Pro(100000)，以便读取其发布的情感上下文。

---

## 5. 跨插件接口契约（`memory-collab 1.0`）

### 5.1 承载方式

契约以**同一份源码**放在四个插件的 `collab/memory_collab.py`（逐字节一致），
进程内通过固定 `sys.modules` 键收敛为单例。

- 不依赖 AstrBot 内部 API，不读取其他插件的内部文件或未公开变量。
- 任一插件缺失时，其余插件自动退回到原有单插件行为（软依赖）。
- 契约可被单独导入做离线测试，不需要 astrbot 运行时。

数据传递分两条通道：

- **拉取（pull）**：决策发生在 `on_llm_request` **之前**时（AngelHeart 判断要不要接话），
  消费者通过注册表主动调用记忆服务 / 情感提供者。
- **推送（push）**：同一轮请求内，发布方通过 `AstrMessageEvent.set_extra/get_extra` 与
  `ProviderRequest` 自定义属性把上下文交给下游钩子。

### 5.2 常量

```python
CONTRACT_VERSION = "1.0"
REGISTRY_MODULE_KEY = "astrbot_memory_collab_v1"

EVENT_MEMORY_KEY  = "astrbot.collab.memory"
EVENT_EMOTION_KEY = "astrbot.collab.emotion"

REQ_MEMORY_INJECTED_ATTR  = "_collab_memory_injected"
REQ_MEMORY_OWNER_ATTR     = "_collab_memory_owner"
REQ_EMOTION_INJECTED_ATTR = "_collab_emotion_injected"

OWNER_LIVING_MEMORY = "livingmemory"
OWNER_ANGEL_MEMORY  = "angel_memory"
OWNER_EMOTIONAI_PRO = "emotionai_pro"
OWNER_ANGEL_HEART   = "angel_heart"

INJECTION_OWNER_RANK = {OWNER_LIVING_MEMORY: 0, OWNER_ANGEL_MEMORY: 1, OWNER_EMOTIONAI_PRO: 2}
```

### 5.3 数据结构

```python
@dataclass
class MemoryFragment:
    id: str = ""
    content: str = ""
    score: float = 0.0
    scope: str = ""
    persona_id: str = ""
    source: str = ""
    metadata: dict = field(default_factory=dict)

@dataclass
class MemoryContext:
    contract_version: str = CONTRACT_VERSION
    provider: str = ""            # 谁提供了记忆
    fragments: list = field(default_factory=list)
    injection_text: str = ""      # 已渲染的自然语言记忆段落
    injected: bool = False        # 是否已注入 ProviderRequest
    scope: str = ""
    persona_id: str = ""
    note: str = ""

@dataclass
class EmotionContext:
    contract_version: str = CONTRACT_VERSION
    available: bool = False
    favor: int = 0
    intimacy: int = 0
    stage: str = ""
    mood: str = ""
    mood_valence: int = 0
    bias: str = "neutral"            # positive / neutral / negative
    recall_limit: int = 0            # 建议召回条数（记忆层可选采纳）
    write_threshold_delta: int = 0   # 建议写入阈值偏移（记忆层可选采纳）
    per_user_limit: int = 0          # 建议保留上限（记忆层可选采纳）
    note: str = ""
```

### 5.4 服务接口

```python
class MemoryService(Protocol):
    async def recall(self, *, query: str, scope: str = "", persona_id: str = "",
                     k: int = 5, event: Any = None) -> list[MemoryFragment]: ...
    async def write(self, *, content: str, scope: str = "", persona_id: str = "",
                    source: str = "", metadata: dict | None = None,
                    event: Any = None) -> str: ...
    async def consolidate(self, *, event: Any = None) -> dict[str, int]: ...
```

### 5.5 注册表

```python
class MemoryCollab:
    def register_memory_service(self, service) -> None
    def get_memory_service(self) -> MemoryService | None
    def has_memory_service(self) -> bool
    def register_emotion_provider(self, provider) -> None   # provider(event) -> EmotionContext
    def get_emotion_provider(self) -> Any
    def has_emotion_provider(self) -> bool
    def set_injection_owner(self, owner: str) -> None
    def get_injection_owner(self) -> str | None
    def status(self) -> dict

def get_collab() -> MemoryCollab   # 进程内单例
```

### 5.6 辅助函数

```python
publish_memory_context(event, ctx) / read_memory_context(event) -> MemoryContext | None
publish_emotion_context(event, ctx) / read_emotion_context(event) -> EmotionContext | None
claim_memory_injection(request, owner) -> bool      # 唯一注入者仲裁
memory_injection_owner(request) -> str | None
is_memory_injected(request) -> bool
collab_enabled(config) -> bool                      # 读 collab.enabled，兼容 dict / 对象
await collect_memory_context(event=..., query=..., scope=..., k=...) -> MemoryContext
await collect_emotion_context(event=...) -> EmotionContext
```

---

## 6. 迁移顺序

### Phase 1 —— 建立接口层（不改既有行为）

1. 四仓加入 `collab/memory_collab.py`（逐字节一致）+ 各自的 `collab` 配置节。
2. LivingMemory 实现 `MemoryService`（`recall` / `write` / `consolidate`）并注册；
   `on_llm_request` 提升到 priority 200；注入后发布 `MemoryContext`。
3. EmotionAI Pro 注册情感提供者，并在 `on_llm_request` 里发布 `EmotionContext`
   （此时仍保留原有记忆召回行为）。
4. AngelHeart 通过注册表拉取记忆 / 情感摘要，供决策层使用。
5. AngelMemory 读取 `MemoryContext`（Phase 1 先只记录日志，不改变注入行为）。

### Phase 2 —— 切换写入路径与注入归属

6. AngelMemory 的 `angel_remember` 底层写入委托 `MemoryService.write`（不可用时降级本地）。
7. AngelMemory 的 `angel_recall` 底层检索委托 `MemoryService.recall`（不可用时降级本地）。
8. AngelMemory 睡眠巩固改为调用 `MemoryService.consolidate`。
9. AngelMemory 在有权威源时跳过记忆段落，只注入笔记 / 状态条。
10. EmotionAI Pro 在有权威源时不再做自己的记忆召回（保留关系轨迹统计）。
11. EmotionAI Pro 的 `memory_policy` 三个记忆参数改为只发布到 `EmotionContext`。

### Phase 3 —— 清理冗余

12. 删除 AngelMemory 的独立长期记忆写入路径与独立衰减实现（保留笔记系统与工具接口）。
13. 删除 EmotionAI Pro 对记忆门槛 / 保留数量的直接实现。
14. AngelHeart 把 `MemoryContext` / `EmotionContext` 摘要正式接入 Jev 决策输入。

---

## 7. 配置

四个插件各新增 `collab` 配置节，默认 `enabled: true`；四个全开即“协作模式”。
最小配置示例见 `docs/adr/examples/collaboration-minimal.json`。

> **schema 写法说明**：这四个仓库的 `_conf_schema.json` 对 object 型配置段一律用
> `items` 直接当“键 → 子 schema”映射（见各仓既有的 `retrieval` / `note_assistant` /
> `stage_names` 段），**不是** JSON Schema 的 `items.properties`。AstrBot 的
> `_config_schema_to_default_config` 按 `_parse_schema(v["items"], ...)` 解析，
> 用 JSON Schema 写法会导致生成默认配置时直接抛异常。因此落地时按各仓原生风格，
> 键名、默认值与语义与本表一致。示例 JSON 给的是**运行时配置形态**（`collab` 下
> 直接是各开关），与面板里填写的形态一致。

| 插件 | 新增配置键 | 默认 | 含义 |
|---|---|---|---|
| LivingMemory | `collab.enabled` | `true` | 是否注册 `MemoryService` 并作为唯一记忆注入者 |
| LivingMemory | `collab.respect_emotion_policy` | `false` | 是否采纳 `EmotionContext` 的召回条数 / 阈值建议 |
| AngelMemory | `collab.enabled` | `true` | 是否委托记忆层写入与检索 |
| AngelMemory | `collab.delegate_write` | `true` | `angel_remember` 是否写入记忆层 |
| AngelMemory | `collab.delegate_recall` | `true` | `angel_recall` 是否检索记忆层 |
| AngelMemory | `collab.skip_memory_injection` | `true` | 有权威源时是否跳过自己的记忆段落 |
| EmotionAI Pro | `collab.enabled` | `true` | 是否发布 `EmotionContext` |
| EmotionAI Pro | `collab.publish_context` | `true` | 是否在请求内推送情感上下文 |
| AngelHeart | `collab.enabled` | `true` | 是否消费记忆 / 情感上下文 |
| AngelHeart | `collab.decision_context` | `true` | 决策层是否使用记忆 / 情感摘要 |

---

## 8. 验证

见 `docs/adr/ADR-0001-verification.md`。验证清单：

- [ ] 四插件同开时，LLM 上下文中的记忆片段不重复，总注入长度 <= 单插件启用时的 1.2 倍
- [ ] 任意一个记忆插件被单独禁用后，其余三个仍正常工作（无硬依赖）
- [ ] AngelHeart 的“不要不要接话”决策分布不显著偏移
- [ ] EmotionAI Pro 的好感度变化仍能被记忆层感知，且不再直接修改记忆记录
- [ ] 四个插件的数据存储目录互不交叉写入

---

## 9. 风险与回退

| 风险 | 缓解 |
|---|---|
| LivingMemory 故障导致记忆能力整体不可用 | 记忆服务注册失败时，AngelMemory / EmotionAI Pro 自动回退到各自原有实现；`collab.enabled=false` 可一键关闭协作 |
| 提高 LivingMemory 优先级改变既有注入顺序 | 记忆段落与档案都走 `extra_user_content_parts` 尾部通道，不影响前缀缓存；变更后需跑 LM 全量回归 |
| 契约文件漂移（四个副本不一致） | 以 `collab/memory_collab.py` 的 sha256 为准，CI 校验四仓一致 |
| AngelHeart 决策输入变化导致决策漂移 | 摘要为结构化紧凑文本（默认 3 条记忆 / 200 字），并保留开关 `collab.decision_context` |
| 跨插件读写路径切换导致数据分叉 | Phase 2 保留本地降级路径；Phase 3 清理前完成迁移脚本与数据核对 |

---

## 10. 技术债登记

- AngelMemory 的 TMD 三档算法当前**只在被委托时**作为反馈信号使用；
  完整迁移到记忆层（把 `useful_score` 作为记忆层的一等公民）列入 Phase 3 之后的
  独立 ADR（`ADR-0002`）。
- AngelMemory 与 LivingMemory 的记忆实体模型不同（judgment+tags vs 原子事实+图谱），
  合并需要一层实体映射，当前用适配器对齐，暂不强行统一。
- EmotionAI Pro 的 `InteractionRecord` 与记忆层的原子事实存在语义重叠，
  暂保留为“关系统计底座”，后续可考虑只保留聚合量。

---

## 11. 实施过程中发现并修复的契约缺陷

两个缺陷都是在跨插件装配阶段被验证脚本抓出来的，记录在此以免后续重犯。

### 11.1 `get_collab()` 的跨副本收敛失效（已修复）

契约以**同一份源码**分发到四个插件，各自 `import` 后得到四个**不同的**
`MemoryCollab` 类对象。原实现用 `isinstance(existing, MemoryCollab)` 判断
`sys.modules` 里已有的实例是否属于“本副本”，四个副本的类天然不同，该判断必然为假，
于是每个副本都新建一个实例并**顶掉**前一个：

- LivingMemory 先登记了记忆服务，EmotionAI Pro 随后调用 `get_collab()` → 新实例顶掉旧实例 →
  记忆服务凭空消失；
- 反向同理，情感提供者会被后调用的插件顶掉。

**修复**：改为按接口（鸭子类型）判定——只要 `sys.modules` 里已有的实例实现了
`get_memory_service` / `register_memory_service` / `status` 三个方法，就直接复用。
四个副本由此收敛到同一实例，跨副本的服务可见性得到验证。

### 11.2 `collab_enabled(config, key)` 忽略 `key`（已修复）

原实现无论传什么 `key` 都只读 `collab.enabled`，调用方想读 `collab.decision_context`
这类别的协作开关时只能绕过契约自己读配置——契约给出的统一入口形同虚设。

**修复**：改为按点号路径逐段下钻（`collab.enabled` / `collab.decision_context` 均可读），
取不到时返回 `default`；默认行为（读 `collab.enabled`）不变。

---

## 12. 交付物清单

| 交付物 | 位置 |
|---|---|
| ADR 正文 | `docs/adr/ADR-0001-memory-collaboration.md`（四仓各一份，逐字节一致） |
| 验证报告 | `docs/adr/ADR-0001-verification.md` |
| 协作模式最小配置示例 | `docs/adr/examples/collaboration-minimal.json` |
| 跨插件契约 | `collab/memory_collab.py`（四仓各一份，逐字节一致） |
| 验证脚本 | `verification/check_contract.py` 等 5 个检查脚本 |
| 工作分支 | 四仓的 `feat/collab-phase1-analysis` 分支 |
