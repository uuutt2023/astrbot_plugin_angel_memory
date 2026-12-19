#!/usr/bin/env python3
import asyncio, os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakes import FakeEvent, FakeMemoryService, FakeEmotionProvider  # noqa: E402
from _common import repo_roots as _repo_roots, add_to_path as _add_to_path  # noqa: E402

_add_to_path(_repo_roots())

from astrbot_plugin_angel_heart.core.collab import decision_context as ah_ctx  # noqa: E402
from astrbot_plugin_livingmemory.collab import memory_collab as CONTRACT  # noqa: E402

AH_ROOT = _repo_roots()['astrbot_plugin_angel_heart']

CONVERSATIONS = []
CONVERSATIONS.append([{'role': 'user', 'content': '今天好累啊'}])
CONVERSATIONS.append([{'role': 'user', 'content': '你还记得我上次说的那个项目吗'}])
CONVERSATIONS.append([{'role': 'user', 'content': '哈哈哈'}])
CONVERSATIONS.append([{'role': 'user', 'content': '帮我看看这个报错'}])
CONVERSATIONS.append([{'role': 'user', 'content': '晚安'}])

FAVS = ['深色模式', '手冲咖啡', '周末爬山', '安静的环境', '粤语']


async def main():
    fails = []
    CONTRACT.get_collab().reset()
    provider = ah_ctx.DecisionContextProvider(config_manager=None)

    # ---------- 1) 无协作上下文：提示词逐字不变 ----------
    empty_ctx = await provider.collect(event=FakeEvent(), query='测试')
    print('  [无上下文] collect() ->', repr(empty_ctx))
    if empty_ctx != '':
        fails.append('没有记忆/情感服务时 collect() 应返回空串，实际 %r' % empty_ctx)
    if ah_ctx.build_decision_context('', '') != '':
        fails.append('两段摘要都为空时 build_decision_context() 应返回空串')

    src = open(os.path.join(AH_ROOT, 'core/llm_analyzer.py'), encoding='utf-8').read()
    if 'if context_text:' not in src:
        fails.append('分析器缺少空摘要保护，提示词可能被改动')
    else:
        print('  [空摘要保护] 分析器以 if context_text: 守卫，提示词逐字不变 OK')

    # ---------- 2) 有协作上下文：结构化且有上限 ----------
    CONTRACT.get_collab().reset()
    frags = []
    for i in range(5):
        frags.append(CONTRACT.MemoryFragment(
            id='m%d' % i, content='用户偏好 %d：喜欢 %s' % (i, FAVS[i])))
    svc = FakeMemoryService(frags)
    CONTRACT.get_collab().register_memory_service(svc)
    CONTRACT.get_collab().register_emotion_provider(FakeEmotionProvider())

    lengths = []
    for conv in CONVERSATIONS:
        ev = FakeEvent()
        digest = await provider.collect(event=ev, query=ah_ctx.build_query(conv))
        lengths.append(len(digest))
        if len(digest) > 600:
            fails.append('决策摘要超上限: %d > 600' % len(digest))
        if '<memories>' in digest or '</memories>' in digest:
            fails.append('决策摘要混入记忆原文标记，会造成二次注入')
        if digest and ('可用记忆' not in digest):
            fails.append('决策摘要不是结构化文本: %r' % digest[:60])
    print('  [有上下文] 五组对话摘要长度 =', lengths, '| 上限 600')
    if max(lengths) == 0:
        fails.append('有记忆服务时摘要仍为空，协作链路未生效')

    # ---------- 3) Jev 决策后端未被改动 ----------
    roots = subprocess.run(['git', '-C', AH_ROOT, 'rev-list', '--max-parents=0', 'HEAD'],
                           capture_output=True, text=True).stdout.strip().splitlines()
    base = roots[-1] if roots else ''
    diff = subprocess.run(['git', '-C', AH_ROOT, 'diff', base, '--', 'core/jev_decider.py'],
                          capture_output=True, text=True).stdout
    if diff.strip():
        fails.append('core/jev_decider.py 被改动（判定逻辑应保持原样）')
        print(diff[:400])
    else:
        print('  [判定逻辑] core/jev_decider.py 相对上游零改动 OK')

    if fails:
        print('FAIL:')
        for f in fails:
            print('  -', f)
        return 1
    print('PASS: 决策输入不偏移 / 摘要结构化有上限 / 判定逻辑未动')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
