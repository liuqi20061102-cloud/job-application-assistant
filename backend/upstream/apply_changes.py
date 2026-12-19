"""将已校验的段落替换写入 DOCX 副本。"""
import shutil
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
