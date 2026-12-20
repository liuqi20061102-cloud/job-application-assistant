# AI 岗位匹配与任务管理系统

**Python · SQLite · JavaScript**　[架构与表结构](docs/architecture.md) · [状态机](docs/state-machine.md) · [测试报告](docs/test-report.md) · [并发实验](backend/verify_process.py)

同一岗位可能出现在不同会话里。如果一个窗口已经执行了任务，另一个窗口还能领取吗？如果窗口在操作后断开，服务端没收到回执，又该怎么恢复？这个个人项目把岗位筛选、材料生成和执行结果分开记录，避免把一次点击当成执行成功。

个人使用记录覆盖 **1,094 个去重岗位**。[统计 SQL](docs/usage.sql) 只按岗位 ID 计数。公开版使用虚构任务和本地页面，保留任务管理服务与生成校验，省去真实网站操作、账号、简历和沟通记录。

## 核心验证

| 场景 | 处理方式 | 本地实测 |
| --- | --- | --- |
| 多个进程抢同一任务 | SQLite 写事务内检查资格，只有条件更新一行才放行 | [4 进程 × 100 轮，每轮 1 次成功](results/process.txt) |
| 同一进程并发领取 | 互斥锁保护共享连接，状态条件阻止重复领取 | [8 线程，每轮 16 次请求，100 轮通过](results/thread.txt) |
| 执行后回执丢失 | 重启标为待核对，禁止盲目重试 | [模拟进程退出、重复回执、写锁冲突](backend/verify_process.py) |
| 生成内容偏离履历 | 按声明绑定经历编号与原文片段，在对应范围校验数字和技术词，失败后重试一次 | [后端回归记录](results/backend.txt) |

## 在本机验证

从仓库根目录运行，实测 Python 3.12。PDF 相关测试需要可嵌入的中文字体，如系统没有默认字体，请设置环境变量 `BOSS_RESUME_FONT` 指向中文 TTF 或 TTC 文件。

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
python -B verify_claim.py
python -B verify_process.py
```

测试使用临时 SQLite 库、模拟模型与本地 HTTP 服务，无需 API 密钥或招聘网站账号。不要用 Python 的 `-O` 参数关闭断言。

可选演示：在同一目录运行 `python -m assistant.server --demo`，打开 <http://127.0.0.1:8765>，点击“添加演示岗位”。结束时按 Ctrl+C。演示数据写入本地 `backend/data/demo`。

## 源码入口

- [Store.claim 与回执处理](backend/assistant/store.py#L304) 控制谁可以执行任务，以及什么情况下必须等待确认。
- [岗位条件判断](backend/assistant/targeting.py) 处理否定条件、经验要求、地点与可实习时长。
- [生成与事实校验](backend/assistant/pipeline.py#L266) 按声明检查对应经历的技术词和数字。[归因校验复盘](docs/evidence-validation.md) 说明跨项目借词的修正及边界。[失败用例](backend/tests/test_targeting.py) 覆盖岗位要求被误写为个人经历等场景。
- [HTTP 服务](backend/assistant/server.py) 使用 Python 标准库 ThreadingHTTPServer。[测试](backend/tests/test_core.py#L391) 验证 503、500 和日志脱敏。
- [早期材料生成工具](MATERIALS.md) 和 [Skill](SKILL.md) 保留原有使用方式。后端仅复用其中需要的离线校验、提示词和 DOCX 写回函数。

项目由 AI 辅助开发。多进程连接隔离和故障注入实验是整理公开版时补充的验证。个人历史记录来自先前的本地版本。
