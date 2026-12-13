"""L216：东财板块行情 dc_index 的 ODS→DWD→质量 链路校验。

背景（2026-12-14）：ingest 适配层与 ODS 白名单早已有 dc_index，但 warehouse 侧
（ods/loader.py、dwd/build.py、load.py、quality/checks.py）四处全缺消费方 →
批次落 ODS 后无人消费 → dwd_dc_index 恒 0 行 → 概览页「板块」tab 三个指标全空，
且 L215d 之前还会把「没有数据」显示成「上涨板块 0 家」（结论式误导）。

板块不是证券：主键是 board_code（如 BK0145.DC），不走 dim_instrument 外键，
因此 dc_index 不得进 RESEARCH_INSTRUMENT_ENDPOINTS（否则 RES-03 会全量误报）。
"""

from __future__ import annotations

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
TRADE_DATE = date(2026, 12, 11)


def _dc_row(**overrides) -> dict:
    row = {
        "board_code": "BK0145.DC",
        "board_name": "上海板块",
        "leading_name": "悦心健康",
        "leading_code": "SZSE:002162",
        "pct_change": Decimal("-0.05"),
        "leading_pct": Decimal("10.12"),
        "total_mv": Decimal("932375628.8"),
        "turnover_rate": Decimal("1.23"),
        "up_num": 12,
        "down_num": 30,
        "idx_type": "地域板块",
        "level": None,
        "trade_date": TRADE_DATE,
    }
    row.update(overrides)
    return row


def _batch(rows: list[dict]) -> Batch:
    return Batch(
        batch_id="ing-test-dc_index",
        endpoint="dc_index",
        schema="dc_index.v1",
        source=SourceRef(source="tushare.research.fixture", as_of=AS_OF, fetched_at=FETCHED_AT),
        rows_total=len(rows),
        rows_rejected=0,
        rows=rows,
    )


def _state(tmp_path: Path, rows: list[dict]):
    write_batch(tmp_path / "internal", _batch(rows))
    return build_dwd(load_batches(tmp_path / "internal", origin="internal"))


def test_loader_registers_dc_index_with_board_code_id_field():
    assert "dc_index" in RESEARCH_ENDPOINTS
    assert ENDPOINT_SCHEMAS["dc_index"] == "dc_index.v1"
    spec = RESEARCH_ROW_SPECS["dc_index.v1"]
    # 板块主键是板块代码，不是 instrument_id。
    assert spec["id_field"] == "board_code"
    assert "board_name" in spec["required"]


def test_build_uses_board_code_and_trade_date_as_key():
    assert RESEARCH_KEY_FIELDS["dc_index"] == ("board_code", "trade_date")
    assert "board_name" in RESEARCH_VALUE_FIELDS["dc_index"]


def test_build_ingests_dc_index_rows(tmp_path: Path):
    state = _state(tmp_path, [_dc_row(), _dc_row(board_code="BK1184.DC", board_name="算力概念")])
    assert len(state.dc_index) == 2
    assert (("BK0145.DC", TRADE_DATE) in state.dc_index)
    row = state.dc_index[("BK0145.DC", TRADE_DATE)]
    assert row["board_name"] == "上海板块"
    assert row["up_num"] == 12
    assert row["trade_date"] == TRADE_DATE
    assert "dc_index" not in state.unmodeled_research
    assert state.issues == []


def test_dc_index_does_not_trigger_res03_instrument_fk(tmp_path: Path):
    # 板块代码不在 dim_instrument 里是正常的；RES-03 不得因此误报。
    assert "dc_index" not in RESEARCH_INSTRUMENT_ENDPOINTS
    state = _state(tmp_path, [_dc_row()])
    report = run_quality_checks(state)
    assert "RES-03" not in {v.rule_id for v in report.blocker_violations}


def test_dc_index_state_is_quality_checked():
    # 进了 state 就必须进质量检查表，否则数据静默绕过全部 RES 规则。
    assert "dc_index" in RESEARCH_STATE_TABLES


def test_dc_index_load_columns_match_schema(tmp_path: Path):
    import re

    text = (ROOT / "warehouse/dwd/schema.sql").read_text(encoding="utf-8")
    table = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", re.S)
    column = re.compile(r"^\s{4}([a-z][a-z0-9_]*)\s+\S", re.M)
    schema_cols = {name: set(column.findall(body)) for name, body in table.findall(text)}
    name, columns, pk, state_attr = RESEARCH_TABLES["dc_index"]
    assert name == "dwd_dc_index"
    assert state_attr == "dc_index"
    assert set(columns) == schema_cols[name], set(columns) ^ schema_cols[name]
    assert pk == ("board_code", "trade_date")
    state = _state(tmp_path, [_dc_row()])
    statements = build_statements(state)
    dc = [st for st in statements if "dwd_dc_index" in st.sql]
    assert dc, "dc_index 行没有生成任何 INSERT"


def test_ingest_config_lists_dc_index():
    # 配置是生产 production-sync.sh 的数据集来源：配置漏列 = 永远不拉。
    config = yaml.safe_load((ROOT / "services/ingest/config/ingest.yaml").read_text(encoding="utf-8"))
    assert "dc_index" in config["research"]["datasets"]


def test_dc_index_pct_change_uses_level_guard(tmp_path: Path):
    # pct_change 是水平百分比（不是 *_pct 后缀的增速字段），仍套 ±1000 护栏。
    state = _state(tmp_path, [_dc_row(pct_change=Decimal("12345"))])
    report = run_quality_checks(state)
    assert "RES-02" in {v.rule_id for v in report.blocker_violations}
