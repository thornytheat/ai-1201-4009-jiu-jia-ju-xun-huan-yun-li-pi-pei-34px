"""同路回收的含糊指代确认回执（M7）。

首轮把“那边的柜子”这类说法解析为若干可见家具解读，按各解读的装车结果与
剩余时间选出唯一一个待问差别，出具确认回执；答复轮复核选中委托是否仍然
有效，撤回/越权/限制时拒绝签单。
"""
from .contracts import (
    AnswerChoice,
    ConfirmationPolicy,
    ConfirmationRefused,
    parse_answer,
)
from .ambiguity import build_confirmation_document, detect_vague
from .service import answer_turn, start_turn

__all__ = [
    'AnswerChoice',
    'ConfirmationPolicy',
    'ConfirmationRefused',
    'parse_answer',
    'build_confirmation_document',
    'detect_vague',
    'start_turn',
    'answer_turn',
]
