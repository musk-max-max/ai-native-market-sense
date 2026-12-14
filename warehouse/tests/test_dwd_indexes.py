"""L212 性能索引守门：warehouse/dwd/schema.sql 必须为 C 端视图依赖的 dwd 表建索引。

根因（生产实测 2026-12-14）：schema.sql 原先零二级索引，每表只有 *_pkey；
C 端 serving 视图的 MAX(trade_date) / DISTINCT ON (...) ORDER BY trade_date DESC
全表扫 11.7 万行，触发 services/market/src/plugin.ts 的 query_timeout=1000ms，
/v1/c-end/{overview,limits,themes/money-sentiment} 全部 500 (Query read timeout)。

本测试防的是：新增视图消费 trade_date 却忘加索引，性能静默退化。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "warehouse" / "dwd" / "schema.sql"
CEND_METRICS = ROOT / "warehouse" / "serving" / "c-end-metrics.sql"
CEND_THEMES = ROOT / "warehouse" / "serving" / "c-end-themes.sql"

INDEX = re.compile(
    r"CREATE INDEX IF NOT EXISTS (idx_\w+)\s+ON\s+(\w+)\s*\(([^)]*)\);",
    re.S,
)
CREATE_TABLE = re.compile(r"CREATE TABLE IF NOT EXISTS (\w+) \(")
MAX_TRADE_DATE = re.compile(r"MAX\(trade_date\)\s+FROM\s+(dwd_\w+)", re.I)
DISTINCT_ON_DATE = re.compile(r"FROM\s+(dwd_\w+)\s*\n?\s*ORDER BY instrument_id, trade_date DESC", re.I)


def _schema_text() -> str:
    return SCHEMA.read_text(encoding="utf-8")


def _indexes() -> dict[str, tuple[str, str]]:
    # L218：索引 DDL 允许跨行（长列表/注释分组），列清单归一为单空格便于精确比对。
    return {
        name: (table, re.sub(r"\s+", " ", cols.strip()))
        for name, table, cols in INDEX.findall(_schema_text())
    }


def test_all_expected_indexes_present() -> None:
    expected = {
        "idx_dwd_stock_bar_daily_trade_date": ("dwd_stock_bar_daily", "trade_date"),
        "idx_dwd_daily_basic_trade_date": ("dwd_daily_basic", "trade_date"),
        "idx_dwd_moneyflow_trade_date": ("dwd_moneyflow", "trade_date"),
        "idx_dwd_margin_trade_date": ("dwd_margin", "trade_date"),
        "idx_dwd_top_list_trade_date": ("dwd_top_list", "trade_date"),
        "idx_dwd_hk_hold_trade_date": ("dwd_hk_hold", "trade_date"),
        "idx_dwd_dc_index_trade_date": ("dwd_dc_index", "trade_date"),
        "idx_dwd_stk_limit_trade_date": ("dwd_stk_limit", "trade_date"),
        "idx_dwd_index_member_all_inst": ("dwd_index_member_all", "instrument_id, snapshot_date DESC"),
    }
    actual = _indexes()
    for name, (table, cols) in expected.items():
        assert name in actual, f"缺少索引 {name}"
        assert actual[name] == (table, cols), f"{name} 定义漂移：{actual[name]} != {(table, cols)}"


def test_index_target_tables_exist_in_same_file() -> None:
    tables = set(CREATE_TABLE.findall(_schema_text()))
    for name, (table, _cols) in _indexes().items():
        assert table in tables, f"{name} 指向的表 {table} 不在 schema.sql 中"


def test_every_view_scan_needing_latest_trade_date_has_index() -> None:
    """防回归：视图里 MAX(trade_date) 或 DISTINCT ON + trade_date DESC 消费的表必须有 (trade_date) 索引。"""
    view_text = CEND_METRICS.read_text(encoding="utf-8") + CEND_THEMES.read_text(encoding="utf-8")
    needed = set(MAX_TRADE_DATE.findall(view_text)) | set(DISTINCT_ON_DATE.findall(view_text))
    assert needed, "视图文本解析失败：未抽到任何 dwd 表"
    indexed_tables = {
        table for table, cols in _indexes().values() if cols == "trade_date"
    }
    missing = sorted(needed - indexed_tables)
    assert not missing, f"以下表被 C 端视图按 trade_date 扫描但缺索引：{missing}"


def test_indexes_are_idempotent() -> None:
    """所有索引 DDL 必须幂等（IF NOT EXISTS），且不得出现裸 CREATE INDEX。"""
    statements = [
        line.strip()
        for line in _schema_text().splitlines()
        if line.strip().upper().startswith("CREATE INDEX") or line.strip().upper().startswith("CREATE UNIQUE INDEX")
    ]
    assert len(statements) == len(_indexes()), f"索引语句数 {len(statements)} != 解析到 {len(_indexes())}"
    for stmt in statements:
        assert "IF NOT EXISTS" in stmt.upper(), f"非幂等索引语句：{stmt}"
