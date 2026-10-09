# -*- coding: utf-8 -*-
"""
把 result.json 里的简历改动写回 DOCX（保版式，逐文本框、逐 run 改，不覆盖原模板）。

用法：python apply_changes.py <result.json> <模板.docx> [输出.docx]

安全设计：
- 只替换「old 字符串在某段落内完全匹配」的段落；匹配不到就跳过并报出来，绝不硬写。
- 每个区块原文在 DOCX 的 AlternateContent 里存两份（Choice+DrawingML、Fallback+VML），两处都改，保持渲染一致。
- 输出到新文件，默认不覆盖原模板。
"""
import json
import os
import shutil
import sys
import zipfile
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _para_text(p):
    """段落文本：w:t 拼接，w:br 记为换行符 \\n。"""
    out = []
    for node in p.iter():
        if node.tag == W + "t":
            out.append(node.text or "")
        elif node.tag == W + "br":
            out.append("\n")
    return "".join(out)


_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _replace_para_text(p, new_text):
    """按 \\n 重建段落的 t/br 结构：保留每个 run 的 rPr（字体/字号格式），
    把文字按行塞进第一个 run，行间用 br 分隔；其余 run 清空为无文字 run。
    行数 = new_text 的 \\n 分段数，故不会再出现「全文挤第一行 + 空行」。"""
    lines = new_text.split("\n")
    runs = p.findall(W + "r")
    if not runs:
        return
    for r in runs:
        for child in list(r):
            if child.tag != W + "rPr":
                r.remove(child)
    first = runs[0]
    for i, line in enumerate(lines):
        t = etree.SubElement(first, W + "t")
        t.text = line
        t.set(_XML_SPACE, "preserve")
        if i < len(lines) - 1:
            etree.SubElement(first, W + "br")


def apply_changes(docx_path, changes, out_path):
    shutil.copy2(docx_path, out_path)
    zin = zipfile.ZipFile(docx_path)
    with zin.open("word/document.xml") as f:
        root = etree.fromstring(f.read())
    paras = list(root.iter(W + "p"))
    texts = [_para_text(p) for p in paras]

    applied, skipped = [], []
    for ch in changes:
        old = ch.get("original", "")
        new = ch.get("revised", "")
        bid = ch.get("block_id", "?")
        if not old:
            skipped.append({"block_id": bid, "reason": "original 为空"})
            continue
        idxs = [i for i, t in enumerate(texts) if t == old]
        if not idxs:
            skipped.append({"block_id": bid, "reason": "原文在 DOCX 中未精确匹配"})
            continue
        for i in idxs:
            _replace_para_text(paras[i], new)
            texts[i] = new
        applied.append({"block_id": bid, "matches": len(idxs)})

    # 写回包（复制其余部件，替换 document.xml）
    xml_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "word/document.xml":
                zout.writestr(item, xml_bytes)
            else:
                zout.writestr(item, zin.read(item.filename))
    zin.close()

    return {"out": out_path, "applied": applied, "skipped": skipped}


def main():
    if len(sys.argv) < 3:
        print("用法: python apply_changes.py <result.json> <模板.docx> [输出.docx]")
        sys.exit(1)
    result_json = sys.argv[1]
    docx_in = sys.argv[2]
    docx_out = sys.argv[3] if len(sys.argv) > 3 else os.path.join(
        os.path.dirname(docx_in) or ".", "简历.docx"
    )

    data = json.load(open(result_json, encoding="utf-8"))
    changes = data["resume_diff"]["changes"]
    if not changes:
        print("没有可写回的改动，退出。")
        return

    report = apply_changes(docx_in, changes, docx_out)

    print("输出:", report["out"])
    print("成功写入", len(report["applied"]), "条：")
    for a in report["applied"]:
        print(f"  - {a['block_id']} (匹配 {a['matches']} 处)")
    if report["skipped"]:
        print("跳过", len(report["skipped"]), "条（未落地）：")
        for s in report["skipped"]:
            print(f"  - {s['block_id']}: {s['reason']}")


if __name__ == "__main__":
    main()