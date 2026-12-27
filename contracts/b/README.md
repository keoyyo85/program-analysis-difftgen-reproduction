# B 的 schema 提议（待与 A / 共享接口维护者协商，**尚未冻结**）

## 为什么不改 A 的冻结文件

`B_HANDOFF.md` 明确：`b-execution.schema.json` 只是暂定 mock 连接示例，`b.execution.v1` 的真实执行模型**本轮未冻结**；A 的 `contracts/*.schema.json` 与 `interfaces/a_contract.py` 已按 `A_V1_FREEZE.json` 冻结。因此 B **没有修改任何 A 冻结文件**，而是：

- 让真实输出**严格满足现有冻结 schema**：顶层恰好 6 个字段、`run_kind=real`、`case_kind=teaching|real`、`statistics_eligible=false`，每个结果项含 `candidate_id / execution_status / versions{before,patch,reference} / oracle{status,classification} / reduction{status}`；
- 把真实证据放在冻结 schema **未限制** 的 `results[i]` 内部（`versions` / `oracle` / `reduction` 下的扩展字段，以及新增的 `evidence`）；
- 在本目录给出提议 schema 和示例，供协商后再固定。

`modules/b/report.py::validate_execution_document` 会在每次写盘前按冻结 schema 的关键约束自检（顶层字段集合、版本常量、allOf 条件、结果项必填字段），测试 `test_frozen_top_level_is_exactly_six_fields` 覆盖该检查。

## 提议文件

| 文件 | 用途 |
|---|---|
| `b-execution.real.schema.json` | `b.execution.v1` + `run_kind=real` 的完整结果结构（JSON Schema 2020-12） |
| `examples/execution.real.example.json` | 真实运行的摘录（数值与哈希为真，路径用占位符） |

## 需要 A 确认的字段（协商清单）

1. **观测种类**：`return / exception / timeout / compile_error / infrastructure_error / not_configured`。异常与超时不是值；`value` 仅在 `return` 存在。
2. **布尔语义**：`versions.*.value=false` 是返回值；比较结论在 `oracle.behavior_difference.*_equal`（显式布尔或 `null`）。两者不得复用同一字段。
3. **oracle 三态**：`evaluated / not_evaluated / undetermined`；`classification` 五分类；`patch_verdict` 明确不含 `patch_correct`，未判定即为 `undetermined`。
4. **reference 可信依据**：`oracle.reference.{trusted, provenance, source_path, source_sha256}`，由 B 配置持有，A 产物里永远没有 reference。
5. **类隔离证据**：`versions.*.{source_sha256, class_sha256_from_disk, loaded_class_source, class_loading_verified, class_loading_violation}`，用于排除共用旧 class / classpath 串用。
6. **命令与日志**：`versions.*.{compile, runner_compile, run}` 记录命令文本、退出码、stdout/stderr、耗时、超时标志；`evidence.commands` / `evidence.log_paths` 做汇总索引。
7. **缩减**：`reduction.{original_input, final_input, property_preserved, budget, stop_reason, attempt_count, replays_are_real, reference_or_expected_answer_modified}`；完整逐次尝试在 `reduction/cand-*.json`。
8. **统计隔离**：顶层 `statistics_eligible` 恒 `false`；`evidence.statistics_exclusion_reason` 说明为何该 run 不进入检出率；批量统计仍由 C 负责。

## B 侧运行配置（不是共享契约）

`b.run.v1`（`configs/b/*.json`）完全由 B 持有，含三版本源码位置、依赖 jar 及哈希、目标方法/类加载、超时、oracle 可信依据、缩减预算与约束。A 不需要读取或校验它。

## 建议的后续流程

A 补齐范围内真实正例 → 三方确认上述字段 → 在**新的变更分支**冻结 `b.execution.real.v1` → B 按新配置跑真实新策略候选 → C 做批量实验与统计。
