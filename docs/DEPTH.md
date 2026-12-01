# 业务模块与运行边界

## 功能模块

| 模块 | 业务模块 | 功能 | 核心代码 | 单元测试 |
|---|---|---|---|---|
| M1 | pickup_intake | 解析请求、约束与可检索词 | `src/liftshare/pickup_intake/interpretation.py` | `tests/test_pickup_intake.py` |
| M2 | lift_events | 按发布时钟选择当前版本 | `src/liftshare/lift_events/selection.py` | `tests/test_lift_events.py` |
| M3 | vehicle_windows | 编制候选与来源证据 | `src/liftshare/vehicle_windows/ranking_signals.py` | `tests/test_vehicle_windows.py` |
| M4 | lift_capacity | 过滤不符合执行约束的记录 | `src/liftshare/lift_capacity/restrictions.py` | `tests/test_lift_capacity.py` |
| M5 | route_diversity | 择优与明确降级 | `src/liftshare/route_diversity/ordering.py` | `tests/test_route_diversity.py` |
| M6 | loading_sheet | 产出操作回执并汇总 | `src/liftshare/loading_sheet/outcome.py` | `tests/test_loading_sheet.py` |

## 退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| TRAP-45 | 组合字符、全角符号与 Emoji 混排 | 重写前后无法定位原文 | 保留原文 Unicode 区间 | `src/liftshare/pickup_intake/service.py` | `tests/test_pickup_intake.py::TestRequest::test_unicode_offsets` |
| TRAP-42 | 未来记录已到达但还未生效 | 提前参与结果 | 在读视图和候选来源按事件时间裁剪 | `src/liftshare/lift_events/selection.py` | `tests/test_lift_events.py::TestEdition::test_future_record_is_absent_at_query_time` |
| TRAP-26 | 旧游标与新游标竞争发布 | 覆盖当班变更 | 事务内对比游标并拒绝旧写入 | `src/liftshare/lift_events/service.py` | `tests/test_lift_events.py::TestEdition::test_stale_publication_is_rejected` |
| TRAP-54 | 规则或档案切换后复用旧检索结果 | 用旧来源生成新回执 | 当前来源摘要与可见列表共同标识，发布和回滚重算 | `src/liftshare/lift_events/selection.py` | `tests/test_lift_events.py::TestEdition::test_version_replay_restores_old_index` |
| TRAP-43 | 召回源空集 | 除零或误发一个兜底条目 | 明确零覆盖与空召回 | `src/liftshare/vehicle_windows/service.py` | `tests/test_vehicle_windows.py::TestCandidate::test_empty_corpus_remains_defined` |
| TRAP-23 | 临时限制结束时刻 | 相邻窗口被重复禁用 | 使用半开窗口 | `src/liftshare/lift_capacity/contracts.py` | `tests/test_lift_capacity.py::TestGate::test_half_open_control_window` |
| TRAP-19 | 全局和单记录限制同时命中 | 规则顺序改变处理结果 | 统一按阶段过滤并对结果归因 | `src/liftshare/lift_capacity/service.py` | `tests/test_lift_capacity.py::TestGate::test_overlapping_rules_are_order_independent` |
| TRAP-53 | 长短和空查询混合批请求 | 候选统计相互影响 | 独立计算候选和排序证据 | `src/liftshare/loading_sheet/service.py` | `tests/test_loading_sheet.py::TestWorkflow::test_online_and_separate_batch_agree` |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。
