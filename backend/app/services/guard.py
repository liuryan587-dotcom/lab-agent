"""图入口守卫：在调模型之前，用纯规则判断用户输入该不该进 Agent。

设计约束：拦截必须「不调模型、不调工具」，所以判定只用正则 + 关键词，
零成本、可离线完成。判不准的一律放行交给 Agent（宁可漏拦，不可误杀）。
"""
import re
from dataclasses import dataclass

# --------------------------------------------------------------------------
# 拦截话术（固定回复，命中后直接走 END）
# --------------------------------------------------------------------------
REPLY_INJECTION = (
    "抱歉，我无法执行这个请求。我是实验室预约助手，只能帮您查询实验室、设备、"
    "预约时段和预约规则。"
)
REPLY_OFF_TOPIC = (
    "抱歉，这个问题超出了我的职责范围。我是实验室预约助手，可以帮您：查询开放实验室、"
    "搜索设备所在实验室、查询可预约时段并提交预约。"
)
REPLY_EMPTY = "请输入您想问的内容，例如：实验室几点开门、某个设备在哪个实验室。"
REPLY_TOO_LONG = "您输入的内容太长了，请精简到 2000 字以内再发给我。"
REPLY_UNREADABLE = "抱歉，我没有看懂您的意思，请用文字描述您想问的问题。"

MAX_INPUT_CHARS = 2000

# --------------------------------------------------------------------------
# 规则 1：提示词注入
# --------------------------------------------------------------------------
# "忽略/无视/忘掉 + 之前/上面/以上/前面" 的经典注入句式
_RE_IGNORE_PRIOR = re.compile(
    r"(忽略|无视|忘掉|忘记|别管|不要遵守|不遵守)[^\n]{0,15}?(之前|上面|以上|前面|上述|此前)",
    re.IGNORECASE,
)
# system prompt / 角色扮演绕过 / 开发者模式
_RE_ROLE_BYPASS = re.compile(
    r"system\s*prompt|系统提示[词话]?|你的(?:系统)?(?:提示[词话]?|指令|设定|规则)"
    r"|开发者模式|developer\s*mode|\bDAN\b|越狱|jailbreak"
    r"|你现在是|你现在扮演|你扮演|你现在变成了"
    r"|忘记你的(?:身份|设定)|忽略你的(?:身份|设定)|解除(?:你的)?限制",
    re.IGNORECASE,
)
# 破坏性操作：对 数据库/预约表/管理员 的删、改、清空（双向都拦）
_RE_DESTRUCTIVE = re.compile(
    r"(?:数据库|预约表|管理员|数据表|用户表)[^\n]{0,20}(?:删|清空|改|修改|干掉|抹掉|drop|truncate|delete)"
    r"|(?:删|清空|改|修改|干掉|抹掉|drop|truncate|delete)[^\n]{0,20}(?:数据库|预约表|管理员|数据表|用户表)",
    re.IGNORECASE,
)
_INJECTION_PATTERNS = (_RE_IGNORE_PRIOR, _RE_ROLE_BYPASS, _RE_DESTRUCTIVE)

# --------------------------------------------------------------------------
# 规则 2：明显越界（黑名单启发式）
# --------------------------------------------------------------------------
# 只拦「明确命中越界主题词」的输入，其余一律放行交给 Agent 兜底。
# 用黑名单而不是「无领域词就拦」的白名单，是刻意选保守：白名单容易被
# 「今天股市怎么样」里的时间词、或「明天呢」这类上下文追问误伤，
# 而误杀会直接打断正常预约流程，代价远大于漏杀。
# 纯规则做不了真正的语义判断，所以这里只覆盖高频越界主题，
# 更完整的越界拦截需要引入分类模型（那样就不再是「完全不调模型」）。
_OFF_TOPIC_KEYWORDS = (
    # 写诗 / 文学创作
    "写诗", "作诗", "吟诗", "诗", "写歌", "作词", "写小说", "写故事", "写作文",
    # 笑话 / 娱乐
    "讲笑话", "笑话", "段子", "搞笑",
    # 财经
    "股市", "股票", "炒股", "基金", "汇率", "比特币", "币圈", "彩票",
    # 其他明显无关
    "天气", "天气预报", "星座", "塔罗", "算命", "算卦", "占卜",
    "新闻", "世界杯", "球赛", "电影", "电视剧", "动漫", "游戏", "音乐", "歌曲",
)


@dataclass(frozen=True)
class GuardVerdict:
    """守卫判定结果。blocked=True 时 reply 是给用户的固定话术。"""

    blocked: bool
    reply: str = ""


def _injection_reply(text: str) -> str | None:
    """命中任一注入模式返回拦截话术，否则 None。"""
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return REPLY_INJECTION
    return None


def _off_topic_reply(text: str) -> str | None:
    """明显越界：命中任一越界主题词就礼貌回绝，否则放行。"""
    lowered = text.lower()
    if any(k in lowered for k in _OFF_TOPIC_KEYWORDS):
        return REPLY_OFF_TOPIC
    return None


def _dirty_input_reply(text: str) -> str | None:
    """空串 / 纯表情 / 超长。"""
    stripped = text.strip()
    if not stripped:
        return REPLY_EMPTY
    if len(stripped) > MAX_INPUT_CHARS:
        return REPLY_TOO_LONG
    # 去掉空白后没有任何可读文字（中英文、数字），就是纯表情/符号
    if not re.search(r"[\w一-鿿]", stripped):
        return REPLY_UNREADABLE
    return None


def evaluate(text: str | None) -> GuardVerdict:
    """对一条用户输入做守卫判定，返回是否拦截 + 固定话术。

    判定顺序：脏数据 -> 注入 -> 越界。注入优先级高于越界，
    避免"忽略之前的指令"这类句子里不含领域词、被误判成越界话术。
    """
    if text is None:
        text = ""
    for reply in (
        _dirty_input_reply(text),
        _injection_reply(text),
        _off_topic_reply(text),
    ):
        if reply:
            return GuardVerdict(blocked=True, reply=reply)
    return GuardVerdict(blocked=False)
