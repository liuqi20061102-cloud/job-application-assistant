# 任务状态与恢复

[代码](../backend/assistant/store.py#L304) · [故障实验](../backend/verify_process.py)

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> claimed: 更新一行并提交
    claimed --> confirmed: 回执有成功证据
    claimed --> uncertain: 结果不明或服务重启
    uncertain --> pending: 人工核实未执行
    uncertain --> confirmed: 人工核实已执行
    confirmed --> [*]
```

仅展示主要自动领取路径，人工处理简历有单独入口。任务状态与岗位会话状态分别存储。人工已接管的会话收到迟到回执时只补记录，保留接管状态。

## 为什么还要数据库事务

RLock 能保护同一个 Store 的共享连接，但不同进程各有自己的锁。单条条件更新能防止两个请求领走同一个动作，却无法单独保护同一岗位不同联系人对应的两行动作。公开版在读取岗位与配额前执行 BEGIN IMMEDIATE，把检查、状态变化和额度预留放入同一写事务。

```sql
UPDATE actions SET state='claimed', updated_at=?
WHERE id=? AND state='pending';
```

只有影响一行且提交成功才交给执行方。写锁超时会抛出数据库错误，任务保持原状态，调用方可在锁释放后重新请求。代价是多个写入者会排队。

## 公开版修正了什么

原实现每次构造 Store 都把执行中的任务转为待核对。第二个工作进程刚启动，就可能误判第一个进程崩溃。现在由协调端在旧进程都已停止时初始化并恢复一次，工作进程用 `Store(root, recover=False)` 连接。测试会在首批任务还处于执行中时再启动两个进程，检查原有状态是否保留。

这是单机、单协调端的约定。多个协调端同时启动、分布式租约及外部操作恰好执行一次均不在保证范围内。外部操作与本地事务之间存在时间差，回执丢失后先禁止重领，再由人工依据外部记录判断。
