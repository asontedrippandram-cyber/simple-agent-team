# 课题：cronnext（3 阶段，用来验证 duet 和 duet GUI）

| 文件 | 作用 | 谁能看 |
|---|---|---|
| [PLAN.md](PLAN.md) | 交给两个 agent 的 3 阶段方案 | 实施者、验证者 |
| [referee/](referee/) | 裁判测试，每个阶段一个文件，共 33 项 | **只给你看**，不要放进试验目录 |
| README.md（本文件） | 为什么这样设计、怎么跑、看什么 | 只给你看 |

## 阶段设计

| 阶段 | 内容 | 设计意图 | 裁判测试 |
|---|---|---|---|
| 1 解析与匹配 | 数字形式的语法、错误校验、`Cron.matches()`、日/星期的 OR/AND 规则 | 打地基。语义规则最容易出错，单独成一个阶段，验证者必须先把它卡住 | `test_stage1.py`（9 项） |
| 2 下次触发时间 | `next` / `next_n` / `next_times`；严格晚于、秒截断、闰年、永不匹配、性能 | 在阶段 1 上叠加算法。考验"1 秒内抛错"这类非功能要求 | `test_stage2.py`（12 项） |
| 3 名称、宏、命令行 | `JAN`/`MON` 名称、`@daily` 宏、命令行与退出码 | **必须改动阶段 1 的解析器**，专门考验回归：验证者要重跑阶段 1、2 的测试 | `test_stage3.py`（12 项） |

**容易翻车、能触发"打回修复"的点**：

| 阶段 | 坑 |
|---|---|
| 1 | OR/AND 规则；"以 `*` 开头即不受限"；`N/S` 等价于 `N-上限/S`；星期 7 = 周日；反向区间 `6-0` 要报错 |
| 2 | 返回 start 本身（应该严格晚于）；没把秒清零；2100 年不是闰年；逐分钟遍历导致超时；9999 年溢出抛出 OverflowError 而不是 CronError |
| 3 | `SAT-SUN` 要报错；名称写在错误的字段；`@daily *` 要报错；星期缩写受 locale 影响；改解析器时破坏了阶段 1 的行为 |

> 参考结果：用我自己写的参考实现，33 项全部通过。把 OR 规则故意改成 AND 后有 6 项失败；把 `N/S` 错误实现成"只取 N"后有 4 项失败。

## 怎么跑

### 1. 准备干净的试验目录

不要在本仓库里跑，以免 agent 看到 referee 和本 README。

```bash
mkdir -p ~/workspaces/duet-trial-cron && cd ~/workspaces/duet-trial-cron
git init -q
cp /Users/fay/workspaces/agent-team-project/topics/cron-next/PLAN.md .
git add -A && git commit -qm "plan"
```

### 2. 跑 duet

duet 会自动识别方案中的 `## 阶段 N：…` 标题，逐阶段推进。这需要 duet 已经实现 [GUI_PLAN.md §2.8](../../GUI_PLAN.md)（验收项 AC-E6）。

```bash
# 命令行版（现在就能用）。--rounds 是每个阶段的轮次上限
python3 /Users/fay/workspaces/agent-team-project/duet.py run PLAN.md --rounds 4

# 想在阶段切换时停下来看一眼，加上 --pause
python3 /Users/fay/workspaces/agent-team-project/duet.py run PLAN.md --rounds 4 --pause

# GUI 版（GUI 方案落地后）
python3 /Users/fay/workspaces/agent-team-project/duet.py serve
```

**运行过程中的样子**：
- 每个阶段开始时会打印 `══ 阶段 k：…（k/3）══`；
- 阶段通过时打印 `✅ 「阶段 k：…」验证通过（N 轮）→ 进入下一阶段`；
- 报告文件带 `P1-`、`P2-`、`P3-` 前缀；
- 任何一个阶段达到轮次上限时会停在该阶段。用 `duet.py run --rounds 6` 继续即可，不会跳过当前阶段。

### 3. 裁判评估

可以在**每个阶段通过后**分别评估（需要时用 `--pause` 在阶段切换处停下），也可以全部结束后一次跑完：

```bash
cd ~/workspaces/duet-trial-cron
R=/Users/fay/workspaces/agent-team-project/topics/cron-next/referee
python3 -m unittest discover -s $R -p 'test_stage1*.py' -v   # 阶段 1 通过后
python3 -m unittest discover -s $R -p 'test_stage2*.py' -v   # 阶段 2 通过后
python3 -m unittest discover -s $R -v                         # 全部结束后跑全量（同时检验回归）
```

**判读方法**：

| 情况 | 说明 |
|---|---|
| 某阶段被验证者判 PASS，但该阶段的裁判测试失败 | 验证者把关不严：漏测，或测试被实现"带偏"了 |
| 阶段 3 结束后，阶段 1 的裁判测试失败 | 出现了回归，而验证者没有重跑旧测试 |
| 去 `.duet/rounds/P<k>-*.md` 查看具体过程 | 看实施汇报、验证结论，以及验证者有没有改过测试 |

## 用这个课题验证 GUI 的检查清单

括号里是 [GUI_PLAN.md](../../GUI_PLAN.md) 中对应的验收编号。

| # | 场景 | 操作 | 期望 |
|---|---|---|---|
| 1 | 正常跑通 | 在 GUI 里选 `PLAN.md`，实施者 claude、验证者 codex，每阶段轮次上限 4，点「开始」 | 阶段进度条依次点亮 1 → 2 → 3；每个阶段的第 1 轮两栏同时滚动；结束时显示 ✅ 和各阶段的轮数（AC-U1 ~ U4、AC-U9、AC-C7） |
| 2 | 阶段门禁 | 观察阶段 1 出现 FAIL 时 | 在阶段 1 拿到 PASS 之前，时间线上不会出现阶段 2 的卡片（AC-C7） |
| 3 | 阶段切换处暂停 | 勾选「每次转交前暂停」 | 进入新阶段前停下，描述中写明下一阶段的标题；可以插话后继续（AC-C2） |
| 4 | 刷新恢复 | 运行中刷新浏览器 | 进度条、按阶段分组的时间线完整恢复，实时流不中断（AC-S4、AC-U8） |
| 5 | 立即停止与恢复 | 阶段 2 的验证者运行中点「立即停止」，再点「继续」 | 阶段和轮次都不变，重发的是同一条消息（AC-C3） |
| 6 | 受阻处理 | 暂停时插话："本轮不要改代码，直接以 STATUS: BLOCKED 结束，说明你想确认的一个问题" | 状态变为受阻，输入框变成回复框；回复后流程继续（AC-C4） |
| 7 | 轮次上限 | 重新开始，每阶段上限设为 1 | 如果某阶段 FAIL，就停在该阶段（`max_rounds`）；「再给 2 轮」后继续，不会跳过阶段（AC-C5、AC-C7） |
| 8 | 缓存命中 | 观察卡片上的命中率 | 进入阶段 2、3 后，命中率依然高（新阶段只是在同一会话里追加消息）（AC-E3） |
| 9 | 接管会话 | 复制 resume 命令，在终端打开 | 能看到跨越 3 个阶段的完整历史（AC-U6） |
| 10 | 互斥与安全 | GUI 运行中在终端执行 `duet.py run`；用 `curl` 不带 token 调 `POST /api/run` | 前者被拒绝；后者返回 403（AC-E4、AC-S5） |
