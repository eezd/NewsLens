"""切换热点头条栏目时不得复用旧栏目覆盖证明。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.crawling.service as module
from app.crawling.adapters import Article, Listing
from app.crawling.coverage import completed_ranges
from app.crawling.jin10 import ADAPTER_VERSION


@pytest.mark.parametrize("legacy_version", [None, "jin10_api_v1"])
@pytest.mark.parametrize("complete", [False, True])
async def test_other_channel_checkpoint_restarts_without_old_coverage(
    fake_resources, monkeypatch, legacy_version, complete
):
    start = datetime(2026, 11, 1, tzinfo=UTC)
    checkpoint = {
        "adapter_version": legacy_version,
        "complete": complete,
        "cursor": 98,
        "high_water": (start + timedelta(days=10)).isoformat(),
        "coverage_ranges": [
            [(start - timedelta(days=20)).isoformat(), (start + timedelta(days=10)).isoformat()]
        ],
        "page_hashes": ["old-channel"],
    }
    state = SimpleNamespace(backfill_start_at=start, backfill_checkpoint=checkpoint)
    store = SimpleNamespace(
        historical=True,
        column="backfill_checkpoint",
        state=AsyncMock(return_value=state),
        save=AsyncMock(),
        discarded_ids=AsyncMock(return_value=set()),
        error=AsyncMock(),
    )
    monkeypatch.setattr(module, "CrawlStore", lambda *_: store)
    articles = [
        Article(
            str(index),
            f"https://xnews.jin10.com/details/{index}",
            "热点头条",
            when,
            body="免费完整正文",
            status="ready",
        )
        for index, when in [(1, start + timedelta(days=1)), (2, start)]
    ]
    adapter = SimpleNamespace(
        listing=AsyncMock(side_effect=[Listing([articles[0]], 2), Listing([articles[1]], 3)]),
        detail=AsyncMock(side_effect=lambda http, browser, article: article),
    )

    @asynccontextmanager
    async def runtime(*_):
        yield adapter, None, None

    service = module.CrawlService(fake_resources, None)
    monkeypatch.setattr(service, "runtime", runtime)
    result = await service.run(
        SimpleNamespace(kind="crawl_backfill"), {"source": "jin10", "start_at": start.isoformat()}
    )
    assert result["listing_coverage"] == "complete"
    assert [call.args[2] for call in adapter.listing.call_args_list] == [None, 2]
    first, last = [call.args[1] for call in store.save.call_args_list]
    assert not first["complete"] and first["high_water"] is None
    assert completed_ranges(first) == []
    assert last["adapter_version"] == ADAPTER_VERSION
    assert completed_ranges(last)[0][0] == start
    assert "old-channel" not in first["page_hashes"]
    store.error.assert_not_awaited()
