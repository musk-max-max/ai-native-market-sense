"""L220：公募基金净值 / 期货结算参数两数据集的 ODS→DWD→质量→load 链路校验。

背景（2026-12-14）：C 端 serving 视图 research.fund_nav_count / research.fut_settle_latest
引用 fund_nav / fut_settle，但适配层字段映射与源实测不符且 warehouse 侧无消费方。
本测试锁住：
  1) 字段映射（fund_nav announced_at=nav_date、两收益列恒 NULL；fut_settle settle→settlement_price、
     trading_fee→settlement_fee、settlement_margin/delivery_price 恒 NULL）；
  2) 主键（fund_nav=(fund_code, announced_at)；fut_settle=(futures_code, trade_date)）；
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

FUND_NAV_TABLE = "dwd_research_fund_nav"
FUT_SETTLE_TABLE = "dwd_research_fut_settle"


def _fund_nav_row(**overrides) -> dict:
    row = {
        "fund_code": "000001.OF",
        "announced_at": date(2026, 12, 11),
        "unit_nav": Decimal("1.2345"),
        "accumulated_nav": Decimal("3.4567"),
        "unit_nav_return_pct": None,
        "accum_nav_return_pct": None,
    }
    row.update(overrides)
    return row


def _fut_settle_row(**overrides) -> dict:
    row = {
        "futures_code": "IF2612.CFE",
        "trade_date": date(2026, 12, 11),
        "settlement_price": Decimal("4123.4"),
        "settlement_margin": None,
        "settlement_fee": Decimal("0.23"),
        "delivery_price": None,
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


def test_loader_registers_two_datasets():
    for endpoint, schema in (
        ("fund_nav", "fund_nav.v1"),
        ("fut_settle", "fut_settle.v1"),
    ):
        assert endpoint in RESEARCH_ENDPOINTS, endpoint
        assert ENDPOINT_SCHEMAS[endpoint] == schema
        assert schema in RESEARCH_ROW_SPECS


def test_row_specs_match_source_shape():
    fund = RESEARCH_ROW_SPECS["fund_nav.v1"]
    # 源无 trade_date；announced_at 存 nav_date（业务净值日，非公告日 ann_date）。
    assert fund["id_field"] == "fund_code"
    assert fund["trade_date"] is False
    assert fund["required"] == ("announced_at",)
    assert fund["dates"] == ("announced_at",)
    assert set(fund["decimal"]) == {
        "unit_nav",
        "accumulated_nav",
        "unit_nav_return_pct",
        "accum_nav_return_pct",
    }

    fut = RESEARCH_ROW_SPECS["fut_settle.v1"]
    assert fut["id_field"] == "futures_code"
    assert fut.get("trade_date", True) is True
    assert fut["required"] == ("trade_date",)
    assert set(fut["decimal"]) == {
        "settlement_price",
        "settlement_margin",
        "settlement_fee",
        "delivery_price",
    }


def test_build_uses_business_keys():
    assert RESEARCH_KEY_FIELDS["fund_nav"] == ("fund_code", "announced_at")
    assert RESEARCH_KEY_FIELDS["fut_settle"] == ("futures_code", "trade_date")
    assert set(RESEARCH_VALUE_FIELDS["fund_nav"]) == {
        "unit_nav",
        "accumulated_nav",
        "unit_nav_return_pct",
        "accum_nav_return_pct",
    }
    assert set(RESEARCH_VALUE_FIELDS["fut_settle"]) == {
        "settlement_price",
        "settlement_margin",
        "settlement_fee",
        "delivery_price",
    }


def test_build_ingests_fund_nav_rows(tmp_path: Path):
    state = _state(
        tmp_path,
        "fund_nav",
        "fund_nav.v1",
        [
            _fund_nav_row(),
            _fund_nav_row(
                fund_code="000002.OF",
                announced_at=date(2026, 12, 10),
                unit_nav=Decimal("2.5000"),
            ),
        ],
    )
    assert len(state.fund_nav) == 2
    row = state.fund_nav[("000001.OF", date(2026, 12, 11))]
    assert row["unit_nav"] == Decimal("1.2345")
    assert row["accumulated_nav"] == Decimal("3.4567")
    # 源侧无收益率字段 → NULL，不补 0（C10）。
    assert row["unit_nav_return_pct"] is None
    assert row["accum_nav_return_pct"] is None
    assert row["as_of"] == AS_OF
    assert row["batch_id"] == "ing-test-fund_nav"
    assert "fund_nav" not in state.unmodeled_research
    assert state.issues == []


def test_build_ingests_fut_settle_rows(tmp_path: Path):
    state = _state(
        tmp_path,
        "fut_settle",
        "fut_settle.v1",
        [
            _fut_settle_row(),
            _fut_settle_row(
                futures_code="IC2612.CFE",
                trade_date=date(2026, 12, 10),
                settlement_price=Decimal("6012.8"),
                settlement_fee=Decimal("0.31"),
            ),
        ],
    )
    assert len(state.fut_settle) == 2
    row = state.fut_settle[("IF2612.CFE", date(2026, 12, 11))]
    assert row["settlement_price"] == Decimal("4123.4")
    assert row["settlement_fee"] == Decimal("0.23")
    # 源无保证金金额 / delivery_fee 是手续费非价格 → NULL，不补 0（C10）。
    assert row["settlement_margin"] is None
    assert row["delivery_price"] is None
    assert row["as_of"] == AS_OF
    assert state.issues == []


def test_full_key_duplicate_is_struct02(tmp_path: Path):
    nav = _state(
        tmp_path / "nav",
        "fund_nav",
        "fund_nav.v1",
        [_fund_nav_row(), _fund_nav_row(unit_nav=Decimal("9.9999"))],
    )
    assert len(nav.fund_nav) == 1
    assert {issue.rule_id for issue in nav.issues} == {"STRUCT-02"}

    fut = _state(
        tmp_path / "fut",
        "fut_settle",
        "fut_settle.v1",
        [_fut_settle_row(), _fut_settle_row(settlement_price=Decimal("1.0"))],
    )
    assert len(fut.fut_settle) == 1
    assert {issue.rule_id for issue in fut.issues} == {"STRUCT-02"}


def test_two_datasets_are_quality_checked_and_not_fk():
    for endpoint in ("fund_nav", "fut_settle"):
        assert endpoint in RESEARCH_STATE_TABLES, endpoint
        assert endpoint not in RESEARCH_INSTRUMENT_ENDPOINTS, endpoint


def test_fund_nav_skips_trade_date_rules(tmp_path: Path):
    state = _state(tmp_path, "fund_nav", "fund_nav.v1", [_fund_nav_row()])
    report = run_quality_checks(state)
    assert _rule(report, "RES-01").evaluated == 0
    assert _rule(report, "RES-04").evaluated == 0
    assert report.blocker_violations == []


def test_fut_settle_applies_trade_date_rules(tmp_path: Path):
    state = _state(tmp_path, "fut_settle", "fut_settle.v1", [_fut_settle_row()])
    report = run_quality_checks(state)
    assert _rule(report, "RES-01").evaluated == 1
    assert _rule(report, "RES-04").evaluated == 1
    assert report.blocker_violations == []

    bad = _state(
        tmp_path / "bad",
        "fut_settle",
        "fut_settle.v1",
        [_fut_settle_row(trade_date=date(2026, 12, 12))],
    )
    bad_report = run_quality_checks(bad)
    assert "RES-01" in {v.rule_id for v in bad_report.blocker_violations}


def test_res02_negative_guards(tmp_path: Path):
    nav = _state(
        tmp_path / "nav",
        "fund_nav",
        "fund_nav.v1",
        [_fund_nav_row(unit_nav=Decimal("-1.2"))],
    )
    report = run_quality_checks(nav)
    details = [v.detail for v in report.blocker_violations if v.rule_id == "RES-02"]
    assert any("unit_nav" in detail for detail in details), details

    fut = _state(
        tmp_path / "fut",
        "fut_settle",
        "fut_settle.v1",
        [_fut_settle_row(settlement_price=Decimal("-1"), settlement_fee=Decimal("-0.5"))],
    )
    report = run_quality_checks(fut)
    details = [v.detail for v in report.blocker_violations if v.rule_id == "RES-02"]
    assert any("settlement_price" in detail for detail in details), details
    assert any("settlement_fee" in detail for detail in details), details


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
    for endpoint in ("fund_nav", "fut_settle"):
        name, columns, pk, state_attr = RESEARCH_TABLES[endpoint]
        assert state_attr == endpoint
        schema_columns, schema_pk = tables[name]
        assert set(columns) == schema_columns, set(columns) ^ schema_columns
        assert pk == schema_pk, (pk, schema_pk)

    rows = {
        "fund_nav": (_fund_nav_row(),),
        "fut_settle": (_fut_settle_row(),),
    }
    schemas = {"fund_nav": "fund_nav.v1", "fut_settle": "fut_settle.v1"}
    for endpoint in rows:
        state = _state(tmp_path / endpoint, endpoint, schemas[endpoint], list(rows[endpoint]))
        statements = build_statements(state)
        table_name = RESEARCH_TABLES[endpoint][0]
        assert any(table_name in stmt.sql for stmt in statements), endpoint


def test_ingest_config_lists_two_datasets():
    config = yaml.safe_load((ROOT / "services/ingest/config/ingest.yaml").read_text(encoding="utf-8"))
    datasets = config["research"]["datasets"]
    for endpoint in ("fund_nav", "fut_settle"):
        assert endpoint in datasets, endpoint

