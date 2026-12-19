#!/usr/bin/env python3
import os, sys

from _common import repo_roots  # noqa: E402

_ROOTS = repo_roots()
REPOS = {
    'livingmemory': (_ROOTS['astrbot_plugin_livingmemory'], 'astrbot_plugin_livingmemory'),
    'angel_memory': (_ROOTS['astrbot_plugin_angel_memory'], 'astrbot_plugin_angel_memory'),
    'angel_heart': (_ROOTS['astrbot_plugin_angel_heart'], 'astrbot_plugin_angel_heart'),
    'emotionai_pro': (_ROOTS['emotionai_pro'], 'emotionai_pro'),
}

PREFIXES = ['from astrbot_plugin_livingmemory', 'import astrbot_plugin_livingmemory',
            'from astrbot_plugin_angel_memory', 'import astrbot_plugin_angel_memory',
            'from astrbot_plugin_angel_heart', 'import astrbot_plugin_angel_heart',
            'from emotionai_pro', 'import emotionai_pro']


def main():
    bad = 0
    for name, (root, pkg) in REPOS.items():
        for other_name, (_, other_pkg) in REPOS.items():
            if other_name == name:
                continue
            needles = ['from ' + other_pkg, 'import ' + other_pkg]
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in ('.git', '__pycache__')]
                for fn in filenames:
                    if not fn.endswith('.py'):
                        continue
                    p = os.path.join(dirpath, fn)
                    rel = os.path.relpath(p, root)
                    if (rel.startswith('docs/') or rel.startswith('tests/')
                            or rel.startswith('verification/')):
                        continue
                    try:
                        lines = open(p, encoding='utf-8').read().splitlines()
                    except Exception:
                        continue
                    for i, line in enumerate(lines, 1):
                        s = line.strip()
                        if not (s.startswith('from ') or s.startswith('import ')):
                            continue
                        for nd in needles:
                            if s.startswith(nd) and not s.startswith(nd + '.collab'):
                                print('  CROSS-IMPORT ' + name + ' -> ' + other_pkg + ' : ' + rel + ':' + str(i))
                                bad += 1
                                break
    if bad:
        print('FAIL: 发现跨插件直接 import')
        return 1
    print('PASS: 无跨插件直接 import（跨插件交互只走 collab/memory_collab.py）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
