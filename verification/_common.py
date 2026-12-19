#!/usr/bin/env python3
import os
import sys

PLUGIN_NAMES = [
    'astrbot_plugin_livingmemory',
    'astrbot_plugin_angel_memory',
    'astrbot_plugin_angel_heart',
    'emotionai_pro',
]


def repo_roots():
    # 返回 {插件名: 仓库根目录} 映射。
    env = os.environ.get('COLLAB_REPOS', '').strip()
    if env:
        paths = [p for p in env.split(os.pathsep) if p]
        if len(paths) == len(PLUGIN_NAMES):
            return dict(zip(PLUGIN_NAMES, [os.path.abspath(p) for p in paths]))

    # 脚本位于 <repo>/verification/ -> 仓库根是上两级
    here = os.path.dirname(os.path.abspath(__file__))
    base = os.path.dirname(os.path.dirname(here))
    roots = {}
    for name in PLUGIN_NAMES:
        cand = os.path.join(base, name)
        roots[name] = cand if os.path.isdir(cand) else None
    if all(roots.values()):
        return roots

    # 回退：沙箱工作区布局
    fallback = {
        'astrbot_plugin_livingmemory': '/workspace/repos/astrbot_plugin_livingmemory',
        'astrbot_plugin_angel_memory': '/workspace/repos/astrbot_plugin_angel_memory',
        'astrbot_plugin_angel_heart': '/workspace/repos/astrbot_plugin_angel_heart',
        'emotionai_pro': '/workspace/src/emotionai_pro',
    }
    for k, v in fallback.items():
        if roots.get(k) is None:
            roots[k] = v
    return roots


def add_to_path(roots):
    # 把仓库根与它们的父目录都加进 sys.path。
    # 仓库根本身就是 python 包目录（astrbot_plugin_x / emotionai_pro），
    # 所以 import astrbot_plugin_x 时，sys.path 里必须放的是它的**父目录**。
    # 真实部署形态是 data/plugins/<plugin>/，父目录即 data/plugins。
    for root in roots.values():
        if not root:
            continue
        parent = os.path.dirname(os.path.abspath(root))
        for path in (parent, root):
            if path not in sys.path:
                sys.path.insert(0, path)
    try:
        add_astrbot_path(roots)
    except NameError:
        pass


def add_astrbot_path(roots):
    # 让 astrbot 运行时可被 import。
    # 真机上 astrbot 是安装好的，不需要这一步；离线验证时用 ASTRBOT_CORE
    # 环境变量或插件根同级的 astrbot_core 目录来补。
    try:
        import astrbot  # noqa: F401
        return
    except Exception:
        pass
    core = os.environ.get('ASTRBOT_CORE', '').strip()
    candidates = [core] if core else []
    for root in roots.values():
        if root:
            parent = os.path.dirname(os.path.abspath(root))
            candidates.append(os.path.join(parent, 'astrbot_core'))
    candidates.append('/workspace/deps/astrbot_core')
    for cand in candidates:
        if cand and os.path.isdir(cand) and cand not in sys.path:
            sys.path.insert(0, cand)
            break
    _patch_typing_override()


def _patch_typing_override():
    # Python 3.12 的 typing.override 在 3.11 上不存在。
    # AstrBot master 用了它，离线验证时补一个等价垫片。
    import typing

    if hasattr(typing, 'override'):
        return

    def override(func):
        return func

    typing.override = override
