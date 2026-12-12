"""分析包质量门与保守事件归并；不根据主题相同推断同一事件。"""

import re
import unicodedata
from datetime import date, timedelta

from sqlalchemy import Integer, case, cast, func

from app.db.models import NewsAnalysis


def weighted_importance(content_importance: int, source_weight: int) -> int:
    # 整数分值加权后只有五分之一的步长，不会出现恰好半星。
    return round((4 * content_importance + source_weight) / 5)


def low_weight(result):
    score = result.get("importance")
    return type(score) is int and score <= 4


def daily_eligible(result) -> bool:
    content = result.get("content_importance")
    return not low_weight(result) and (content is None or content > 4)


def visible_analysis_clause():
    score = NewsAnalysis.result["importance"].astext
    # 历史v1没有评分，继续按原公开规则；只转换确为整数的值。
    number = case((score.op("~")(r"^[0-9]+$"), cast(score, Integer)), else_=None)
    return func.coalesce(number > 4, True)


def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())


def uncertain_event(result):
    event = result["event"]
    if event.get("stage") not in (None, "confirmed"):
        return True
    if normalize(event["action"]) in ("汇总", "预测", "前瞻", "计划", "否认", "传闻"):
        return True
    # 兼容无阶段的旧包，并拦截与阶段标记明显矛盾的主句。次要展望不改变已公布的结果。
    lead = re.split(r"[。;]", normalize(result["summary"]), maxsplit=1)[0]
    action = re.search(r"加息|降息|上调|下调|公布|发布|披露|召开|举行", lead)
    prefix = lead[: action.start()] if action else lead.split(",", 1)[0]
    if action and prefix.endswith(("预期", "将", "未")):
        return True
    return bool(
        re.search(
            r"预计|预测|前瞻|押注|市场预期|尚未|并未|没有|否认|传闻|据传|拟于|将于|有望|即将|或将|可能",
            prefix,
        )
    )


def event_key(result, unique_id):
    event = result.get("event")
    if (
        not event
        or not all(event.get(k) for k in ("subject", "action", "object", "time"))
        or uncertain_event(result)
    ):
        return (str(unique_id),)
    key = tuple(normalize(event[k]) for k in ("subject", "action", "object", "time"))
    if any(not part or part in ("未知", "不详", "unknown", "-", "无") for part in key):
        return (str(unique_id),)
    return key


def fed_decision_date(when, lead):
    # 只在正文明确标明北京时间凌晨的美联储决议时换算为美东前一日。
    match = re.fullmatch(r"(?:(\d{4})-)?(\d{2})-(\d{2})", when)
    if not match:
        return when
    year, month, day = match.groups()
    stamp = f"{year}年" if year else ""
    if f"北京时间{stamp}{int(month)}月{int(day)}日凌晨" not in lead:
        return when
    try:
        local = date(int(year or 2000), int(month), int(day)) - timedelta(days=1)
    except (ValueError, OverflowError):
        return when
    return local.isoformat() if year else local.strftime("%m-%d")


def daily_event_key(result, unique_id):
    """在单日日报内匹配具体事件；不以相似标题或关键词作为独立证据。"""
    event = result.get("event")
    if not event:
        return (unique_id,)
    subject, action, obj, when = (
        normalize(event[field]) for field in ("subject", "action", "object", "time")
    )
    lead = re.split(r"[。;]", normalize(result["summary"]), maxsplit=1)[0]
    if uncertain_event(result) or subject in ("", "未知", "不详", "unknown", "-", "无"):
        return (unique_id,)

    # 统计期和财报期本身可以标识发布事件；明确给出不同发布日期时仍分开。
    if action in ("发布", "公布", "披露"):
        indicator = re.fullmatch(
            r"(?:美国)?((?:\d{4}年)?\d{1,2}月)(?:cpi|消费者价格指数)(?:报告|数据)?", obj
        )
        if indicator and subject in ("美国劳工部", "美国劳工统计局"):
            return ("美国cpi", indicator[1], when)
        earnings = re.fullmatch(
            r"(\d{4}财年)第([一二三四])(?:财季|季度)(及全年)?(?:财报|业绩)", obj
        )
        if earnings:
            return ("财报", subject, *earnings.groups(), when)

    key = event_key(result, unique_id)
    if len(key) == 1:
        return key
    if re.fullmatch(r"美联储(?:\d{1,2}月|fomc)?(?:议息会议)?", subject) and re.fullmatch(
        r"(?:\d{4}年)?(?:\d{1,2}月)?(?:联邦基金利率(?:目标区间)?|利率决议|货币政策决议|议息(?:会议)?)",
        obj,
    ):
        move = re.search(r"(加息|降息|上调|下调)(\d+)(?:个?基点|bp)", lead)
        if move and move[1] in ("上调", "下调") and "利率" not in lead[: move.start()]:
            return key
        if move:
            direction = {"上调": "加息", "下调": "降息"}.get(move[1], move[1])
            if action in (direction, "调整", "召开", "发布"):
                return ("联储决议", direction, move[2], fed_decision_date(when, lead))

    action = {"举行": "召开", "签订": "签署", "公布": "发布"}.get(action, action)
    return (subject, action, obj, when)


def group_packages(packages):
    """按快照顺序稳定聚合，输入为已筛选的同一日报分析包。"""
    groups = {}
    for package in packages:
        key = daily_event_key(package["result"], package["analysis_id"])
        groups.setdefault(key, []).append(package)
    return list(groups.values())


def unique_text(values):
    seen = set()
    result = []
    for value in values:
        # 事实只忽略首尾空白；单位大小写、符号和内部空格均有意义。
        key = value.strip()
        if key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def event_node(group):
    """归并重复文字；保留来源、独有事实与不同的事件表述。"""
    best = max(group, key=lambda p: (p["result"].get("importance") or 5, p["source_weight"]))
    event = best["result"].get("event")
    members = []
    summaries = {}
    facts = {}
    for package in group:
        result = package["result"]
        member = {k: package[k] for k in ("analysis_id", "source", "published_at")}
        if result.get("event") != event:
            member["event"] = result["event"]
        key = result["summary"].strip()
        summaries.setdefault(key, (len(summaries), result["summary"]))
        if len(group) > 1:
            member["summary_index"] = summaries[key][0]
        for field in ("impact", "uncertainties"):
            if result[field]:
                member[field] = result[field]
        members.append(member)
        for text in unique_text(result["key_points"]):
            fact = facts.setdefault(text.strip(), {"text": text, "analysis_ids": []})
            fact["analysis_ids"].append(package["analysis_id"])

    return {
        "analysis_ids": [p["analysis_id"] for p in group],
        "source_weights": {p["analysis_id"]: p["source_weight"] for p in group},
        "event": event,
        "importance": best["result"].get("importance") or 5,
        "packages": members,
        "titles": unique_text(p["result"]["title"] for p in group),
        "summaries": [text for _, text in summaries.values()],
        "facts": list(facts.values()),
        "keywords": unique_text(v for p in group for v in p["result"].get("keywords", [])),
    }


def event_nodes(inputs, *, fits=None):
    """大事件按原包边界拆分，单篇仍超限时由 batches 明确拒绝。"""

    def split(group):
        node = event_node(group)
        if len(group) == 1 or fits is None or fits(node):
            return [node]
        middle = len(group) // 2
        return split(group[:middle]) + split(group[middle:])

    return [node for group in group_packages(inputs) for node in split(group)]
