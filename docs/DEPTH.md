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
| M7 | confirmation | 含糊指代的确认回执、单差别追问与答复复核 | `src/liftshare/confirmation/ambiguity.py` | `tests/test_confirmation.py` |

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
| TRAP-61 | “那边的柜子”同时在品类与楼栋上含糊 | 一次问两个差别、越权档案充数 | 每轮只出一个维度的问题；选项只取 `resolve` 已按角色过滤的可见档案，越权相关档案仅计 `excluded_unauthorized_count` | `src/liftshare/confirmation/ambiguity.py` | `tests/test_confirmation.py::TestConfirmationReceipt::test_turn_one_returns_single_question_receipt_with_evidence` |
| TRAP-62 | 几种解读会派出不同家具 | 答复前提前出具装车单 | 首轮只返回 `confirmation-required` 回执；各解读的装车结果仅作证据，不经过 `seal_receipt` 签单 | `src/liftshare/confirmation/service.py` | `tests/test_confirmation.py::TestConfirmationReceipt::test_turn_one_returns_single_question_receipt_with_evidence` |
| TRAP-63 | 等待答复期间选中委托被撤回/限制/改权 | 旧选项被静默复用并签单 | 答复轮按当前读视图复核选项（撤回、失效时段、角色可见性、生效限制），失败抛 `ConfirmationRefused`，HTTP 409 返回 `signing-refused` | `src/liftshare/confirmation/service.py` | `tests/test_confirmation.py::TestConfirmationAnswer::test_withdrawn_selected_commission_refuses_signing` |
| TRAP-64 | 品类、楼栋双轴都分叉且时间紧张 | 问错轴导致多等一轮错过上门 | 按各轴对装车签名的分离度、答案取值数与 `remaining_seconds`/往返时长选择唯一问题轴，并在 `strategy` 给出时间压力证据 | `src/liftshare/confirmation/ambiguity.py` | `tests/test_confirmation.py::TestConfirmationReceipt::test_fewer_answer_values_break_tie_after_loading_separation` |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。

## M7 确认回执对话

`POST /load-plan` 在 `text` 命中指示指代（默认词表：那边/那里/这边/这里/那个/这个/over there/that 等）且存在至少两个有权查看的相关家具候选时，首轮返回 `status: "confirmation-required"` 的确认回执，而不是装车单：

- `question` 只有一个问题，`dimension` 为 `category`（品类）、`building`（楼栋）或 `furniture`（具体家具）；`options` 是可选委托（含 `option_id`、品类、楼栋、该解读的 `loading` 装车结果与 `remaining_seconds`），`facet_choices` 是该维度的取值与计数。
- `interpretations` 给出每个候选意思对应的装车状态、派出家具 id、剩余秒数与截止时刻；`strategy` 给出各轴分离度、选择原因、`time_pressure` 与一轮/两轮是否来得及。
- 答复在同一会话以正整数 `turn`（下一轮）提交：`answer` 可为 `{"option_id": "..."}`、`{"dimension": "building", "value": "3号楼"}`、裸选项 id/标签字符串，或顶层 `option_id`。维度取值唯一命中时直接签单；仍命中多个时只再问一个差别。
- 答复通过当前读视图复核：选中委托已被 `withdraw` 变更移除、超出有效时段、对当前角色不可见或命中生效限制时，返回/抛出 `signing-refused`（HTTP 409，`code` 为 `commission-withdrawn`、`commission-not-active`、`option-not-visible` 或 `commission-on-hold`），不签发装车单。
- 策略可在档案 `config.confirmation` 中配置 `enabled`、`round_trip_seconds`（默认 300）、`max_options`（默认 12）、`axis_order`（默认 `["category","building"]`）、`deictic_phrases` 与 `nouns`。
- 语义别名端点 `/load-plan/confirm`、`/load-plan/answer`、`/load-plan/confirmation`、`/load-plan/clarify`、`/confirmations`、`/confirmation`、`/clarify` 与 CLI `confirm`/`answer` 子命令均进入同一决策链路。
