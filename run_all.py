# -*- coding: utf-8 -*-
"""
一键复用入口：JD → 招呼语 + 微调简历 + 写回 DOCX + 回读校验。

用法：
    python run_all.py                 # 自动取本目录最新的 jd_*.txt
    python run_all.py <jd文件> [输出docx]

依赖（单一 Python 环境即可）：langchain-openai + lxml（本项目 .venv 已齐）。
完整跑法见 SKILL.md「方式 B」。
"""
import glob
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

# Windows 控制台默认 GBK，切 UTF-8 避免中文乱码
for _s in (sys.stdout, sys.stderr):
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

from main import run  # noqa: E402
from apply_changes import apply_changes  # noqa: E402
from verify_result import para_texts  # noqa: E402

TEMPLATE = os.path.join(_HERE, "resume", "resume_template.docx")
# 打包结果统一放到这里（可按需改路径）
PACK_ROOT = r"D:\针对简历的优化"


def _pick_jd():
    if len(sys.argv) > 1:
        return sys.argv[1]
    cands = sorted(glob.glob(os.path.join(_HERE, "jd_*.txt")), key=os.path.getmtime, reverse=True)
    if not cands:
        raise SystemExit("没找到 jd_*.txt：请把 JD 存成该命名的文件放到本目录，或作为参数传入")
    return cands[0]


def _out_docx(jd_path):
    # 固定输出名「简历.docx」（可传第二参数覆盖）
    if len(sys.argv) > 2:
        return sys.argv[2]
    return os.path.join(_HERE, "resume", "简历.docx")


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _check_br_layout(template, out_docx):
    """兜底格式检查：对比模板与输出 DOCX 的段落级换行(br)数，验证手动分行未被破坏。"""
    import zipfile
    from lxml import etree

    def br_profile(path):
        z = zipfile.ZipFile(path)
        root = etree.fromstring(z.read("word/document.xml"))
        z.close()
        return [sum(1 for _ in p.iter(_W + "br")) for p in root.iter(_W + "p")]

    a, b = br_profile(template), br_profile(out_docx)
    if a == b:
        return True, []
    diffs = [(i, x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y]
    return False, diffs


def _job_name(jd_path):
    """从 JD 文件名提取岗位名：jd_浙江上佰_AI研发实习生.txt → 浙江上佰"""
    stem = os.path.basename(jd_path)
    if stem.lower().endswith(".txt"):
        stem = stem[:-4]
    if stem.startswith("jd_"):
        stem = stem[3:]
    for sep in ("_", "-", " ", "："):
        if sep in stem:
            stem = stem.split(sep)[0]
            break
    return stem or "未命名岗位"


def _write_report(folder, result, job):
    """生成可读的投递报告.md：招呼语 + 匹配 + 改动 + 缺失。"""
    lines = [f"# 投递报告：{job}", ""]
    g = result["greeting"]
    lines += ["## 招呼语", "", g["text"], "",
              f"(长度 {g['length']}，retried={g.get('retried', False)})", ""]
    m = result.get("match", {})
    lines += ["## 匹配情况", ""]
    for it in m.get("items", []):
        lines.append(f"- **{it['requirement']}**：{it['evidence']}（{it['strength']}）")
    lines.append("")
    if m.get("strongest"):
        lines += ["### 最强匹配点", ""]
        for s in m["strongest"]:
            lines.append(f"- {s}")
        lines.append("")

    diff = result["resume_diff"]
    changes = diff["changes"]
    lines += [f"## 简历改动（{len(changes)} 条落地）", ""]
    for c in changes:
        lines += [f"### {c['block_id']}（{c['location']}）",
                  f"- 原文：{c['original']}",
                  f"- 改后：{c['revised']}",
                  f"- 依据：{c['basis']}", ""]
    dropped = diff.get("dropped", [])
    if dropped:
        lines += ["## 被护栏拦下（未落地）", ""]
        for d in dropped:
            lines.append(f"- {d['block_id']}：{d['reason']}")
        lines.append("")
    if diff.get("missing"):
        lines += ["## 缺失项（诚实标注）", ""]
        for x in diff["missing"]:
            lines.append(f"- {x}")
        lines.append("")

    with open(os.path.join(folder, "投递报告.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def _pack_result(jd_path, result, out_docx):
    """把本次投递结果收进 PACK_ROOT/<岗位名>/ 文件夹。"""
    import shutil
    job = _job_name(jd_path)
    folder = os.path.join(PACK_ROOT, job)
    os.makedirs(folder, exist_ok=True)

    # 1) 简历（有改动用微调版，无改动放原模板）
    src = out_docx if os.path.exists(out_docx) else TEMPLATE
    shutil.copy2(src, os.path.join(folder, "简历.docx"))
    # 2) 招呼语
    with open(os.path.join(folder, "招呼语.txt"), "w", encoding="utf-8") as f:
        f.write(result["greeting"]["text"] + "\n")
    # 3) JD 原文
    with open(jd_path, encoding="utf-8") as f:
        jd_text = f.read()
    with open(os.path.join(folder, "JD原文.txt"), "w", encoding="utf-8") as f:
        f.write(jd_text)
    # 4) 报告
    _write_report(folder, result, job)
    return folder


def main():
    jd_path = _pick_jd()
    with open(jd_path, encoding="utf-8") as f:
        jd = f.read()
    print("==================== 一键复跑 ====================")
    print("JD:", os.path.basename(jd_path), f"({len(jd)} 字)")

    result = run(jd)
    out_docx = _out_docx(jd_path)
    out_json = os.path.join(_HERE, "result.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    g = result["greeting"]
    print("\n【招呼语】", g["text"])
    print(f"  (长度 {g['length']}，retried={g.get('retried', False)})")

    diff = result["resume_diff"]
    changes = diff["changes"]
    dropped = diff.get("dropped", [])
    print(f"\n【简历改动】{len(changes)} 条落地、{len(dropped)} 条被护栏拦下")
    for c in changes:
        print(f"  • [{c['block_id']}] {c['location']}")
        print(f"      原文: {c['original']}")
        print(f"      改后: {c['revised']}")
    if dropped:
        print("  被护栏丢弃：")
        for d in dropped:
            print(f"      - {d['block_id']}: {d['reason']}")
    if diff["missing"]:
        print(f"\n【匹配不上的要求】{len(diff['missing'])} 项：")
        for m in diff["missing"]:
            print(f"  - {m}")

    if changes:
        report = apply_changes(TEMPLATE, changes, out_docx)
        print(f"\n【写回】{os.path.basename(report['out'])}")
        print(f"  成功 {len(report['applied'])} 条：")
        for a in report["applied"]:
            print(f"    - {a['block_id']} (匹配 {a['matches']} 处)")
        for s in report["skipped"]:
            print(f"    跳过 {s['block_id']}: {s['reason']}")

        texts = para_texts(out_docx)
        all_ok = True
        print("\n【回读校验】")
        for ch in changes:
            no = texts.count(ch["original"])
            nn = texts.count(ch["revised"])
            ok = (no == 0 and nn == 2)
            all_ok &= ok
            print(f"  {ch['block_id']:14s} original剩{no}处 revised现{nn}处 -> {'OK' if ok else 'FAIL'}")
        print("\n>>> ALL_LANDED <<<" if all_ok else "\n>>> SOME_FAILED <<<")

        lay_ok, diffs = _check_br_layout(TEMPLATE, out_docx)
        if lay_ok:
            print("\n【格式检查】手动分行(br)结构与模板一致 ✓ 版式无损")
        else:
            print(f"\n【格式检查】⚠️ {len(diffs)} 处段落换行结构变化（索引: 模板br数→输出br数）：")
            for idx, x, y in diffs[:10]:
                print(f"  段落#{idx}: {x} -> {y}")
    else:
        print("\n【写回】0 条改动，跳过写回（模板保持原样）。")

    print(f"\n结果 JSON：{out_json}")

    folder = _pack_result(jd_path, result, out_docx)
    print(f"\n【打包】投递结果已整理到：{folder}")
    print("  包含：简历.docx / 招呼语.txt / 投递报告.md / JD原文.txt")


if __name__ == "__main__":
    main()