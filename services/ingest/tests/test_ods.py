"""ODS 交换格式 v1 单测：行形状、信封、路径、原子写。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

from market_ingest.models import (
    AdjFactorRecord,
    AdjType,
    BarRecord,
    Board,
    ExchangeCode,
    InstrumentRecord,
    ListStatus,
    SecurityType,
    SourceRef,
    SuspensionRecord,
    market_close_at,
)
from market_ingest.ods import (
    DISPLAY_INSTRUMENT_FIELDS,
    OdsBatch,
    OdsFormatError,
    adj_factor_rows,
    bar_rows,
    instrument_rows,
    validate_display_instrument_rows,
    write_batch,
)
from support import FIXED_NOW

START = date(2024, 1, 2)
SOURCE = SourceRef(source="tushare", as_of=market_close_at(date(2024, 1, 2)), fetched_at=FIXED_NOW)


def _bar(trade_date: date = START, *, close: str = "10.20", prev_close: str | None = "10.00") -> BarRecord:
    return BarRecord(
        instrument_id="SSE:600519",
        trade_date=trade_date,
        open=Decimal("10.00"),
        high=Decimal("10.50"),
        low=Decimal("9.80"),
        close=Decimal(close),
        volume=123400,
        amount=Decimal("5678900.00"),
        adjustment=AdjType.NONE,
        source=SOURCE,
        prev_close=None if prev_close is None else Decimal(prev_close),
    )


def test_bar_rows_use_decimal_strings_and_integer_volume() -> None:
    rows = bar_rows([_bar()])
    assert rows == [
        {
            "instrument_id": "SSE:600519",
            "trade_date": "2024-01-02",
            "open": "10.00",
            "high": "10.50",
            "low": "9.80",
            "close": "10.20",
            "volume": "123400",
            "amount": "5678900.00",
            "prev_close": "10.00",
        }
    ]
    assert isinstance(rows[0]["volume"], str)  # 交换格式要求十进制字符串，禁 JSON float


def test_bse_pre_continuous_auction_bars_are_tagged_neeq_select() -> None:
    """H4 m03705 ②：2021-11-15 前的北交所代码成交属精选层，bar 行须打段标记。"""
    legacy = BarRecord(
        instrument_id="BSE:920000",
        trade_date=date(2019, 5, 24),
        open=Decimal("10.00"),
        high=Decimal("10.50"),
        low=Decimal("9.80"),
        close=Decimal("10.20"),
        volume=1000,
        amount=Decimal("10000.00"),
        adjustment=AdjType.NONE,
        source=SOURCE,
        prev_close=Decimal("10.00"),
    )
    rows = bar_rows([legacy])
    assert rows[0]["market_segment"] == "neeq_select"

    # 连续竞价后与沪深 A 股：不写该字段（避免下游误判）。
    from dataclasses import replace

    rows = bar_rows([replace(legacy, trade_date=date(2021, 11, 15))])
    assert "market_segment" not in rows[0]
    assert "market_segment" not in bar_rows([_bar()])[0]


def test_bar_rows_omit_prev_close_on_listing_day_and_include_suspended_evidence() -> None:
    suspension = SuspensionRecord(instrument_id="SSE:600519", trade_date=date(2024, 1, 3), source=SOURCE)
    rows = bar_rows([_bar()], [suspension])
    assert "prev_close" not in bar_rows([_bar(prev_close=None)])[0]
    assert rows[-1] == {"instrument_id": "SSE:600519", "trade_date": "2024-01-03", "suspended": True}
    assert [row["trade_date"] for row in rows] == ["2024-01-02", "2024-01-03"]


def test_adj_factor_rows() -> None:
    record = AdjFactorRecord(
        instrument_id="SSE:600519", trade_date=START, factor=Decimal("2.000000"), source=SOURCE
    )
    assert adj_factor_rows([record]) == [
        {"instrument_id": "SSE:600519", "trade_date": "2024-01-02", "factor": "2.000000"}
    ]


def test_batch_envelope_counts_and_partition_date() -> None:
    batch = OdsBatch(
        batch_id="ing-20240105T193000-deadbeef-SSE-600519-20240101",
        endpoint="bar",
        source=SOURCE,
        rows=tuple(bar_rows([_bar()])),
        rows_rejected=2,
    )
    assert batch.schema == "bar.v1"
    assert batch.rows_total == 3
    assert batch.partition_date == START

    empty = OdsBatch(batch_id="b", endpoint="adj_factor", source=SOURCE, rows=())
    assert isinstance(empty.partition_date, date)  # 空批次回落当天（正常路径不会写出空批次）

    with pytest.raises(OdsFormatError):
        OdsBatch(batch_id="  ", endpoint="bar", source=SOURCE, rows=())
    with pytest.raises(OdsFormatError):
        OdsBatch(batch_id="b", endpoint="daily", source=SOURCE, rows=())
    with pytest.raises(OdsFormatError):
        OdsBatch(batch_id="b", endpoint="bar", source=SOURCE, rows=(), rows_rejected=-1)


def test_write_batch_path_and_envelope(tmp_path) -> None:
    batch = OdsBatch(
        batch_id="ing-20240105T193000-deadbeef-SSE-600519-20240101",
        endpoint="bar",
        source=SOURCE,
        rows=tuple(bar_rows([_bar()])),
    )
    path = write_batch(tmp_path, batch)
    assert path == tmp_path / "bar" / "dt=2024-01-02" / f"{batch.batch_id}.json"

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["batch_id"] == batch.batch_id
    assert payload["endpoint"] == "bar"
    assert payload["schema"] == "bar.v1"
    assert payload["source"] == {
        "source": "tushare",
        "as_of": "2024-01-02T15:00:00+08:00",
        "fetched_at": FIXED_NOW.isoformat(),
    }
    assert payload["rows_total"] == 1
    assert payload["rows_rejected"] == 0
    assert payload["rows"][0]["close"] == "10.20"
    # 重写同一 batch_id 幂等覆盖，不产生 .tmp 残留
    assert write_batch(tmp_path, batch) == path
    assert not list(path.parent.glob("*.tmp"))


def _instrument() -> InstrumentRecord:
    return InstrumentRecord(
        instrument_id="SSE:600519",
        exchange=ExchangeCode.SSE,
        code="600519",
        name="贵州茅台",
        board=Board.MAIN,
        security_type=SecurityType.STOCK,
        list_status=ListStatus.LISTED,
        lot_size=100,
        listed_at=date(2001, 8, 27),
        source=SOURCE,
    )


def test_display_instrument_rows_are_exactly_seven_fields() -> None:
    display = instrument_rows([_instrument()], for_display=True)
    assert set(display[0]) == set(DISPLAY_INSTRUMENT_FIELDS)
    assert "code" not in display[0] and "lot_size" not in display[0]
    validate_display_instrument_rows(display)
    internal = instrument_rows([_instrument()])
    assert internal[0]["code"] == "600519" and internal[0]["lot_size"] == 100


def test_display_rows_reject_non_whitelisted_fields() -> None:
    row = instrument_rows([_instrument()], for_display=True)[0]
    row["lot_size"] = 100
    with pytest.raises(OdsFormatError):
        validate_display_instrument_rows([row])


# --------------------------------------------------------------------------
# L216：三处白名单必须同步
# --------------------------------------------------------------------------
# 背景：dc_index 的适配层（research.py _DATASET_MODES）与 DEFAULT_RESEARCH_DATASETS
# 早就有，但 ingest 的 ods.py RESEARCH_ENDPOINTS 白名单漏了它 →
# 生产 sync-research 直接报 unsupported research endpoint: 'dc_index'
# （与 L210 的 income 完全同一个坑）。这条测试把三处白名单钉在一起：
#   services/ingest/src/market_ingest/ods.py  RESEARCH_ENDPOINTS（写出侧）
#   warehouse/ods/loader.py                  RESEARCH_ENDPOINTS（读取侧）
#   services/ingest/config/ingest.yaml        research.datasets（生产调度来源）
# 任何一处漏列都会让数据在某一段静默断链。


def test_dc_index_is_in_ingest_ods_whitelist() -> None:
    from market_ingest.ods import RESEARCH_ENDPOINTS, research_rows

    assert "dc_index" in RESEARCH_ENDPOINTS
    rows = research_rows(
        [
            {
                "board_code": "BK0145.DC",
                "trade_date": "2026-12-11",
                "board_name": "上海板块",
                "pct_change": "-0.05",
            }
        ],
        endpoint="dc_index",
    )
    assert rows[0]["board_code"] == "BK0145.DC"


def test_dc_index_daily_partition_uses_trade_date() -> None:
    from market_ingest.ods import partition_date_for

    assert partition_date_for(
        "dc_index",
        [{"trade_date": "2026-12-11", "board_code": "BK0145.DC"}],
        fallback=date(2026, 12, 13),
    ) == date(2026, 12, 11)


def test_dc_index_listed_in_warehouse_loader_and_config() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    loader_src = (root / "warehouse/ods/loader.py").read_text(encoding="utf-8")
    assert '"dc_index"' in loader_src
    config = yaml.safe_load(
        (root / "services/ingest/config/ingest.yaml").read_text(encoding="utf-8")
    )
    assert "dc_index" in config["research"]["datasets"]


# --------------------------------------------------------------------------
# L220：fund_nav / fut_settle 白名单与 ODS 行校验
# --------------------------------------------------------------------------


def test_l220_datasets_are_in_ingest_ods_whitelist() -> None:
    from market_ingest.ods import RESEARCH_ENDPOINTS, research_rows

    for endpoint in ("fund_nav", "fut_settle"):
        assert endpoint in RESEARCH_ENDPOINTS, endpoint

    nav_rows = research_rows(
        [
            {"fund_code": "000002.OF", "announced_at": "2024-01-03", "unit_nav": "2.5"},
            {"fund_code": "000001.OF", "announced_at": "2024-01-02", "unit_nav": "1.2"},
        ],
        endpoint="fund_nav",
    )
    assert [row["fund_code"] for row in nav_rows] == ["000001.OF", "000002.OF"]

    settle_rows = research_rows(
        [
            {"futures_code": "IC2401.CFE", "trade_date": "2024-01-02"},
            {"futures_code": "IF2401.CFE", "trade_date": "2024-01-02"},
        ],
        endpoint="fut_settle",
    )
    assert [row["futures_code"] for row in settle_rows] == ["IC2401.CFE", "IF2401.CFE"]


def test_l220_fund_nav_requires_fund_code_and_announced_at() -> None:
    from market_ingest.ods import OdsFormatError, research_rows

    with pytest.raises(OdsFormatError, match="fund_code"):
        research_rows([{"announced_at": "2024-01-02"}], endpoint="fund_nav")
    with pytest.raises(OdsFormatError, match="announced_at"):
        research_rows([{"fund_code": "000001.OF"}], endpoint="fund_nav")


def test_l220_partition_date_for_new_datasets() -> None:
    from market_ingest.ods import partition_date_for

    # fund_nav 行内无 trade_date → 回退调用日（sync 传入 NAV 日 day）。
    assert partition_date_for(
        "fund_nav",
        [{"fund_code": "000001.OF", "announced_at": "2024-01-02"}],
        fallback=date(2024, 1, 2),
    ) == date(2024, 1, 2)
    assert partition_date_for(
        "fut_settle",
        [{"futures_code": "IF2401.CFE", "trade_date": "2024-01-02"}],
        fallback=date(2024, 1, 3),
    ) == date(2024, 1, 2)


def test_l220_datasets_listed_in_warehouse_loader_and_config() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    loader_src = (root / "warehouse/ods/loader.py").read_text(encoding="utf-8")
    config = yaml.safe_load(
        (root / "services/ingest/config/ingest.yaml").read_text(encoding="utf-8")
    )
    for endpoint in ("fund_nav", "fut_settle"):
        assert f'"{endpoint}"' in loader_src, endpoint
        assert endpoint in config["research"]["datasets"], endpoint


