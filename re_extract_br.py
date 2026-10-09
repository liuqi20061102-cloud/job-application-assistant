# -*- coding: utf-8 -*-
"""把含手动换行(w:br)的区块 text 改为用 \n 表示换行，回写 resume_blocks.json。
依据 DOCX 真实 br 位置，逐字一致，不动单行区块。"""
import json
import zipfile
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TMPL = r"D:\代码\job-application-assistant\resume\resume_template.docx"
BLOCKS = r"D:\代码\job-application-assistant\resume\resume_blocks.json"


def p_concat(p):
    return "".join(t.text or "" for t in p.iter(W + "t"))


def p_with_nl(p):
    out = []
    for node in p.iter():
        if node.tag == W + "t":
            out.append(node.text or "")
        elif node.tag == W + "br":
            out.append("\n")
    return "".join(out)


def main():
    z = zipfile.ZipFile(TMPL)
    root = etree.fromstring(z.read("word/document.xml"))
    z.close()

    nl_map = {}
    for p in root.iter(W + "p"):
        c = p_concat(p)
        if not c:
            continue
        nl = p_with_nl(p)
        if "\n" in nl:
            nl_map[c] = nl

    data = json.load(open(BLOCKS, encoding="utf-8"))
    changed = []
    for b in data["blocks"]:
        nl = nl_map.get(b["text"])
        if nl:
            old_br = b["text"].count("\n")
            new_br = nl.count("\n")
            b["text"] = nl
            changed.append((b["id"], new_br))

    json.dump(data, open(BLOCKS, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"更新 {len(changed)} 个含换行的区块：")
    for cid, brs in changed:
        print(f"  {cid}: {brs} 处换行")


if __name__ == "__main__":
    main()