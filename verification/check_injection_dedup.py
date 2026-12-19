#!/usr/bin/env python3
"""检查点 C：四插件同开时记忆段落不重复；总长度不膨胀；单插件禁用后仍可用。

驱动的是各仓**真实**的协作门控函数（AM 的注入仲裁、AH 的决策上下文、
EA 的情感发布），不是重写的模拟逻辑。
"""
import asyncio, importlib, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakes import FakeEvent, FakeRequest, FakeMemoryService, FakeEmotionProvider  # noqa: E402
from _common import repo_roots as _repo_roots, add_to_path as _add_to_path  # noqa: E402

ROOTS = _repo_roots()
LM_ROOT = ROOTS['astrbot_plugin_livingmemory']
AM_ROOT = ROOTS['astrbot_plugin_angel_memory']
AH_ROOT = ROOTS['astrbot_plugin_angel_heart']
EA_ROOT = ROOTS['emotionai_pro']

_add_to_path(ROOTS)

from astrbot_plugin_livingmemory.collab import memory_collab as CONTRACT  # noqa: E402
from astrbot_plugin_angel_memory.core.collab import bridge as am_bridge    # noqa: E402
from astrbot_plugin_angel_heart.core.collab import decision_context as ah_ctx  # noqa: E402

MEM_MARK = '<memories>'


class FakePartText:
    def __init__(self, text):
        self.text = text

    def mark_as_temp(self):
        return self


def reset_collab():
    c = CONTRACT.get_collab()
    c.reset()
    return c


def count_memory_paragraphs(req):
    return req.all_text().count(MEM_MARK)


def memory_paragraph_len(req):
    text = req.all_text()
    total = 0
    for chunk in text.split(MEM_MARK)[1:]:
        total += len(chunk.split('</memories>')[0])
    return total


def lm_inject(req, event, service):
    collab = CONTRACT.get_collab()
    collab.register_memory_service(service)
    collab.set_injection_owner('livingmemory')
    if not CONTRACT.claim_memory_injection(req, 'livingmemory'):
        return False
    body = '\n'.join('- ' + f.content for f in service.fragments)
    req.extra_user_content_parts.append(
        FakePartText(MEM_MARK + '\n' + body + '\n</memories>'))
    ctx = CONTRACT.MemoryContext(provider='livingmemory',
                                 fragments=list(service.fragments),
                                 injection_text=body, injected=True)
    CONTRACT.publish_memory_context(event, ctx)
    return True


def am_inject(req, event):
    # AM 的许可函数内部已经申请了注入权，这里不能再 claim 一次
    # （第二次 claim 必然失败，会把「允许」误判成「拒绝」）。
    allowed, reason = am_bridge.resolve_memory_paragraph_permission(req)
    if not allowed:
        return False, reason
    req.contexts.append({'role': 'user',
                         'content': MEM_MARK + '\n- am memory\n</memories>',
                         '_no_save': True})
    return True, ''


async def run():
    fails = []
    svc_frags = [CONTRACT.MemoryFragment(id='m%d' % i, content='事实 %d' % i)
                 for i in range(5)]

    # ---------- 场景 1：四插件同开 ----------
    reset_collab()
    req, event = FakeRequest(), FakeEvent()
    svc = FakeMemoryService(svc_frags)
    emo = FakeEmotionProvider()
    CONTRACT.get_collab().register_emotion_provider(emo)
    ectx = await emo(event)
    CONTRACT.publish_emotion_context(event, ectx)

    lm_ok = lm_inject(req, event, svc)
    provider = ah_ctx.DecisionContextProvider(config_manager=None)
    digest = await provider.collect(event=event, query='测试问题')
    am_ok, am_reason = am_inject(req, event)

    n = count_memory_paragraphs(req)
    print('  [四插件同开] 记忆段落数 = %d | LM 注入 = %s | AM 注入 = %s (%s)'
          % (n, lm_ok, am_ok, am_reason))
    if n != 1:
        fails.append('四插件同开时记忆段落数应为 1，实际 %d' % n)
    if am_ok:
        fails.append('四插件同开时 AngelMemory 不应注入记忆段落')
    if len(digest) > 700:
        fails.append('决策摘要过长: %d' % len(digest))
    if MEM_MARK in digest:
        fails.append('决策摘要里出现了记忆原文标记（会造成二次注入）')
    quad_len = memory_paragraph_len(req)

    # ---------- 场景 2：只开 LM ----------
    reset_collab()
    req2 = FakeRequest()
    lm_inject(req2, FakeEvent(), FakeMemoryService(svc_frags))
    single_len = memory_paragraph_len(req2)
    ratio = (quad_len / single_len) if single_len else 1.0
    print('  [只开 LM] 记忆段落长度 = %d | 四开 = %d | 比值 = %.3f'
          % (single_len, quad_len, ratio))
    if ratio > 1.2:
        fails.append('记忆段落长度膨胀: 比值 %.3f > 1.2' % ratio)

    # ---------- 场景 3：软依赖（逐个禁用） ----------
    for disabled in ('livingmemory', 'angel_memory', 'emotionai_pro', 'angel_heart'):
        reset_collab()
        r, e = FakeRequest(), FakeEvent()
        s = FakeMemoryService(svc_frags)
        if disabled != 'livingmemory':
            lm_inject(r, e, s)
        else:
            CONTRACT.get_collab().set_injection_owner('angel_memory')
        if disabled != 'angel_memory':
            a_ok, _ = am_inject(r, e)
        else:
            a_ok = True
        cnt = count_memory_paragraphs(r)
        print('  [禁用 %-14s] 记忆段落数 = %d' % (disabled, cnt))
        if cnt != 1:
            fails.append('禁用 %s 后记忆段落数应为 1，实际 %d' % (disabled, cnt))

    return fails


def main():
    fails = asyncio.run(run())
    if fails:
        print('FAIL:')
        for f in fails:
            print('  -', f)
        return 1
    print('PASS: 注入去重 / 长度比 / 软依赖全部通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
