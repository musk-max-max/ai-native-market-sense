#!/usr/bin/env bash
# 起 E2E 真栈（A12 owns）。顺序（Lead m01015）：
#   postgres/redis/replay → db-migrate → ingress → warehouse-load → ingest-report → api/web → preflight
# 任一步 seed 非零 = 整栈 fail（api/web 仍起，让 /healthz 能报 data_ready=false）；
# 最终退出码 = seed 链第一个非零（不拿 preflight 的码覆盖它）；seed 全 0 才看 preflight。
# 用法：
#   bash tests/e2e/scripts/up.sh              # 首次/变更后：构建 + seed + 起栈
#   bash tests/e2e/scripts/up.sh --no-seed    # 跳过 seed（只验证栈能起）
#   bash tests/e2e/scripts/up.sh --no-build   # 复用已有镜像
# 依赖：docker + docker compose v2（无 docker 时明确报错退出，不静默跳过）。
set -euo pipefail

E2E_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$E2E_DIR"

NO_SEED=0
BUILD=(--build)
for arg in "$@"; do
  case "$arg" in
    --no-seed) NO_SEED=1 ;;
    --no-build) BUILD=() ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: 本机没有 docker。E2E 真栈必须有 docker + docker compose v2（见 README §环境要求）。" >&2
  echo "       无 docker 环境下只能跑静态校验：python3 tests/e2e/scripts/validate_compose.py" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: docker compose v2 不可用（需要 'docker compose' 子命令）。" >&2
  exit 1
fi

# 1) 先做 compose 静态断言：结构退化（断网/挂载/token/镜像职责）不该等到 up 之后才发现
python3 scripts/validate_compose.py --quiet

# 可选 override（H5 KD-ENT-01）：已授权/展示正向用例用
# `E2E_COMPOSE_OVERRIDE=docker-compose.entitlement-positive.yml E2E_COMPOSE_PROJECT=e2e-ent-positive`。
# 默认栈固定 internal_eval，不接受 E2E_ENTITLEMENT_TIER override。
COMPOSE=(docker compose -f docker-compose.yml)
if [ -n "${E2E_COMPOSE_OVERRIDE:-}" ]; then
  if [ ! -f "${E2E_COMPOSE_OVERRIDE}" ]; then
    echo "ERROR: E2E_COMPOSE_OVERRIDE 指向的文件不存在：${E2E_COMPOSE_OVERRIDE}" >&2
    exit 2
  fi
  COMPOSE+=(-f "${E2E_COMPOSE_OVERRIDE}")
fi
if [ -n "${E2E_COMPOSE_PROJECT:-}" ]; then
  COMPOSE+=(-p "${E2E_COMPOSE_PROJECT}")
fi
RUN=(run --rm)

# /state 用 host bind（宿主 tests/e2e/.state，便于 preflight/报告可查）。容器内 uid 10001 需可写：
# A2 m01112：warehouse/Dockerfile 的 /state 属主是 10001，但 host bind 的属主是宿主用户 → 显式放开写。
STATE_DIR="$E2E_DIR/.state"
mkdir -p "$STATE_DIR"
chmod 0777 "$STATE_DIR" 2>/dev/null || true
[ "${#BUILD[@]}" -gt 0 ] && RUN=(run --rm --build)

echo "==> 启动基础设施（postgres / redis / tushare-replay）"
"${COMPOSE[@]}" up -d --wait "${BUILD[@]}" postgres redis tushare-replay

SEED_RC=0
SEED_FAILED_STEP=""
if [ "$NO_SEED" -eq 0 ]; then
  run_seed_step() {  # $1=step name, $2=service
    echo "==> seed 第 $1 步：$2"
    set +e
    "${COMPOSE[@]}" --profile seed "${RUN[@]}" "$2"
    local rc=$?
    set -e
    if [ "$rc" -ne 0 ]; then
      SEED_FAILED_STEP="$1"
      echo "ERROR: seed 第 $1 步（$2）退出码 $rc —— 这是数据未就绪，不是 api/web 实现缺陷" >&2
      return "$rc"
    fi
    return 0
  }

  run_seed_step "0/4 db-migrate"  db-migrate          || SEED_RC=$?
  [ "$SEED_RC" -eq 0 ] && { run_seed_step "1/4 ingress" ingress || SEED_RC=$?; }
  [ "$SEED_RC" -eq 0 ] && { run_seed_step "2/4 warehouse-load" warehouse-load || SEED_RC=$?; }

  # report 无论前几步成败都要跑：让 /healthz 能给出 data_ready=false + 失败步骤
  if [ "$SEED_RC" -eq 0 ]; then
    run_seed_step "3/4 ingest-report" ingest-report || SEED_RC=$?
  else
    run_seed_step "3/4 ingest-report" ingest-report || true
  fi

  if [ -f .state/ingest-report.json ]; then
    echo "==> ingest-report：$(python3 - <<'PY'
import json
try:
    d = json.load(open(".state/ingest-report.json"))
    print(f"ready={d.get('ready')} failed_step={d.get('failed_step')} "
          f"reason={d.get('failed_reason')} quality={d.get('quality_level')}")
except Exception as exc:  # noqa: BLE001
    print(f"<不可读: {type(exc).__name__}>")
PY
)"
  else
    echo "ERROR: .state/ingest-report.json 缺失 —— 报告未写，data_ready 会按缺失处理（不掩盖）" >&2
  fi
else
  echo "==> 跳过 seed（--no-seed）：API 可能没有数据；preflight 会按 DATA_NOT_READY SKIP，不是 pass"
fi

echo "==> 启动 api / web"
"${COMPOSE[@]}" up -d --wait "${BUILD[@]}" api web

# L232：`up -d --wait` 在本 runner 上不等健康就返回（L231 实测：preflight 立跑拿到
# Connection refused 报 ENV_STACK_DOWN，但 30s 后 step11 转储时 api/web 全部 healthy
# ——纯竞态，非崩溃）。改为对宿主可达端点做显式健康轮询，确定性等待。
echo "==> 等待 api/web 就绪（health 轮询，最多 90s）"
WAIT_OK=0
WEB_HTTP=000
API_HTTP=000
for _ in $(seq 1 30); do
  WEB_HTTP=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 "${E2E_WEB_URL:-http://127.0.0.1:3000}/healthz" || echo 000)
  API_HTTP=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 "${E2E_API_URL:-http://127.0.0.1:8081}/healthz" || echo 000)
  if [ "$WEB_HTTP" = "200" ] && [ "$API_HTTP" = "200" ]; then
    WAIT_OK=1
    echo "  api/web 就绪（web=$WEB_HTTP api=$API_HTTP）"
    break
  fi
  echo "  ...等待中 web=$WEB_HTTP api=$API_HTTP"
  sleep 3
done
# L238：daemon 侧端口绑定诊断（L237 实测：compose config 端口齐、NetworkSettings.Ports={} 且
# compose ps PORTS 列空 → 配置对、daemon 没绑。需再证 HostConfig.PortBindings（daemon 收到没）
# 与 dockerd iptables 配置（--iptables=false 会让 -p 静默 no-op，这是 GH runner 常见配置）。
# 由 up.sh 在轮询超时分支里直接调用于发布端口诊断前。定义必须先于调用（bash 逐行执行）。
diag_port_bind() {
  {
    echo "== ④ HostConfig.PortBindings（daemon 是否收到发布规格）=="
    for c in api web; do
      "${COMPOSE[@]}" ps -q "$c" 2>/dev/null | while IFS= read -r cid; do
        [ -n "$cid" ] && docker inspect "$cid" --format "{{.Name}} portbindings={{json .HostConfig.PortBindings}} networkmode={{.HostConfig.NetworkMode}}" 2>/dev/null || true
      done || true
    done
    echo "== ⑤ dockerd 配置（iptables / bridge / rootless）=="
    (docker info 2>/dev/null | grep -iE 'iptables|rootless|bridge|network|server version' || echo "docker info 不可读")
    echo "== ⑥ 容器网络详情（Networks.app-net 的 IPAM 是否真实分配）=="
    for c in api web; do
      "${COMPOSE[@]}" ps -q "$c" 2>/dev/null | while IFS= read -r cid; do
        [ -n "$cid" ] && docker inspect "$cid" --format "{{.Name}} net={{json .NetworkSettings.Networks}}" 2>/dev/null || true
      done || true
    done
  } | err
}

if [ "$WAIT_OK" != "1" ]; then
  echo "ERROR: api/web 90s 内未就绪（web=$WEB_HTTP api=$API_HTTP）—— 基础设施失败，不是用例失败。" >&2
  echo "       排查：docker compose ps；api/web 容器日志；端口映射。" >&2
  # L233：把「宿主为何不可达」自证（免 admin 可读）——端口映射 + 容器内自连 + 宿主侧 ss。
  # L236：诊断直接以 ::error:: 发到 step8 自身 annotation（step10 的 emit 会因 check-run
  # annotation 上限/被 step11 容器 dump 挤掉而不可见——L234/L235 两轮实测均如此）。
  # 每行 ::error:: 都会被 GitHub 捕获为 step8 的 annotation，不依赖 step10/step11。
  echo "--- L233 宿主↔容器连通性诊断 ---"
  # L237：按「证据优先」重排并压缩到 annotation 上限内（每步 10 条）。
  # L236 实测：容器内自连全 200（api/web 打自己健康），但 {{.Ports}} 与 compose ps 的
  # PORTS 列对**所有**容器（含 tushare-replay 的 18081）都是空 —— 发布端口根本没建出来。
  # 三种候选根因须靠数据区分：①compose config 丢了 ports（repo 问题）②docker 没发布
  # （daemon 问题）③bridge/iptables 断（网络问题）。因此只发这三组证据，去掉已证三次的
  # 自连/直连/ss 噪声（自连 200 已定论，无需再证）。
  err() { sed -e 's/%/%25/g' -e 's/\r//g' | while IFS= read -r line; do [ -n "$line" ] && echo "::error::${line}"; done; }
  {
    echo "== ① compose config 端口（api/web/replay，merged 后）=="
    "${COMPOSE[@]}" config 2>/dev/null | python3 -c "
import sys,yaml
d=yaml.safe_load(sys.stdin)
for s in ('api','web','tushare-replay'):
    svc=(d.get('services') or {}).get(s,{})
    print(f\"{s}: ports={svc.get('ports')} network_mode={svc.get('network_mode')} networks={svc.get('networks')}\")
" 2>/dev/null || true
    echo "== ② 实际端口绑定（inspect NetworkSettings.Ports）=="
    for c in api web; do
      "${COMPOSE[@]}" ps -q "$c" 2>/dev/null | while IFS= read -r cid; do
        [ -n "$cid" ] && docker inspect "$cid" --format "{{.Name}} {{json .NetworkSettings.Ports}}" 2>/dev/null || true
      done || true
    done
    echo "== ③ compose ps ports（docker 视角）=="
    "${COMPOSE[@]}" ps --format '{{.Name}} {{.Ports}}' 2>/dev/null | grep -E 'api|web|replay' || true
  } | err
  # L238：daemon 侧证据（HostConfig.PortBindings / dockerd 配置 / 容器网络 IPAM）
  diag_port_bind
  echo "--- L233 诊断结束 ---"
  exit 2
fi

echo "==> preflight"
set +e
python3 scripts/preflight.py
PREFLIGHT_RC=$?
set -e

if [ "$SEED_RC" -ne 0 ]; then
  echo "ERROR: seed 链失败（步骤：${SEED_FAILED_STEP:-未知}，退出码 $SEED_RC）—— 栈/实现可能没问题，但数据没进来；不记 E2E 通过。" >&2
  exit "$SEED_RC"
fi
if [ "$PREFLIGHT_RC" -eq 1 ]; then
  echo "ERROR: preflight FAIL —— E2E 资产/配置有缺陷（compose/fixture/quarantine），见上方明细。" >&2
  exit 1
fi
if [ "$PREFLIGHT_RC" -eq 78 ]; then
  echo "WARN: preflight SKIP —— 栈已起，但数据/实现未就绪，E2E 用例会 skip（不是 pass）。" >&2
  # L231：ENV_STACK_DOWN 不是「数据/实现未就绪」的 WARN，而是基础设施**没起来**。
  # 它意味着 api/web 从宿主机不可达（L230 实测：up.sh exit 0 但 step9 全部 Connection refused）。
  # 必须在此让 up.sh 非零，否则 CI step8 绿、step9 红，且真因被「continue-on-error」吞掉。
  if grep -q "ENV_STACK_DOWN" .e2e-status.json 2>/dev/null; then
    echo "ERROR: preflight ENV_STACK_DOWN —— 真栈未就绪（需 docker compose up）；这是基础设施失败，不是用例失败。" >&2
    echo "       排查：docker compose ps；容器健康状态；api/web 端口映射；见 stack.log。" >&2
    exit 2
  fi
fi

echo
echo "栈已就绪：web=${E2E_WEB_URL:-http://127.0.0.1:3000} api=${E2E_API_URL:-http://127.0.0.1:8081} replay=${E2E_REPLAY_URL:-http://127.0.0.1:18081}"
echo "跑 E2E：cd tests/e2e && npm ci && npx playwright install chromium && npx playwright test"
