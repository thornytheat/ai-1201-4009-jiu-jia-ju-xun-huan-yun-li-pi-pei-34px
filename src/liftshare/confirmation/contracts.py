"""含糊指代的确认回执契约。

调度员遇到“那边的柜子”这类同时在品类与楼栋上存在歧义的查询时，
系统只提出一个可判别的问题；候选选项只来自当前身份有权查看的家具档案。
答复选中的委托若已撤回/失效，流程拒绝签单。
"""
from dataclasses import dataclass
from ..domain import InputError, integer, rows, wording


class ConfirmationRefused(InputError):
    """答复对应的旧选项在签单前已失效（委托撤回、越权或限制中）。"""

    def __init__(self, reason, document):
        self.reason = reason
        self.document = document
        super().__init__(document.get('error') or reason)


# 方位/指示指代：出现这些说法时，地点（楼栋）维度天然不确定。
DEFAULT_DEICTIC_PHRASES = (
    '那边儿', '那边', '那里', '那儿', '这边儿', '这边', '这里', '这儿',
    '那个', '这个', '那位', '这位', 'over there', 'that ',
)

# 家具中心词：越长越优先匹配；命中后取其词根作为强匹配项。
DEFAULT_FURNITURE_NOUNS = (
    '实木衣柜', '整体衣柜', '三门衣柜', '双门衣柜', '衣柜', '书柜', '书架',
    '橱柜', '餐边柜', '电视柜', '床头柜', '斗柜', '储物柜', '收纳柜', '鞋柜',
    '柜子', '沙发', '茶几', '书桌', '餐桌', '办公桌', '桌子', '餐椅', '椅子',
    '床垫', '床架', '双人床', '单人床', '床', '家具',
    'wardrobe', 'cabinet', 'cupboard', 'bookshelf', 'chest', 'sofa', 'table',
    'chair', 'bed',
)

# 中心词的泛化后缀，不参与强匹配。
NOUN_SUFFIX_CHARS = ('子', '儿', '头')

# 指示/语法字符，不计入与档案词项的内容重合。
GRAMMAR_CHARS = set('那这哪的了吗呢啊呀哦嗯个里儿边有是在和与及把被对向朝')

AXES = ('category', 'building')
AXIS_LABELS = {'category': '品类', 'building': '楼栋', 'furniture': '家具'}

CATEGORY_FIELDS = ('category', 'kind', 'type', 'category_name')
BUILDING_FIELDS = ('building', 'block', 'building_name', 'building_id', 'zone')


@dataclass(frozen=True)
class AnswerChoice:
    """调度员在确认轮给出的选择。"""

    option_id: str = ''
    dimension: str = ''
    value: str = ''
    raw: object = None

    @property
    def is_facet_answer(self):
        return bool(self.value) and not self.option_id


def _as_choice(value):
    if isinstance(value, AnswerChoice):
        return value
    if isinstance(value, dict):
        option_id = ''
        for key in ('option_id', 'optionId', 'selected_id', 'choice_id', 'option', 'selection', 'id', 'key', 'pick'):
            found = value.get(key)
            if isinstance(found, str) and found.strip():
                option_id = found.strip()
                break
            if isinstance(found, dict):
                nested = _as_choice(found)
                if nested.option_id or nested.value:
                    return nested
        dimension = value.get('dimension') or value.get('axis') or value.get('field') or ''
        if not isinstance(dimension, str):
            dimension = ''
        facet = value.get('value') or value.get('facet') or value.get('label') or value.get('name') or ''
        if not isinstance(facet, str):
            facet = str(facet)
        return AnswerChoice(option_id=option_id, dimension=dimension.strip(), value=facet.strip(), raw=value)
    if isinstance(value, str) and value.strip():
        return AnswerChoice(value=value.strip(), raw=value)
    return None


def _choice_from_carrier(carrier, as_id=False):
    if as_id and isinstance(carrier, str) and carrier.strip():
        return AnswerChoice(option_id=carrier.strip(), raw=carrier)
    return _as_choice(carrier)


def parse_answer(raw):
    """从第二轮请求中提取答复；没有任何答复信号时返回 None。

    兼容多种自然的请求形态：顶层 ``answer`` 对象/字符串、``option_id``、
    ``selection``/``choice``，或 ``context.answer``。显式 id 字段的字符串
    直接作为选项编号；自由文本答复先按选项编号/标签匹配，再按维度取值匹配。
    """
    if not isinstance(raw, dict):
        return None
    value_keys = ('answer', 'choice', 'selection', 'selected', 'option', 'pick')
    id_keys = ('option_id', 'optionId', 'selected_id', 'choice_id')

    def scan(mapping):
        for key in value_keys:
            if key in mapping:
                choice = _as_choice(mapping[key])
                if choice is not None and (choice.option_id or choice.value):
                    return choice
        for key in id_keys:
            if key in mapping:
                choice = _choice_from_carrier(mapping[key], as_id=True)
                if choice is not None and (choice.option_id or choice.value):
                    return choice
        return None

    choice = scan(raw)
    if choice is not None:
        return choice
    context = raw.get('context')
    if isinstance(context, dict):
        return scan(context)
    return None


@dataclass(frozen=True)
class ConfirmationPolicy:
    enabled: bool
    round_trip_seconds: int
    max_options: int
    axis_order: tuple[str, ...]
    deictic_phrases: tuple[str, ...]
    nouns: tuple[str, ...]

    @classmethod
    def from_frame(cls, frame):
        data = getattr(frame, 'data', {}) or {}
        config = data.get('config', {})
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise InputError('confirmation: config expected mapping')
        raw = config.get('confirmation', {})
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise InputError('confirmation: expected configuration mapping')
        enabled = raw.get('enabled', True) is not False
        round_trip = integer(raw.get('round_trip_seconds', 300), 'confirmation round trip seconds', 1, 86400)
        max_options = integer(raw.get('max_options', 12), 'confirmation option ceiling', 1, 64)
        order_raw = raw.get('axis_order', list(AXES))
        if 'axis_order' in raw:
            order_raw = rows(order_raw, 'confirmation axis order', 4)
        axis_order = tuple(wording(item, 'axis', 16) for item in order_raw)
        if not axis_order or any(axis not in AXES + ('furniture',) for axis in axis_order):
            raise InputError('confirmation: axis_order must name category/building')
        phrase_items = rows(raw['deictic_phrases'], 'deictic phrases', 64) \
            if 'deictic_phrases' in raw else DEFAULT_DEICTIC_PHRASES
        noun_items = rows(raw['nouns'], 'furniture nouns', 200) \
            if 'nouns' in raw else DEFAULT_FURNITURE_NOUNS
        phrases = tuple(dict.fromkeys(
            wording(item, 'deictic phrase', 24) for item in phrase_items
            if wording(item, 'deictic phrase', 24)))
        nouns = tuple(dict.fromkeys(
            wording(item, 'furniture noun', 40) for item in noun_items
            if wording(item, 'furniture noun', 40)))
        if not phrases:
            raise InputError('confirmation: at least one deictic phrase required')
        if not nouns:
            raise InputError('confirmation: at least one furniture noun required')
        return cls(enabled, round_trip, max_options, axis_order, phrases, nouns)
