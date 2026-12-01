"""含糊指代澄清在 M1 intake 侧的入口。

确认回执的完整编排位于 :mod:`liftshare.confirmation`；这里按 pickup_intake
的模块命名再导出常用入口，便于把“解析请求、约束与可检索词”的澄清阶段
接入既有 intake 链路。
"""
from ..confirmation.ambiguity import (
    analyze_axis,
    build_confirmation_document,
    build_question,
    choose_dimension,
    detect_vague,
    enumerate_candidates,
)
from ..confirmation.contracts import (
    AnswerChoice,
    ConfirmationPolicy,
    ConfirmationRefused,
    parse_answer,
)
from ..confirmation.service import answer_turn, start_turn

__all__ = [
    'detect_vague',
    'enumerate_candidates',
    'analyze_axis',
    'choose_dimension',
    'build_question',
    'build_confirmation_document',
    'parse_answer',
    'AnswerChoice',
    'ConfirmationPolicy',
    'ConfirmationRefused',
    'start_turn',
    'answer_turn',
]
