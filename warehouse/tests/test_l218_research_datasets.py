"""L218：质押统计 / 股东户数 / 融资融券明细三数据集的 ODS→DWD→质量→load 链路校验。

背景（2026-12-14）：C 端 serving 视图需要 v_cend_stock_metrics 里的质押比例、股东户数、
融资余额/融券余额，ingest 适配层与 ODS 白名单早已有 margin_detail，却全程无消费方；
pledge_stat / stk_holdernumber 则连适配层字段映射都是错的（列名对不上源字段，批次进不来）。
本测试锁住三件事：
  1) 字段映射（announced_at=源 end_date/ann_date、total_shares_pledged=two 源字段求和）；
  2) 主键（stk_holdernumber 必须三列，否则同公告日多报告期必然 STRUCT-02）；
  3) 落库列清单与 schema.sql 一致（load 的 COLUMNS 与 DDL 任一漂移都要红）。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import yaml

from warehouse.dwd.build import RESEARCH_KEY_FIELDS, RESEARCH_VALUE_FIELDS, build_dwd
from warehouse.load import RESEARCH_TABLES, build_statements
from warehouse.ods.loader import (
    ENDPOINT_SCHEMAS,
    RESEARCH_ENDPOINTS,
    RESEARCH_ROW_SPECS,
    Batch,
    SourceRef,
    load_batches,
    write_batch,
)
from warehouse.quality.checks import (
    RESEARCH_INSTRUMENT_ENDPOINTS,
    RESEARCH_STATE_TABLES,
    run_quality_checks,
)

ROOT = Path(__file__).resolve().parents[2]
CST = timezone(timedelta(hours=8))
AS_OF = datetime(2026, 12, 11, 15, 0, tzinfo=CST)
FETCHED_AT = datetime(2026, 12, 11, 15, 5, tzinfo=CST)

PLEDGE_TABLE = "dwd_research_pledge_stat"
MARGIN_TABLE = "dwd_research_margin_detail"
HOLDER_TABLE = "dwd_research_stk_holdernumber"


def _pledge_row(**overrides) -> dict:
    row = {
        "instrument_id": "SZSE:000001",
        "announced_at": date(2026, 9, 30),
        "pledge_count": 3,
        "unpledge_count": None,
        "pledge_ratio_pct": Decimal("12.3456"),
        "total_shares_pledged": 12_345_600,
        "total_pledge_ratio_pct": None,
    }
    row.update(overrides)
    return row


def _margin_row(**overrides) -> dict:
    row = {
        "instrument_id": "SZSE:000001",
        "trade_date": date(2026, 12, 11),
        "financing_balance": Decimal("1234567.89"),
        "securities_balance": Decimal("0"),
        "securities_sell_volume": 100,
        "margin_balance": Decimal("9843.21"),
    }
    row.update(overrides)
    return row


def _holder_row(**overrides) -> dict:
    row = {
        "instrument_id": "SZSE:000001",
        "announced_at": date(2026, 11, 20),
        "report_end_date": date(2026, 9, 30),
        "holder_number": 12_345,
        "holder_number_change": None,
        "avg_market_value": None,
        "avg_hold_volume": None,
    }
    row.update(overrides)
    return row


def _batch(endpoint: str, schema: str, rows: list[dict]) -> Batch:
    return Batch(
        batch_id=f"ing-test-{endpoint}",
        endpoint=endpoint,
        schema=schema,
        source=SourceRef(source="tushare.research.fixture", as_of=AS_OF, fetched_at=FETCHED_AT),
        rows_total=len(rows),
        rows_rejected=0,
        rows=rows,
    )


def _state(tmp_path: Path, endpoint: str, schema: str, rows: list[dict]):
    write_batch(tmp_path / "internal", _batch(endpoint, schema, rows))
    return build_dwd(load_batches(tmp_path / "internal", origin="internal"))


def _rule(report, rule_id: str):
    return next(result for result in report.results if result.rule_id == rule_id)


def test_loader_registers_three_datasets():
    for endpoint, schema in (
        ("pledge_stat", "pledge_stat.v1"),
        ("margin_detail", "margin_detail.v1"),
        ("stk_holdernumber", "stk_holdernumber.v1"),
    ):
        assert endpoint in RESEARCH_ENDPOINTS, endpoint
        assert ENDPOINT_SCHEMAS[endpoint] == schema
        assert schema in RESEARCH_ROW_SPECS


def test_row_specs_match_source_shape():
    pledge = RESEARCH_ROW_SPECS["pledge_stat.v1"]
    # 源无 ann_date，announced_at 来自 end_date（周频/季末快照日）。
    assert pledge["trade_date"] is False
    assert pledge["required"] == ("announced_at",)
    assert "announced_at" in pledge["dates"]

    holder = RESEARCH_ROW_SPECS["stk_holdernumber.v1"]
    assert holder["trade_date"] is False
    assert holder["required"] == ("announced_at", "report_end_date")
    assert set(holder["dates"]) == {"announced_at", "report_end_date"}

    margin = RESEARCH_ROW_SPECS["margin_detail.v1"]
    assert margin["required"] == ("trade_date",)
    assert margin.get("trade_date", True) is True


def test_build_uses_business_dates_as_key():
    assert RESEARCH_KEY_FIELDS["pledge_stat"] == ("instrument_id", "announced_at")
    assert RESEARCH_KEY_FIELDS["margin_detail"] == ("instrument_id", "trade_date")
    # 三列缺一不可：同公告日多报告期 / 同报告期多次更正。
    assert RESEARCH_KEY_FIELDS["stk_holdernumber"] == (
        "instrument_id",
        "announced_at",
        "report_end_date",
    )
    assert "total_shares_pledged" in RESEARCH_VALUE_FIELDS["pledge_stat"]
    assert "margin_balance" in RESEARCH_VALUE_FIELDS["margin_detail"]
    assert "report_end_date" in RESEARCH_VALUE_FIELDS["stk_holdernumber"]


def test_build_ingests_pledge_rows(tmp_path: Path):
    state = _state(
        tmp_path,
        "pledge_stat",
        "pledge_stat.v1",
        [_pledge_row(), _pledge_row(announced_at=date(2026, 6, 30))],
    )
    assert len(state.pledge_stat) == 2
    row = state.pledge_stat[("SZSE:000001", date(2026, 9, 30))]
    assert row["pledge_count"] == 3
    assert row["total_shares_pledged"] == 12_345_600
    # 源侧无字段 → NULL，不补 0（C10）。
    assert row["unpledge_count"] is None
    assert row["total_pledge_ratio_pct"] is None
    assert row["as_of"] == AS_OF
    assert row["batch_id"] == "ing-test-pledge_stat"
    assert "pledge_stat" not in state.unmodeled_research
    assert state.issues == []


def test_build_ingests_margin_detail_rows(tmp_path: Path):
    state = _state(
        tmp_path,
        "margin_detail",
        "margin_detail.v1",
        [_margin_row(), _margin_row(trade_date=date(2026, 12, 10), securities_balance=Decimal("250.5"))],
    )
    assert len(state.margin_detail) == 2
    row = state.margin_detail[("SZSE:000001", date(2026, 12, 11))]
    assert row["financing_balance"] == Decimal("1234567.89")
    assert row["securities_sell_volume"] == 100
    assert state.issues == []


def test_holdernumber_key_keeps_two_report_periods(tmp_path: Path):
    state = _state(
        tmp_path,
        "stk_holdernumber",
        "stk_holdernumber.v1",
        [
            _holder_row(),
            _holder_row(report_end_date=date(2026, 6, 30), holder_number=11_000),
        ],
    )
    assert len(state.stk_holdernumber) == 2
    assert ("SZSE:000001", date(2026, 11, 20), date(2026, 6, 30)) in state.stk_holdernumber
    assert state.issues == [], state.issues


def test_holdernumber_full_key_duplicate_is_struct02(tmp_path: Path):
    state = _state(
        tmp_path,
        "stk_holdernumber",
        "stk_holdernumber.v1",
        [_holder_row(), _holder_row(holder_number=99_999)],
    )
    assert len(state.stk_holdernumber) == 1
    assert {issue.rule_id for issue in state.issues} == {"STRUCT-02"}


def test_three_datasets_are_quality_checked():
    for endpoint in ("pledge_stat", "margin_detail", "stk_holdernumber"):
        assert endpoint in RESEARCH_STATE_TABLES, endpoint
        assert endpoint in RESEARCH_INSTRUMENT_ENDPOINTS, endpoint


def test_pledge_pct_and_shares_guards(tmp_path: Path):
    state = _state(
        tmp_path,
        "pledge_stat",
        "pledge_stat.v1",
        [_pledge_row(pledge_ratio_pct=Decimal("12345"), total_shares_pledged=-5)],
    )
    report = run_quality_checks(state)
    blockers = {v.rule_id for v in report.blocker_violations}
    assert "RES-02" in blockers
    details = [v.detail for v in report.blocker_violations if v.rule_id == "RES-02"]
    assert any("pledge_ratio_pct" in detail for detail in details)
    assert any("total_shares_pledged" in detail for detail in details)


def test_res03_fk_enforced_for_three_datasets(tmp_path: Path):
    state = _state(tmp_path, "pledge_stat", "pledge_stat.v1", [_pledge_row()])
    report = run_quality_checks(state)
    assert "RES-03" in {v.rule_id for v in report.blocker_violations}

    state.instruments["SZSE:000001"] = {"instrument_id": "SZSE:000001"}
    report = run_quality_checks(state)
    assert "RES-03" not in {v.rule_id for v in report.blocker_violations}


def test_datasets_without_trade_date_skip_res01_res04(tmp_path: Path):
    pledge = _state(tmp_path / "pledge", "pledge_stat", "pledge_stat.v1", [_pledge_row()])
    report = run_quality_checks(pledge)
    assert _rule(report, "RES-01").evaluated == 0
    assert _rule(report, "RES-04").evaluated == 0

    margin = _state(tmp_path / "margin", "margin_detail", "margin_detail.v1", [_margin_row()])
    report = run_quality_checks(margin)
    assert _rule(report, "RES-01").evaluated == 1
    assert _rule(report, "RES-04").evaluated == 1


def _schema_tables() -> dict[str, tuple[set[str], tuple[str, ...]]]:
    text = (ROOT / "warehouse/dwd/schema.sql").read_text(encoding="utf-8")
    table = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", re.S)
    column = re.compile(r"^\s{4}([a-z][a-z0-9_]*)\s+\S", re.M)
    pk = re.compile(r"PRIMARY KEY \(([^)]*)\)")
    out: dict[str, tuple[set[str], tuple[str, ...]]] = {}
    for name, body in table.findall(text):
        match = pk.search(body)
        keys = tuple(part.strip() for part in match.group(1).split(",")) if match else ()
        out[name] = (set(column.findall(body)), keys)
    return out


def test_load_columns_and_pk_match_schema(tmp_path: Path):
    tables = _schema_tables()
    for endpoint in ("pledge_stat", "margin_detail", "stk_holdernumber"):
        name, columns, pk, state_attr = RESEARCH_TABLES[endpoint]
        assert state_attr == endpoint
        schema_columns, schema_pk = tables[name]
        assert set(columns) == schema_columns, set(columns) ^ schema_columns
        assert pk == schema_pk, (pk, schema_pk)

    rows = {
        "pledge_stat": (_pledge_row(),),
        "margin_detail": (_margin_row(),),
        "stk_holdernumber": (_holder_row(),),
    }
    schemas = {
        "pledge_stat": "pledge_stat.v1",
        "margin_detail": "margin_detail.v1",
        "stk_holdernumber": "stk_holdernumber.v1",
    }
    for endpoint in rows:
        state = _state(tmp_path / endpoint, endpoint, schemas[endpoint], list(rows[endpoint]))
        statements = build_statements(state)
        table_name = RESEARCH_TABLES[endpoint][0]
        assert any(table_name in stmt.sql for stmt in statements), endpoint


def test_ingest_config_lists_three_datasets():
    config = yaml.safe_load((ROOT / "services/ingest/config/ingest.yaml").read_text(encoding="utf-8"))
    datasets = config["research"]["datasets"]
    for endpoint in ("pledge_stat", "stk_holdernumber", "margin_detail"):
        assert endpoint in datasets, endpoint
