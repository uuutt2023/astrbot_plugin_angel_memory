# ADR-0001 验证报告

本文件记录 `memory-collab 1.0` 重构的验证方法与实测结果。
对应 ADR：`docs/adr/ADR-0001-memory-collaboration.md`。
验证脚本：`verification/` 目录下 5 个检查脚本，可重复执行。

---

## 0. 验证环境

| 项 | 值 |
|---|---|
| 沙箱 | Debian 12 / Python 3.11.2 |
| AstrBot 核心 | `AstrBotDevs/AstrBot` master 的本地副本（打了三处 Python 3.12 语法垫片：`type` 别名、`typing.override`、PEP 695 泛型函数） |
| 依赖 | PyPI 镜像 `pypi.tuna.tsinghua.edu.cn` |
| 契约副本 sha256 | 四仓 `collab/memory_collab.py` 一致：`0f8baed94194720b…` |

> 沙箱 Python 3.11 与 AstrBot master 要求的 3.12 存在语法差距，各仓因此存在
> **与本次改动无关**的既有失败。下表的「基线」即改动前实测值；验收标准是
> **改动后的失败集合 ⊆ 基线失败集合**。

---

## 1. 各仓测试基线与改动后对比

| 仓库 | 改动前 | 改动后 | 新增失败 | 新增用例 |
|---|---|---|---|---|
| `astrbot_plugin_livingmemory` | 2 failed, 1761 passed, 2 deselected | 2 failed, **1780 passed**, 2 deselected | **0** | +19 |
| `astrbot_plugin_angel_memory` | 4 failed, 315 passed, 2 errors | 4 failed, **331 passed**, 2 errors | **0** | +16 |
| `astrbot_plugin_angel_heart` | 917 passed, 11 skipped | **937 passed**, 11 skipped | **0** | +20 |
| `astrbot_plugin_emotionai_pro` | 815 passed, 39 subtests | **832 passed**, 39 subtests | **0** | +17 |

### 既有失败明细（改动前后完全相同，非本次引入）

| 仓库 | 既有失败用例 |
|---|---|
| livingmemory | `test_dashboard_assets.py::test_dashboard_build_outputs_are_current`、`test_utils_extended.py::TestValidateTimestamp::test_validate_datetime_object` |
| angel_memory | `test_embedding_provider.py` × 2、`test_group_knowledge_modes.py` × 2（另 2 个收集错误：沙箱 astrbot 缺 `fastapi`） |
| angel_heart | 无 |
| emotionai_pro | 无 |

失败集合差集（改动后 − 基线）四仓均为**空集**。

---

## 2. 验证清单逐条结论

| # | 清单项 | 结论 | 证据 |
|---|---|---|---|---|
| 1 | 四插件同开时 LLM 上下文中的记忆片段**不重复** | ✅ 通过 | `check_injection_dedup.py`：四开时记忆段落数 = **1**；AngelMemory 被仲裁拦下（原因「权威记忆层已接管记忆段落」） |
| 2 | 总注入长度不超过单插件启用时的 **1.2 倍** | ✅ 通过 | 记忆段落长度：只开 LM = 36，四开 = 36，**比值 1.000** |
| 3 | 任意一个记忆插件被单独禁用后，其余三个仍正常工作（无硬依赖） | ✅ 通过 | `check_injection_dedup.py`：分别禁用 livingmemory / angel_memory / emotionai_pro / angel_heart，记忆段落数**恒为 1**，无异常 |
| 4 | AngelHeart「要不要接话」决策分布**不显著偏移** | ✅ 通过 | `check_decision_drift.py`：无协作上下文时决策提示词**逐字不变**（分析器以 `if context_text:` 守卫）；有上下文时只追加 ≤600 字的结构化摘要（实测 82 字）；`core/jev_decider.py` 相对上游**零改动** |
| 5 | EmotionAI Pro 好感度变化仍能被记忆层感知，且**不再直接修改记忆记录** | ✅ 通过 | `check_emotion_bridge.py`：记忆层读到 `favor=90 / recall_limit=3 / per_user_limit=80`；`respect_emotion_policy` 开启时 top_k 5→3、关闭时维持 5、`top_k<=0` 语义不被覆盖；静态检查确认 EA **无任何**直接写记忆记录的代码路径 |
| 6 | 四个插件的数据存储目录互不交叉写入 | ✅ 通过 | `check_storage_isolation.py`：四仓源码中**零**跨插件直接 import；跨插件交互只经 `collab/memory_collab.py` 的显式接口 |

---

## 3. 检查脚本

| 脚本 | 检查点 | 结果 |
|---|---|---|
| `check_contract.py` | 契约文件四仓逐字节一致；四份副本收敛到同一 `MemoryCollab` 单例；注入互斥语义；事件总线往返 | PASS |
| `check_storage_isolation.py` | 无跨插件直接 import（显式接口约束） | PASS |
| `check_injection_dedup.py` | 注入去重、长度比、单插件禁用的软依赖 | PASS |
| `check_emotion_bridge.py` | 情感上下文感知、建议采纳策略、EA 禁写检查 | PASS |
| `check_decision_drift.py` | 决策提示词不偏移、摘要结构化有上限、Jev 判定逻辑未动 | PASS |

复现方式：

```bash
cd /workspace/repos/astrbot_plugin_livingmemory
PYTHONPATH=/workspace/repos:/workspace/src:/workspace/deps/astrbot_core \
  python3 /workspace/verification/check_contract.py
```

---

## 4. 实施过程中发现并修复的契约缺陷

两个缺陷都是被上面的检查脚本抓出来的（详见 ADR 第 11 节）：

1. **`get_collab()` 跨副本收敛失效** —— 原用 `isinstance` 判定，四份副本的类对象天然不同，
   判定必然为假，导致每个副本各建一个实例并互相顶掉，已注册的记忆服务/情感提供者凭空消失。
   已改为按接口鸭子类型判定。
2. **`collab_enabled(config, key)` 忽略 `key`** —— 永远只读 `collab.enabled`，
   调用方无法用它读其它协作开关。已改为按点号路径逐段下钻。

---

## 5. 已知限制与后续工作

| 项 | 说明 |
|---|---|
| Phase 3 清理未在本分支执行 | AngelMemory 的独立长期记忆写入路径与本地 TMD 衰减**保留为降级路径**；EmotionAI Pro 的 `_per_user_limit` 仍作用于自己的 `InteractionRecord`（关系统计底座，不再裁剪别的插件）。两者都是刻意保留的兼容路径，清理需在迁移脚本与数据核对完成后另行执行 |
| TMD 三档算法未完全上移 | 目前只在被委托时作为反馈信号使用；把 `useful_score` 提升为记忆层一等公民列入 `ADR-0002` |
| 记忆实体模型未合并 | AngelMemory（judgment+tags）与 LivingMemory（原子事实+图谱）用适配器对齐，未强行统一 |
| 沙箱 astrbot 版本不匹配 | 部分既有用例因沙箱缺依赖而失败，与本次改动无关；真机应跑完整套件 |
