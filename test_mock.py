# -*- coding: utf-8 -*-
"""
mock 回归测试：不调真实模型，验证 main.py 的：
- 调用顺序（JDParsed → MatchResult → Greeting → ResumeDiff）
- 后置校验 + 全部护栏：非法 id、同区重复、无实际改动、显示宽度增宽、
  丢开头标签、丢技术词、新增拔高词
跑法：python test_mock.py（离线，不耗 key，秒出）
"""
import os
import sys
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main


# 下面这几个都是 resume_blocks.json 里的原文（relative 到它判断），用于构造各护栏的 revised
class FakeLLM:
    """替身：with_structured_output 记录 schema，invoke 按 schema 返回预设对象。"""

    def __init__(self):
        self.calls = []
        self._schema = None

    def with_structured_output(self, schema):
        self._schema = schema
        self.calls.append(schema.__name__)
        return self

    def invoke(self, prompt):
        schema = self._schema
        if schema is main.MatchResult:
            return main.MatchResult(
                items=[
                    main.MatchItem(requirement="熟悉 FastAPI", evidence="简历后端条：熟悉 FastAPI", strength="强"),
                    main.MatchItem(requirement="5年以上经验", evidence="无", strength="缺失"),
                ],
                strongest=["FastAPI 异步接口实践", "NL2SQL 智能问数项目"],
            )
        if schema is main.Greeting:
            return main.Greeting(
                text="您好，看贵司在招 AI 应用开发，我基于 LangGraph 做过 NL2SQL 问数系统，简历这边整理好了，方便发您看下吗？",
                hook="NL2SQL 问数系统",
                reason="第一句点需求+匹配点，结尾诱导要简历",
            )
        if schema is main.ResumeDiff:
            return main.ResumeDiff(
                changes=[
                    # 1) 合法改动（应保留）：等宽精简
                    main.ResumeChange(
                        block_id="tech_backend",
                        revised="后端：熟悉 Python、FastAPI、asyncio、MySQL，具备异步接口与后台任务开发实践。",
                        basis="JD 要求 FastAPI 异步 → 简历后端条",
                    ),
                    # 2) 同区重复（应丢弃）
                    main.ResumeChange(block_id="tech_backend", revised="这条不该出现", basis="重复测试"),
                    # 3) 非法 id（应丢弃）
                    main.ResumeChange(block_id="不存在的id", revised="这条也不该出现", basis="非法测试"),
                    # 4) 无实际改动：revised == original（应丢弃）
                    main.ResumeChange(
                        block_id="tech_llm",
                        revised="LLM应用：具备 RAG、NL2SQL 应用实践，能够组织业务上下文，串联模型调用与结果交付。",
                        basis="空改动测试",
                    ),
                    # 5) 显示宽度增宽（应丢弃）
                    main.ResumeChange(
                        block_id="tech_agent",
                        revised="Agent：掌握 LangGraph、LangChain、DeepAgents，具备工作流编排、多智能体与工具调用实践，并核验模型输出。",
                        basis="加宽测试",
                    ),
                    # 6) 丢开头标签（应丢弃）
                    main.ResumeChange(
                        block_id="adv4",
                        revised="软件工程专业，本科在读，大三，可随时到岗；求职方向为 Python 后端 / AI 应用开发实习。",
                        basis="丢标签测试",
                    ),
                    # 7) 丢技术词（应丢弃）
                    main.ResumeChange(
                        block_id="tech_eng",
                        revised="工程化能力：熟悉 Git，了解 request_id、ContextVar、会话隔离与日志追踪。",
                        basis="丢词测试",
                    ),
                    # 8) 新增拔高词（应丢弃）
                    main.ResumeChange(
                        block_id="adv3",
                        revised="3. 精通异常处理与问题定位，通过 SQL 校验修正、会话和文件隔离，\n支持问数及研究流程的调试与交付。",
                        basis="拔高词测试",
                    ),
                ],
                missing=["5年以上经验"],
            )
        # 默认：JD 解析
        return main.JDParsed(
            title="AI 应用开发实习生",
            hard_requirements=["熟悉 FastAPI", "5年以上经验"],
            nice_to_have=["了解 LangGraph"],
            keywords=["FastAPI", "LangGraph", "RAG"],
            one_line="招一个能做 AI 应用后端的实习生",
        )


def test_pipeline():
    original_make = main._make_llm
    fake = FakeLLM()
    main._make_llm = lambda: fake

    jd = "招 AI 应用开发实习生，熟悉 FastAPI，5年以上经验，加分了解 LangGraph。"
    result = main.run(jd)

    # 产物结构
    assert "jd_parsed" in result
    assert "match" in result
    assert "greeting" in result
    assert "resume_diff" in result
    assert result["match"]["strongest"] == ["FastAPI 异步接口实践", "NL2SQL 智能问数项目"]
    assert result["resume_diff"]["missing"] == ["5年以上经验"]
    assert ("简历" in result["greeting"]["text"]) or ("发您" in result["greeting"]["text"])

    # 后置校验：8 条里只保留 1 条合法（tech_backend），其余 7 条按不同护栏丢弃
    changes = result["resume_diff"]["changes"]
    dropped = result["resume_diff"]["dropped"]
    assert len(changes) == 1, f"应只剩 1 条，实际 {len(changes)}"
    assert changes[0]["block_id"] == "tech_backend"
    assert changes[0]["location"] == "技术栈/后端"
    assert changes[0]["original"].startswith("后端：熟悉 Python")
    assert "FastAPI" in changes[0]["revised"]

    assert len(dropped) == 7, f"应丢弃 7 条，实际 {len(dropped)}"
    by_bid = {d["block_id"]: d["reason"] for d in dropped}
    assert by_bid["tech_backend"] == "同一区块重复改动"
    assert by_bid["不存在的id"] == "非法 block_id"
    assert by_bid["tech_llm"] == "无实际改动（revised 与原文相同）"
    assert "显示宽度比原文多" in by_bid["tech_agent"]
    assert "丢失/改写开头标签" in by_bid["adv4"]
    assert "丢失原文技术词" in by_bid["tech_eng"]
    assert "新增拔高词" in by_bid["adv3"]

    expected_order = ["JDParsed", "MatchResult", "Greeting", "ResumeDiff"]
    assert fake.calls == expected_order, f"调用顺序不符: {fake.calls}"

    main._make_llm = original_make

    print("调用顺序:", fake.calls)
    print("产物结构 OK")
    print(f"护栏全部通过：保留 {len(changes)} 条，正确丢弃 {len(dropped)} 条")
    for d in dropped:
        print(f"  - {d['block_id']}: {d['reason']}")
    print("\n[PASS] mock pipeline test OK")


if __name__ == "__main__":
    test_pipeline()