# -*- coding: utf-8 -*-
"""比较当前发布目录与上一版清单，生成 files.json 与只含变动文件的增量补丁 zip。

用法：python make_patch.py <out目录> <files.json输出> <patch.zip输出> [上一版tag] [上一版files.json]
"""
import hashlib
import json
import os
import sys
import zipfile


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    out_dir = sys.argv[1]
    manifest_out = sys.argv[2]
    patch_out = sys.argv[3]
    prev_tag = sys.argv[4] if len(sys.argv) > 4 else ""
    prev_manifest = sys.argv[5] if len(sys.argv) > 5 else ""

    files = {}
    for root, _, names in os.walk(out_dir):
        for n in names:
            if n.lower().endswith(".pdb"):
                continue
            p = os.path.join(root, n)
            rel = os.path.relpath(p, out_dir).replace("\\", "/")
            files[rel] = sha256_of(p)

    prev = {}
    if prev_manifest and os.path.exists(prev_manifest):
        try:
            with open(prev_manifest, "r", encoding="utf-8") as f:
                prev = json.load(f)
        except Exception as exc:  # noqa: BLE001
            print("读取上一版清单失败：%s" % exc)

    changed = sorted([r for r, h in files.items() if prev.get(r) != h])
    removed = sorted([r for r in prev if r not in files])

    with open(manifest_out, "w", encoding="utf-8") as f:
        json.dump(files, f, indent=1, sort_keys=True, ensure_ascii=False)

    raw = 0
    with zipfile.ZipFile(patch_out, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in changed:
            src = os.path.join(out_dir, rel.replace("/", os.sep))
            if not os.path.exists(src):
                continue
            z.write(src, rel)
            raw += os.path.getsize(src)

    print("文件总数 %d，上一版 %d，变动 %d（原始 %d KB），缺失 %d，上一版 tag=%s"
          % (len(files), len(prev), len(changed), raw // 1024, len(removed), prev_tag or "无"))
    for rel in changed[:30]:
        print("  * %s" % rel)


if __name__ == "__main__":
    main()
