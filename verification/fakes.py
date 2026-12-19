#!/usr/bin/env python3
"""跨插件验证用的轻量替身（不依赖 astrbot 运行时）。"""

import sys


class FakeEvent:
    def __init__(self, umo='group:12345', sender='u1'):
        self.unified_msg_origin = umo
        self._sender = sender
        self._extra = {}

    def get_sender_id(self):
        return self._sender

    def set_extra(self, key, value):
        self._extra[key] = value

    def get_extra(self, key, default=None):
        return self._extra.get(key, default)


class FakePart:
    def __init__(self, text):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


class FakeRequest:
    def __init__(self):
        self.contexts = []
        self.extra_user_content_parts = []
        self.system_prompt = ''
        self.prompt = ''

    def all_text(self):
        parts = [getattr(p, 'text', '') for p in (self.extra_user_content_parts or [])]
        parts += [str(c.get('content', '')) for c in (self.contexts or []) if isinstance(c, dict)]
        return '\n'.join(x for x in parts if x)


class FakeMemoryService:
    """模拟 LivingMemory 提供的权威记忆服务。"""

    def __init__(self, fragments=None):
        self.fragments = list(fragments or [])
        self.recall_calls = []
        self.write_calls = []
        self.consolidate_calls = 0
        self.fail_recall = False
        self.fail_write = False

    async def recall(self, *, query='', scope='', persona_id='', k=5, event=None):
        self.recall_calls.append({'query': query, 'scope': scope, 'k': k})
        if self.fail_recall:
            raise RuntimeError('boom')
        return list(self.fragments[:k])

    async def write(self, *, content='', scope='', persona_id='', source='', metadata=None, event=None):
        self.write_calls.append({'content': content, 'source': source})
        if self.fail_write:
            raise RuntimeError('boom')
        return 'mem-1'

    async def consolidate(self, *, event=None):
        self.consolidate_calls += 1
        return {'decayed': 1, 'cleaned': 0}


class FakeEmotionProvider:
    def __init__(self, favor=70, intimacy=20, stage='恋人', mood='平静'):
        self.favor = favor
        self.intimacy = intimacy
        self.stage = stage
        self.mood = mood
        self.calls = 0

    async def __call__(self, event=None):
        self.calls += 1
        mod = sys.modules.get('collab_contract')
        if mod is None:
            return None
        return mod.EmotionContext(
            available=True, favor=self.favor, intimacy=self.intimacy,
            stage=self.stage, mood=self.mood, bias='positive',
            recall_limit=5, write_threshold_delta=1, per_user_limit=80)
