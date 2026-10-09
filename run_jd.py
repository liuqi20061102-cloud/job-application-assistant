# -*- coding: utf-8 -*-
"""
便捷入口：跑当前目录下最新的 jd_*.txt，结果写入 result.json（UTF-8）。
用法：把 JD 存成 jd_xxx.txt 放本目录，然后  python run_jd.py
也可：python run_jd.py <jd文件路径> <输出json路径>
"""
import glob
import json
import os
import sys

# Windows 控制台默认 GBK，这里把 stdout/stderr 切成 UTF-8，避免 print 中文乱码
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import main  # noqa: E402


def _pick_jd() -> str:
    if len(sys.argv) > 1:
        return sys.argv[1]
    cands = sorted(glob.glob(os.path.join(_HERE, "jd_*.txt")), key=os.path.getmtime, reverse=True)
    if not cands:
        raise SystemExit("没找到 jd_*.txt，请把 JD 存成该命名的文件放到本目录，或作为参数传入")
    return cands[0]


if __name__ == "__main__":
    jd_path = _pick_jd()
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(_HERE, "result.json")

    with open(jd_path, encoding="utf-8") as f:
        jd = f.read()

    print("JD 文件:", os.path.basename(jd_path), "字符数:", len(jd))
    result = main.run(jd)

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("DONE ->", os.path.basename(out_path))
    print("招呼语:", result["greeting"]["text"])
    print("改动条数:", len(result["resume_diff"]["changes"]), "缺失项:", len(result["resume_diff"]["missing"]))
