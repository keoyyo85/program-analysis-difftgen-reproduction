# 安全补丁的差分与回归评估

给定一份 Java 补丁，如何找到它漏修的输入，或证明它误拒了原本合法的输入？本项目从修改条件提取边界，生成候选输入，在三个独立的 JVM 中比较修复前版本、候选版本与可信参考实现。发现回归后，可以缩短输入并生成可重放的 JUnit 测试。

## 一个可复现的例子

在 Apache Commons IO 的路径解析样例中，人工候选补丁拒绝所有单字符主机名。原测试类的 37 项检查全部通过。追加测试揭示了两种不同的结果。

| 输入 | 修复前 | 候选 | 官方修复 | 判定 |
| --- | ---: | ---: | ---: | --- |
| `//./a` | 4 | −1 | −1 | 正确修复 |
| `//a/a` | 4 | −1 | 4 | 功能回归 |

返回值表示路径前缀长度，−1 表示拒绝。完整运行会将第二条反例缩短为 `//a/`，再用独立回放验证差异。

## 快速开始

需要 Git、Python 3.11+ 和 JDK 8。将当前终端的 JAVA_HOME 指向 JDK 8，并把其 bin 目录加入 PATH。首次准备需要联网，下载的依赖按固定哈希校验。

```bash
git clone --recurse-submodules https://github.com/keoyyo85/program-analysis-difftgen-reproduction.git
cd program-analysis-difftgen-reproduction
python scripts/prepare_evaluate.py --dependencies-only
python -m modules.c.evaluate --output work/run01 --cases regression --seeds 14101 --modes full --budget 12 --skip-reduction
```

每次指定新的输出目录。去掉 `--skip-reduction` 可执行缩减和 JUnit 回放。先检查 `work/run01/rows.json` 中的运行状态，再看 `regression-14101/full/` 下的 analysis.json 和 execution.json。缺少可信参考时保留未知状态。

```bash
python -m unittest discover -s tests/evaluate
```

## 本地评估 Agent

完成依赖准备后，在项目根目录运行以下命令。

```bash
python -m modules.c.agent --case regression --output work/agent01
```

[Agent](modules/c/agent.py) 采用本地规则选择下一步，无需模型服务。可选样例包括人工变体 `regression`、`incomplete`、官方对照 `upstream` 和缺少可靠参考的 `unknown-oracle`。使用 `--seed` 指定种子，默认为 14101。

1. 先用 full 策略执行最多 12 条候选。核对执行状态、类加载记录、参考可信度及逐条判定与汇总是否一致。
2. 仅在执行完整且未检出时，追加一轮 adaptive，最多 24 条。两轮可能包含相同输入，每轮限时 240 秒。
3. 发现反例就记录输入与三个版本的返回值。参考不足时返回 unknown。预算耗尽只表示本轮未检出。

打开输出目录中的 `report.md` 查看结论，`agent.json` 保存决策步骤、执行命令和反例。Agent 默认跳过缩减，需要 JUnit 回放时使用上方完整评估入口。Agent 运行结果与下方固定预算基准分开统计。

## 读取结果

终端按样例、策略、种子显示执行状态、输入数量和错误观测数。上面的快速示例在固定种子下会得到 `completed inputs=12 findings=2`。两个输入暴露的是同一个人工补丁的问题。

| 文件 | 用途 |
| --- | --- |
| `rows.json` | 核对每轮是否完成、参考是否可靠、是否检出错误 |
| `summary.json` | 分开统计支持范围、失败、超时与未知 |
| `result.csv` | 按种子和模式比较耗时与检出结果 |
| `run.json` | 查看运行参数、环境与端到端耗时 |

命令退出码 1 表示执行失败或超时，2 表示参数或输出目录不合法。退出码 0 仍需查看逐行状态，尤其是 `unknown` 和 `unsupported`。重复运行时更换输出目录，避免覆盖原记录。

## 设计与实验

- [补丁分析](modules/a) 使用 Eclipse JDT 提取局部条件和参数关联，结合修改前后的阈值构造边界输入。生成阶段不读取参考结果。
- [执行与判定](modules/b) 检查类加载来源，区分正常返回、异常、超时和构建失败。缩减只保留能重现相同判定的输入。
- [实验入口](modules/c/evaluate.py) 统一候选预算、种子及统计。原版 [DiffTGen](https://github.com/qixin5/DiffTGen) 作为独立基线保留，详见 [Lang_51 复现记录](outputs/reproduction/README.md)。

[45 轮记录](benchmarks/runs.csv)覆盖同一个安全问题的两个人工错误变体、一个官方对照、三个种子和五种配置。每轮预算 36 条。完整策略与邻近先行均检出 6/6 次，首次检出位置的中位数由第 8 条提前到第 3 条。该结果仅反映本组样例的执行顺序收益。单个正确对照不足以估计总体误报率。

[汇总数据](benchmarks/summary.csv) · [实验图](benchmarks/curves.png) · [样例来源](cases/real/vul4j14/provenance) · [第三方说明](THIRD_PARTY.md)

## MCP 访问策略差分评估

[AgentGuard](agentguard/README.md) 将差分与回归评估方法用于 MCP 工具访问控制。它用同一批请求比较当前配置、候选策略与标注预期，区分新增误拦截和已有偏差。历史记录只用于观察行为变化，不作为正确性判据。

该模块独立运行，无需 Java 或 DiffTGen。进入 agentguard 目录后按模块说明启动，在「策略评估」中新建草稿即可预览变更。
