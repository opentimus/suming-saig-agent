#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 武汉海辞科技有限公司
"""校验并打包江小数 WorkBuddy 插件。"""

import argparse
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ".codebuddy-plugin/plugin.json"
SKILL = "skills/wuhan-rag"
SOURCE = f"{SKILL}/references/武汉十座老建筑.md"


def check_source():
    entries = re.split(r"^### +", (ROOT / SOURCE).read_text(encoding="utf-8"), flags=re.M)[1:]
    if len(entries) != 10:
        raise SystemExit("资料应包含十座建筑")
    for i, entry in enumerate(entries, 1):
        if not entry.startswith(f"{i}. ") or not all(
            re.search(rf"^\*\*{key}\*\*：[ \t]*\S", entry, re.M) for key in ("故事", "出处")
        ):
            raise SystemExit(f"请检查第 {i} 条的编号、故事和出处")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="指定 zip 路径")
    parser.add_argument("--list", action="store_true", help="只列出打包文件")
    parser.add_argument("--skip-checks", action="store_true", help="跳过资料内容校验")
    args = parser.parse_args()

    manifest = json.loads((ROOT / MANIFEST).read_text(encoding="utf-8"))
    name, version = manifest.get("name"), manifest.get("version")
    if not name or name != manifest.get("agentName") or not version:
        raise SystemExit("请检查 plugin.json 的 name、agentName 和 version")
    if manifest.get("skills") != [f"./{SKILL}"] or manifest.get("agents") != [f"./agents/{name}.md"]:
        raise SystemExit("请检查 plugin.json 的技能和智能体路径")

    files = [MANIFEST, f"agents/{name}.md", f"{SKILL}/SKILL.md", SOURCE,
             manifest.get("avatar", ""), "tools/pack_expert.py", "README.md", "LICENSE", "NOTICE"]
    sources = {}
    for path in files:
        source = (ROOT / path).resolve()
        if not source.is_file() or ROOT not in source.parents or source.relative_to(ROOT).as_posix() != path:
            raise SystemExit(f"无效的打包路径：{path}")
        sources[path] = source
    if not args.skip_checks:
        check_source()
    if args.list:
        print(*files, sep="\n")
        return

    filename = re.sub(r"[^A-Za-z0-9._-]", "-", f"{name}-{version}.zip")
    out = (args.out or ROOT / "dist" / filename).expanduser().resolve()
    if out in sources.values():
        raise SystemExit("输出路径不能覆盖源文件")
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "w") as archive:
        for path, source in sources.items():
            archive.write(source, path, ZIP_STORED if path.endswith(".png") else ZIP_DEFLATED)
    print(f"已生成 {out}（{len(files)} 个文件）")


if __name__ == "__main__":
    main()
