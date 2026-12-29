# AKshare 东方财富实时行情适配器（A1 写域）

> 合规前置（F1 residual / SEC-012）：AKshare 是爬虫封装东方财富公开接口，**无上游书面授权**。
> 用途限定**内部研究/展示域**；**C 端实时行情展示未放行**（待 H3/H4 裁）。本 README 的「已安装/可运行」
> 不代表 C 端商用放行。

## 安装

独立 venv（复用系统 pandas/bs4/lxml/requests，避免污染核心环境）：

```bash
python3 -m venv --system-site-packages services/ingest/.akvenv
services/ingest/.akvenv/bin/python -m pip install "akshare>=1.20"
```

> `.akvenv/` 已加入 `.gitignore`（`venv/` 同款，不随仓库入库）。依赖声明在
> [`requirements.txt`](requirements.txt)（`akshare>=1.20`，注释写明合规限制）。
> 核心 `pyproject.toml` **不**依赖 akshare（数据源 SDK 不进核心依赖，各适配器自持）。

## 运行（内部研究/展示域）

```bash
cd services/ingest
PYTHONPATH=src .akvenv/bin/python -c "
from market_ingest.adapters.akshare.adapter import AkshareAdapter
a = AkshareAdapter()
rows = a.list_realtime_quotes()   # 全市场实时快照（60 秒缓存）
print('行数:', len(rows))
"
```

## 测试

```bash
cd services/ingest
PYTHONPATH=src .akvenv/bin/python -m pytest tests/test_adapter_akshare.py -q
# 7 passed（板块涨跌停判定纯函数 + health 不额外消耗配额）
```

## 契约纪律（ports.py）

- `health()` **不额外消耗配额**：无缓存 → unavailable（不触发网络拉取）；有缓存 → 回显最近一次结果。
  与 `tushare/adapter.py:735` 同构（ports.py:69「适配器不得为探测健康额外消耗配额」）。
- 实时抓取失败 → `SourceUnavailableError`（`retry_after_s=60`），fail-closed 不臆断。
- 涨跌停判定按板块真实限制（主板 ±10% / 科创·创业 ±20% / 北交所 ±30%），不用 ±9.9% 硬编码。
- 数据缺失归 `NONE`，不猜不补。
