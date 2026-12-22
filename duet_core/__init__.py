"""duet_core — duet 的实现包：极简双 agent 协作编排（实施者 × 验证者）。

  * 零依赖：Python >= 3.9 标准库。
  * 零侵入：不给 agent 装 hook / MCP / 改系统提示；只调用各 CLI 的无头模式
    (claude -p / codex exec / agy -p / opencode run / gemini -p)，并用它们原生的会话续接 (resume)。
  * 缓存友好：每个角色一条长期会话，每轮只追加一条新消息，消息里不放时间戳等易变内容。

流程：
  第 1 轮：实施者按方案开发  ∥  验证者只看方案独立编写验收测试   (并行)
  之后：   实施汇报 → 验证者跑测试出结论 → FAIL 则结论回给实施者修复 → ... 直到 PASS 或达到轮次上限

模块划分：
  common     常量、异常与通用小工具
  locking    运行互斥锁
  adapters   各 CLI 的无头模式适配器（claude / codex / agy / opencode / gemini）
  state      配置、方案解析与任务状态文件
  gitops     改动追踪用的 git 快照与 diff（不触碰用户的分支、暂存区、stash）
  events     事件总线、控制台输出与人机交互
  engine     实施者 × 验证者的协作流程
  cli        命令行子命令
  projects   项目注册表、环境探测、方案与配置管理、日志与历史读取
"""

__version__ = "0.1.0"
