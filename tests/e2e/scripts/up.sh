#!/usr/bin/env bash
# 起 E2E 真栈（A12 owns）。顺序（Lead m01015）：
#   postgres/redis/replay → db-migrate → ingress → warehouse-load → ingest-report → api/web → 就绪验证
# 任一步 seed 非零 = 整栈 fail（api/web 仍起，让 /healthz 能报 data_ready=false）；
# 最终退出码 = seed 链第一个非零（不拿 preflight 的码覆盖它）；seed 全 0 才看就绪验证。
# 用法：
#   bash tests/e2e/scripts/up.sh              # 首次/变更后：构建 + seed + 起栈
#   bash tests/e2e/scripts/up.sh --no-seed    # 跳过 seed（只验证栈能起）
#   bash tests/e2e/scripts/up.sh --no-build   # 复用已有镜像
# 依赖：docker + docker compose v2（无 docker 时明确报错退出，不静默跳过）。
#
# L240（本文件大改）：app-net internal=true ⇒ 宿主端口发布是 no-op（docker docs：
# 「internal 网络没有到宿主网络接口的连接」；L237–L239 实测 HostConfig.PortBindings 有
# 规格、NetworkSettings.Ports={}）。因此**宿主 curl 永远不可达** api/web，旧轮询必失败。
# 就绪验证改为在 app-net **网络内** `compose exec`（daemon 通道，不经宿主网络），
# preflight/playwright 由 e2e-runner 容器在网络内跑（见 run_e2e.sh / e2e-runner.Dockerfile）。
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

# L240：就绪验证改在 app-net **网络内**（compose exec，经 daemon 通道，不经宿主网络）。
# 旧逻辑用宿主 curl 打 127.0.0.1:3000/8081 —— internal=true 网络端口发布是 no-op，
# 宿主永远拿 000（L237–L239 定论），90s 必超时。exec 到 api/web 容器内打自己 127.0.0.1 端口，
# 即「容器内自连」路径（L236 已证 200），可靠且不依赖宿主发布。
echo "==> 等待 api/web 就绪（网络内 exec 探针，最多 90s）"
WAIT_OK=0
WEB_HTTP=000
API_HTTP=000
for _ in $(seq 1 30); do
  # 在 api 容器内打自己（api 监听 8080）；在 web 容器内打自己（web 监听 3000）。
  API_HTTP=$("${COMPOSE[@]}" exec -T api node -e "fetch('http://127.0.0.1:8080/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" 2>/dev/null && echo 200 || echo 000)
  WEB_HTTP=$("${COMPOSE[@]}" exec -T web node -e "fetch('http://127.0.0.1:3000/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" 2>/dev/null && echo 200 || echo 000)
  if [ "$WEB_HTTP" = "200" ] && [ "$API_HTTP" = "200" ]; then
    WAIT_OK=1
    echo "  api/web 就绪（网络内 web=$WEB_HTTP api=$API_HTTP）"
    break
  fi
  echo "  ...等待中 web=$WEB_HTTP api=$API_HTTP"
  sleep 3
done

if [ "$WAIT_OK" != "1" ]; then
  echo "ERROR: api/web 90s 内未就绪（web=$WEB_HTTP api=$API_HTTP）—— 基础设施失败，不是用例失败。" >&2
  echo "       排查：docker compose ps；api/web 容器日志；compose exec 探针。" >&2
  # L240：诊断直发 step8 自身 annotation（L236 教训：annotation 捕获发生在产生它的步骤，
  # 跨步骤转发会被 step11 容器 dump 挤掉）。exec 探针结果即诊断——容器内自连 web/api。
  emit() { sed -e 's/%/%25/g' -e 's/\r//g' | while IFS= read -r line; do [ -n "$line" ] && echo "::error::${line}"; done; }
  {
    echo "== 网络内 exec 探针结果（api=$API_HTTP web=$WEB_HTTP）=="
    "${COMPOSE[@]}" ps --format '{{.Name}} {{.State}} {{.Health}}' 2>/dev/null | grep -E 'api|web|postgres|replay' || true
    echo "== api 容器日志（尾部 8 行）=="
    "${COMPOSE[@]}" logs api --no-color --tail=8 2>/dev/null || true
    echo "== web 容器日志（尾部 8 行）=="
    "${COMPOSE[@]}" logs web --no-color --tail=8 2>/dev/null || true
  } | emit
  exit 2
fi

echo
echo "栈已就绪：web=http://web:3000 api=http://api:8080 replay=http://tushare-replay:18080（app-net 网络内）"
echo "跑 E2E：cd tests/e2e && docker compose -f docker-compose.yml run --rm e2e-runner"
