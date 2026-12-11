from datetime import datetime


def completed_ranges(checkpoint: dict) -> list[tuple[datetime, datetime]]:
    """读取已完成的覆盖证明；旧断点只有完整且无错误时才可作为证明。"""
    values = checkpoint.get("coverage_ranges")
    if values is None:
        if not checkpoint.get("complete") or checkpoint.get("error"):
            return []
        values = [[checkpoint.get("oldest_at"), checkpoint.get("scanned_at")]]
    try:
        ranges = []
        for lower, upper in values:
            start, end = datetime.fromisoformat(lower), datetime.fromisoformat(upper)
            if start.tzinfo is None or end.tzinfo is None or start > end:
                return []
            ranges.append((start, end))
        return ranges
    except (TypeError, ValueError):
        return []


def merge_ranges(ranges: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """只合并重叠/相接区间，不能用最早和最晚时间掩盖中间缺口。"""
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged
