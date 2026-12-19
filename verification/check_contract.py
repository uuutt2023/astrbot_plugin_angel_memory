#!/usr/bin/env python3
"""检查点 1：契约文件在四仓之间逐字节一致，且进程内收敛为同一单例。"""
import hashlib, importlib.util, os, sys

from _common import repo_roots as _repo_roots, add_to_path as _add_to_path  # noqa: E402

ROOTS = _repo_roots()
REPOS = {
    'livingmemory': ROOTS['astrbot_plugin_livingmemory'],
    'angel_memory': ROOTS['astrbot_plugin_angel_memory'],
    'angel_heart': ROOTS['astrbot_plugin_angel_heart'],
    'emotionai_pro': ROOTS['emotionai_pro'],
}
REL = os.path.join("collab", "memory_collab.py")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location("collab_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    digests = {}
    mods = {}
    for name, root in REPOS.items():
        p = os.path.join(root, REL)
        if not os.path.exists(p):
            print("MISSING", name, p)
            return 1
        digests[name] = sha(p)
        mods[name] = load(name, p)

    uniq = set(digests.values())
    for name, d in digests.items():
        print("  sha256 %-14s %s" % (name, d[:16]))
    if len(uniq) != 1:
        print("FAIL: 契约文件在四仓之间不一致")
        return 1
    print("PASS: 契约文件四仓逐字节一致")

    collabs = [m.get_collab() for m in mods.values()]
    if len(set(id(c) for c in collabs)) != 1:
        print("FAIL: 四个副本未收敛到同一单例 ->", [id(c) for c in collabs])
        return 1
    print("PASS: 四个副本收敛到同一 MemoryCollab 单例")

    # 契约自检：注入互斥
    class Req:
        pass
    r = Req()
    m = mods["livingmemory"]
    assert m.claim_memory_injection(r, "livingmemory") is True
    assert m.claim_memory_injection(r, "angel_memory") is False
    assert m.memory_injection_owner(r) == "livingmemory"
    print("PASS: 注入互斥语义正确")

    # 契约自检：事件总线往返
    class Ev:
        def __init__(self):
            self.d = {}
        def set_extra(self, k, v):
            self.d[k] = v
        def get_extra(self, k, default=None):
            return self.d.get(k, default)
    ev = Ev()
    ctx = m.MemoryContext(provider="livingmemory", fragments=[m.MemoryFragment(content="x")], injected=True)
    m.publish_memory_context(ev, ctx)
    back = m.read_memory_context(ev)
    assert back is not None and back.fragments[0].content == "x"
    print("PASS: 事件总线往返正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
