#!/usr/bin/env bash
# E2E 探针执行器（L240）—— 在 app-net **网络内** 运行 preflight + playwright。
#
# 为什么必须在网络内（L237–L239 定论）：
#   app-net internal=true ⇒ 网络「没有到宿主网络接口的连接」（docker docs），宿主端口发布
#   是 no-op（HostConfig.PortBindings 有规格、NetworkSettings.Ports={}），宿主永远不可达
#   api/web/tushare-replay。探针（preflight/playwright/auth-seed/dbQuery）必须以服务名
#   （web:3000 / api:8080 / tushare-replay:18080）从**容器内**访问，才能保住
#   「无外网出口」红线（ingress 数据面仍在 app-net，结构上不可能打到真实 tushare）。
#
# 本脚本在 docker-compose.yml 的 `e2e-runner` 服务里运行（mcr.microsoft.com/playwright 镜像，
# 已带 chromium + node）。仓库以 rw 挂载（CI 临时 checkout），node_modules 由本脚本在容器内
# 生成（宿主 node_modules 是 macOS 二进制，不能复用）。退出码 = playwright 真实退出码。
set -euo pipefail

E2E_DIR="/repo/tests/e2e"
cd "$E2E_DIR"

# 1) 容器内依赖：@playwright/test（镜像自带 chromium，版本由 package.json 决定）。
#    用 npm（镜像自带）而非 pnpm（不在镜像里），--no-audit/--no-fund 加速。
if [ ! -d node_modules/@playwright/test ]; then
  echo "==> e2e-runner: npm install（容器内）"
  npm install --no-audit --no-fund --no-save 2>&1 | tail -n 5 || true
fi

# 2) dbQuery 用 psql 直连 postgres（PG_DSN=postgres://...@postgres:5432/market）；
#    镜像缺 psql，装 postgresql-client（playwright noble 镜像有 apt）。
if ! command -v psql >/dev/null 2>&1; then
  echo "==> e2e-runner: apt-get install postgresql-client"
  apt-get update -qq 2>&1 | tail -n 2 || true
  apt-get install -y -qq postgresql-client 2>&1 | tail -n 2 || true
fi

# 3) preflight（网络内探针：web:3000 / api:8080 / tushare-replay:18080 由服务名可达）。
echo "==> e2e-runner: preflight"
python3 scripts/preflight.py --json .e2e-status.json
PRC=$?
echo "==> e2e-runner: preflight exit=$PRC"
[ "$PRC" -eq 0 ] || [ "$PRC" -eq 78 ] || exit "$PRC"

# 4) playwright（网络内：baseURL=http://web:3000）。
echo "==> e2e-runner: playwright test"
set +e
npx playwright test 2>&1 | tee e2e.log
RC=${PIPESTATUS[0]}
set -e
echo "==> e2e-runner: playwright exit=$RC"
exit "$RC"
