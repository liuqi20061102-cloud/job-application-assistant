---
name: job-application-assistant
description: 根据岗位 JD 和用户提供的真实经历，组织岗位解析、证据匹配、文案生成与结果校验。支持预览与本地脚本演示。
---

# 岗位材料生成工作流

用户提供岗位 JD，并要求分析匹配点、生成沟通文案或调整简历时，使用这份工作流。它约定每一步需要的输入、输出和失败处理，方便在不同 AI 编程或对话工具中复用。

## 输入

- 岗位 JD 原文。
- 用户确认的经历素材，每段附稳定编号，例如 project-a、project-b。
- 已确认的毕业年份、每周到岗天数和实习时长。缺失字段留空。
- 需要调整的简历段落及其编号。原模板保留副本。

仅使用当前任务提供的素材，不预置姓名、届别、联系方式或到岗日期。岗位里的技术要求单独记录，不能充当用户做过该技术的证据。

## 执行步骤

1. 解析 JD，提取具体任务、硬性条件和加分项，保留相关原文。
2. 建立匹配表，每一行包含岗位要求、经历编号、支撑片段和匹配程度，缺项注明待补充。
3. 生成两到三句沟通文案，先说明关注的具体任务，再给出一项有依据的实践，最后提出便于回复的下一步。通常控制在 65—80 个字符，上限 100 个字符，不补写未确认的开始日期。
4. 输出文案时同时给出 jd_focus、evidence_ids 和 evidence_claims。jd_focus 引用 4—24 个字符的 JD 具体任务原文，evidence_ids 引用实际使用的经历编号，evidence_claims 将各项个人声明关联到单个编号和该段落的连续原文 source_quote。不同项目分别列声明，避免把技术词或数字移到其他经历。
5. 逐项校验原文片段、编号、正文位置，并在各自证据片段内检查技术词、数字与能力表述。失败后附上具体原因，重新生成一次。第二次仍失败就保留失败原因供人工处理。
6. 如需改写简历，按 block_id 输出原文、改写文本和依据。提交前检查原有技术词、标签及版式约束，输出预览与改动对照。

## 输出约定

先提供岗位与经历匹配表，再提供沟通文案和依据。调整简历时另给出逐段改动对照。对未确认的技能、数字或条件保留问题清单，不自动补全。

对话工具执行本文件时按以上步骤逐项检查。脚本模式中的确定性校验由 [Pipeline.greeting](backend/assistant/pipeline.py#L266) 和 [guard_changes](backend/assistant/pipeline.py) 完成，包括有限重试。规则检查的范围以代码为准，语义是否贴切仍需阅读预览。

## 本地演示

从仓库根目录执行以下命令。演示使用虚构岗位和资料，不需要外部模型密钥。点击“添加演示岗位”后可查看材料与任务状态，按 Ctrl+C 停止服务。

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m assistant.server --demo
```

打开 <http://127.0.0.1:8765>。演示数据仅写入本地 backend/data/demo。正式模型调用由 [Model](backend/assistant/pipeline.py) 从环境变量加载配置，个人资料由本地页面维护。

## 实现与验证

| 环节 | 实现 | 验证 |
| --- | --- | --- |
| JD 解析与素材匹配 | [数据模型和提示词](backend/upstream/main.py) | [流程测试](backend/tests/test_core.py) |
| 文案生成、证据校验与重试 | [生成流水线](backend/assistant/pipeline.py#L266) | [事实和文案校验测试](backend/tests/test_targeting.py) |
| 简历段落改写检查 | [guard_changes](backend/assistant/pipeline.py) | [改写边界测试](backend/tests/test_core.py) |
| 已校验段落写回 DOCX | [写回函数](backend/upstream/apply_changes.py) | 模板及目标段落由用户在本地提供 |

[后端测试记录](results/backend.txt) · [任务状态机](docs/state-machine.md) · [项目首页](README.md)

[跨经历归因的修正与限制](docs/evidence-validation.md) 说明单来源兼容格式、多来源声明映射以及中文语义仍需人工阅读的边界。
