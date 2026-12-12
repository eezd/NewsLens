"""公开 RSS 2.0：与网页共用发布门和 DTO，不导出原始新闻。"""

from email.utils import format_datetime
from html import escape
from xml.etree.ElementTree import Element, SubElement, tostring

from sqlalchemy import select

from app.db.models import DailyReport
from app.services.public import (
    analysis_groups,
    current_analyses,
    event_dto,
    report_dto,
    visible_report,
)


def xml_text(value: str) -> str:
    # XML 1.0 不允许 NUL 等控制字符；替换为可见占位符，不生成无法解析的订阅。
    return "".join(
        char
        if char in "\t\n\r"
        or "\x20" <= char <= "\ud7ff"
        or "\ue000" <= char <= "\ufffd"
        or "\U00010000" <= char <= "\U0010ffff"
        else "\ufffd"
        for char in value
    )


def node(parent: Element, name: str, text: str, **attributes) -> Element:
    child = SubElement(parent, name, attributes)
    child.text = xml_text(text)
    return child


async def rss_document(session, base_url: str, kind: str) -> bytes:
    base = base_url.rstrip("/")
    root = Element("rss", {"version": "2.0"})
    channel = SubElement(root, "channel")
    daily = kind == "daily"
    node(channel, "title", "NewsLens · " + ("每日归纳" if daily else "新闻分析"))
    node(channel, "link", base + "/")
    node(channel, "description", "仅收录当前已发布的分析结果；原始新闻与未发布结果不在订阅中。")
    node(channel, "language", "zh-cn")

    if daily:
        rows = (
            await session.scalars(
                select(DailyReport)
                .where(DailyReport.status == "published", DailyReport.is_current.is_(True))
                .order_by(DailyReport.report_date.desc(), DailyReport.id.desc())
            )
        ).all()
        for report in [row for row in rows if visible_report(row)][:100]:
            dto = report_dto(report)
            result = dto["result"]
            description = "\n\n".join(
                [result["overview"]]
                + [
                    section["heading"] + "\n" + "\n".join(item["text"] for item in section["items"])
                    for section in result["sections"]
                ]
                + (["风险与不确定性\n" + "\n".join(result["risks"])] if result["risks"] else [])
            )
            item = SubElement(channel, "item")
            node(item, "title", result["title"])
            node(item, "link", f"{base}/#/daily/{report.report_date.isoformat()}")
            # 同一汇总日期修订时替换条目，链接与发布时间取当前版本。
            node(item, "guid", f"urn:newslens:daily:{report.report_date}", isPermaLink="false")
            node(item, "pubDate", format_datetime(report.published_at))
            node(item, "description", escape(description))
    else:
        for group in analysis_groups(await current_analyses(session, limit=100)):
            dto = event_dto(group)
            analysis, article = next(pair for pair in group if str(pair[0].id) == dto["id"])
            result = dto["result"]
            description = "\n\n".join(
                [result["summary"]]
                + [
                    label + "\n" + "\n".join(result[field])
                    for field, label in (
                        ("key_points", "核心事实"),
                        ("impact", "可能影响"),
                        ("uncertainties", "不确定性"),
                    )
                    if result[field]
                ]
            )
            item = SubElement(channel, "item")
            node(item, "title", result["title"])
            node(item, "link", f"{base}/#/analysis/{analysis.id}")
            node(item, "guid", f"urn:newslens:analysis:{article.id}", isPermaLink="false")
            node(item, "pubDate", format_datetime(analysis.generated_at))
            # RSS description 常被当作 HTML；先转义模型文本，再交给 XML 编码，拒绝脚本注入。
            node(item, "description", escape(description))
            node(item, "category", dto["source"])
    return tostring(root, encoding="utf-8", xml_declaration=True)
