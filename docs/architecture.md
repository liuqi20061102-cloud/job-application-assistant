# 系统架构与表结构

[返回首页](../README.md) · [任务状态](state-machine.md) · [实测结果](test-report.md)

```mermaid
flowchart LR
    UI["本地演示页"] --> API["Python HTTP 服务"]
    API --> T["岗位条件与匹配"]
    T --> G["生成草稿并核对依据"]
    G --> S["SQLite 任务表"]
    API --> C["领取与结果回执"]
    C <--> S
    S --> M["待核对列表"]
    M --> UI
```

单机应用需要在重启后还原任务，SQLite 能把动作状态和配额预留放进同一个事务。生成模型的网络请求不占用领取事务。接口层使用线程处理请求，后台材料准备用独立线程池。

| 表 | 关键约束 | 用途 |
|---|---|---|
| jobs | id 主键，(job_id, hr_id) 唯一 | 同一岗位可以有多条会话，业务去重另按 job_id 判断 |
| actions | id 主键，(application_id, kind) 唯一 | 待执行任务、状态与回执 |
| messages | (application_id, event_id) 唯一 | 合并重复同步的消息事件 |
| send_reservations | action_id 主键 | 在领取成功的事务里记录当天额度 |
| settings | key 主键 | 暂停标志和本地配置 |

[建表与启动恢复](../backend/assistant/store.py#L45) · [API 路由及错误处理](../backend/assistant/server.py#L174)

## 一次生成失败如何处理

模型可能把岗位里“需要某技术”改写成“我已掌握某技术”。流程要求返回岗位原文片段和经历声明映射，每项声明绑定单个经历 ID 与来源原文，再在该片段内检查技术词、数字和夸大词。把失败原因交给模型重试一次，第二次失败的文案不进入执行队列。有限规则无法保证语义完全正确，仍需人工核对。

[原文与证据检查](../backend/assistant/evidence.py#L38) · [生成回归测试](../backend/tests/test_targeting.py)

[经历归因复盘与限制](evidence-validation.md) 记录了跨经历借词的复现、修正和生成语义仍需人工判断的范围。
