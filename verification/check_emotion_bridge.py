#!/usr/bin/env python3
"""检查点 D：EmotionAI Pro 的好感度变化能被记忆层感知，且不直接改记忆记录。"""
import asyncio, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakes import FakeEvent, FakeRequest, FakeMemoryService  # noqa: E402
from _common import repo_roots as _repo_roots, add_to_path as _add_to_path  # noqa: E402

_add_to_path(_repo_roots())

from astrbot_plugin_livingmemory.collab import memory_collab as CONTRACT  # noqa: E402
from astrbot_plugin_livingmemory.core.event_handler_modules import memory_recall as lm_recall  # noqa: E402


class FakeConfig:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class FakeHandler:
    """只借用 _apply_emotion_recall_limit 这个纯函数。"""

    def __init__(self, values):
        self.config_manager = FakeConfig(values)


def main():
    fails = []
    ev = FakeEvent()

    # 1) 情感上下文能通过事件总线被记忆层读到
    ctx = CONTRACT.EmotionContext(available=True, favor=90, intimacy=40,
                                  stage='恋人', mood='开心', bias='positive',
                                  recall_limit=3, write_threshold_delta=1,
                                  per_user_limit=80)
    CONTRACT.publish_emotion_context(ev, ctx)
    got = CONTRACT.read_emotion_context(ev)
    if got is None or got.favor != 90:
        fails.append('记忆层读不到情感上下文（favor 期望 90）')
    else:
        print('  [感知] 记忆层读到 favor=%d recall_limit=%d per_user_limit=%d'
              % (got.favor, got.recall_limit, got.per_user_limit))

    # 2) 默认不采纳情感建议（保持既有行为）
    h = FakeHandler({'collab.respect_emotion_policy': False})
    k = lm_recall.MemoryRecall._apply_emotion_recall_limit(h, 5, got)
    print('  [采纳策略=关] top_k 5 ->', k)
    if k != 5:
        fails.append('respect_emotion_policy 关闭时应沿用原 top_k，实际 %d' % k)

    # 3) 开启后采纳建议条数
    h2 = FakeHandler({'collab.respect_emotion_policy': True})
    k2 = lm_recall.MemoryRecall._apply_emotion_recall_limit(h2, 5, got)
    print('  [采纳策略=开] top_k 5 ->', k2)
    if k2 != 3:
        fails.append('respect_emotion_policy 开启时应采用 recall_limit=3，实际 %d' % k2)

    # 4) top_k<=0 的既有语义不被情感建议覆盖
    k3 = lm_recall.MemoryRecall._apply_emotion_recall_limit(h2, 0, got)
    print('  [关闭自动召回] top_k 0 ->', k3)
    if k3 != 0:
        fails.append('top_k<=0 的既有语义被覆盖，实际 %d' % k3)

    # 5) 没有情感上下文时沿用原值
    k4 = lm_recall.MemoryRecall._apply_emotion_recall_limit(h2, 7, None)
    if k4 != 7:
        fails.append('无情感上下文时应沿用原 top_k，实际 %d' % k4)

    # 6) 情感插件不得直接写记忆记录
    import subprocess
    res = subprocess.run(
        ['grep', '-rn', 'memory_service.write\\|register_memory_service\\|MemoryService',
         _repo_roots()['emotionai_pro'], '--include=*.py',
         '--exclude-dir=tests', '--exclude-dir=collab',
         '--exclude-dir=verification'],
        capture_output=True, text=True)
    if res.stdout.strip():
        print('  [禁写检查] EmotionAI Pro 命中：')
        for line in res.stdout.strip().splitlines()[:5]:
            print('     ', line)
        fails.append('EmotionAI Pro 出现了直接写记忆记录的代码路径')
    else:
        print('  [禁写检查] EmotionAI Pro 未直接写记忆记录 OK')

    if fails:
        print('FAIL:')
        for f in fails:
            print('  -', f)
        return 1
    print('PASS: 情感上下文感知 / 建议采纳 / 禁写检查全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
