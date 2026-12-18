# 一次性 seed Job 重跑 / 失败判读（ADR-003）

- runbook_id: RB-SEED-001
- owner: A13（执行）· A1（ingest 实现）· H4（数据口径）
- 最后演练: 待 S1 首次演练（date TBD）
- 关联告警: `IngestLagHigh`、`DailyCloseRefreshMissed`、`DataSourceUnavailable`、`StalePageNotMarked`
- 关联 SLO: asof_freshness、availability_trading
- 关联 ADR: [ADR-003 P0 worker：one-shot seed job](docs/adr/ADR-003-p0-worker-seed.md)

## 症状

满足任一条即进入本流程：

1. `kubectl -n <ns> get job <release>-seed` 显示 `Failed`（`backoffLimit: 0` 不会自动重试，失败即终态）。
2. `DailyCloseRefreshMissed` / `IngestLagHigh` 触发，且确认不是上游 tushare 故障（转 [数据源不可用](docs/runbook/data-source-outage.md)）。
3. 页面数据 `as_of` 停在某个旧时点，`staleness_ms > 900000` 且长期不刷新。
4. seed Job 的 Pod 处于 `OOMKilled` / `DeadlineExceeded`（超过 `seed.activeDeadlineSeconds`，默认 3600s）。

## 影响

- P0 数据是「seed 时刻的数据」：seed 失败 = 数据停在上一批，`as_of` 不前进；页面必须如实标 stale。
- 失败不写半成品（进程侧 fail-closed + 批次唯一键 + 幂等 upsert），所以「重跑」是安全的默认动作。
- 审计 manifest 必须落 PVC `<release>-seed-data`；卷没挂上时进程会直接拒绝写入（`INGEST_STRICT_AUDIT_ROOT=1`），属预期失败而非数据损坏。

## 判断（≤5 分钟）

按顺序定位，每步记录时间戳：

1. 看 Job 状态与完成时间：`kubectl -n <ns> get job <release>-seed -o wide`，再 `kubectl -n <ns> describe job <release>-seed`。
2. 看容器日志：`kubectl -n <ns> logs job/<release>-seed --all-containers`，定位失败步骤（`sync-instruments` → `sync-bars` → `sync-research` → `warehouse.load`）。
3. 区分五类根因：① 凭据缺失/失效（`PG_DSN`/`TUSHARE_TOKEN` 来自 Secret `seed.secretName`）；② 上游限流或积分不足（`429`、`-2002`、`-2003`）；③ PVC 未绑定或权限不足（`Read-only file system`、`audit manifest root ... is on the container root filesystem device`）；④ 资源不足（`OOMKilled`、`DeadlineExceeded`）；⑤ **出站被 NetworkPolicy 拦掉**（连接超时/ `ETIMEDOUT` 但上游本身正常）——集群 egress 默认拒绝，seed 只能走 `networkPolicy`/ `seed.egress.externalEgress` 里显式声明的 CIDR，漏声明就是静默连不上（见下方止血第 7 条）。
4. 确认没有并发实例：`parallelism: 1` + 进程内 advisory lock，第二个实例非 0 退出；对照批次记录表 `max(started_at)` 与 Job 的 `completionTime`。
5. 若渲染期就失败（例如 `seed.secretName` 未配置、`seed.persistence.enabled=false`），chart 会直接 `fail` 而不产生 Job —— 看 `helm upgrade` 的输出。

## 止血

目标：**15 分钟内让数据前进一个批次，或明确停在 stale 并告知 H5**。

1. 修复根因后重跑（推荐，幂等）。Job spec 不可变，所以先删旧 Job 再重新部署：

```bash
kubectl -n <ns> delete job <release>-seed --ignore-not-found
helm upgrade <release> infra/helm/market-sense -n <ns> -f <values> \
  --set seed.enabled=true --set seed.secretName=<ingest-secret>
```

2. 不重新部署、直接从 chart 渲染的一次性 Job 创建（ADR-003「触发途径」第 3 条）：

```bash
helm template <release> infra/helm/market-sense -n <ns> -f <values> \
  --set seed.enabled=true --set seed.secretName=<ingest-secret> \
  --show-only templates/seed-job.yaml > /tmp/seed-job.yaml
kubectl -n <ns> apply -f /tmp/seed-job.yaml
kubectl -n <ns> logs job/<release>-seed -f
```

3. 凭据问题：只改 Secret，**不要把凭据写进 values 或提交仓库**。

```bash
kubectl -n <ns> create secret generic <ingest-secret> \
  --from-literal=PG_DSN=<dsn> --from-literal=TUSHARE_TOKEN=<token> \
  --dry-run=client -o yaml | kubectl apply -f -
```

4. 上游限流/积分不足：按 [数据源不可用](docs/runbook/data-source-outage.md) 处理；seed 侧不加重试（`backoffLimit: 0`）。
5. 审计卷问题：确认 `<release>-seed-data` PVC 为 `Bound`；容量不足时扩卷（`seed.persistence.size`）后重跑，**不要改挂 emptyDir**。
6. 若确认是本次发布引入：转 [发布回滚](docs/runbook/release-rollback.md) 先回滚，再排查。
7. 出站被拦：确认 `kubectl -n <ns> get networkpolicy <release>-seed-egress` 存在，且 `seed.egress.externalEgress` 里有上游端点的 CIDR + 端口（空列表 = 全部拒绝，属 fail-closed 预期）。补声明后重新渲染重跑，**不要**把 `0.0.0.0/0` 加进去——那等于关掉 H5-R10 边界。

禁止：手工改生产 Deployment/Pod、手工改数据库、把 `backoffLimit` 临时调大当重试队列、绕过 pipeline 直接 `kubectl exec` 补数据。

## 升级

- 15 分钟未止血 → 升级 H4 + A1 + lead（P1）。
- 涉及授权/合规（tushare 商用范围、展示口径）→ 立即升级 H5 与 F1/F3 跟踪人，不得自行判断。
- 涉及审计证据缺失（manifest 未落 PVC）→ 升级 H4，按审计事件补记，**不得补写 manifest**。
- 生产操作只能 A13 执行且需 H5 确认；A13 不批准自己的操作。

## 复盘

- 24 小时内出时间线（检测→止血→恢复），标注失败步骤、退出码、影响批次与 stale 持续时长。
- 48 小时内补：最近一次成功 seed 时间的可观测性、告警阈值、本 runbook 增补。
- 追踪项登记到 `docs/metrics/` 的 SLO 事故表；未关闭前该告警不得调低阈值。

## 验证命令（恢复判据）

```bash
# 1) Job 已成功（看 SUCCEEDED=1 与完成时间前进）
kubectl -n <ns> get job <release>-seed -o wide
# 2) 最近一次成功 seed 时间（Job 结束后指标停止上报属预期）
curl -s localhost:9090/api/v1/query \
  --data-urlencode 'query=time()-batch_job_last_success_timestamp_seconds{job="ingest-realtime"}' | jq '.data.result'
# 3) 页面 stale 标记与数据年龄一致
curl -s localhost:9090/api/v1/query \
  --data-urlencode 'query=market_page_stale_flag' | jq '.data.result'
# 4) 审计 manifest 落在持久卷（不是容器 rootfs）：Job 的 Pod 跑完即退出，不能再 exec，
#    用一次性调试 Pod 挂同一个 PVC 查看
#    overrides 只有一个 JSON（spec 内同时给 securityContext 与 volume），故用文件而非多个 --overrides
cat > /tmp/seed-audit-check.json <<'EOF'
{"apiVersion":"v1","kind":"Pod","metadata":{"name":"seed-audit-check"},
 "spec":{"restartPolicy":"Never",
  "securityContext":{"runAsUser":10001,"runAsGroup":10001,"fsGroup":10001},
  "containers":[{"name":"c","image":"busybox:1.36","command":["ls","-l","/data/audit"],
    "volumeMounts":[{"name":"d","mountPath":"/data"}]}],
  "volumes":[{"name":"d","persistentVolumeClaim":{"claimName":"<release>-seed-data"}}]}}
EOF
kubectl -n <ns> apply -f /tmp/seed-audit-check.json
kubectl -n <ns> logs seed-audit-check
kubectl -n <ns> delete pod seed-audit-check --ignore-not-found
```
