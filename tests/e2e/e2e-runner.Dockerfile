# E2E 探针执行器（L240）—— playwright 浏览器 + node + python3 + psql。
# 在 app-net **网络内** 运行 preflight + playwright（L237–L239：internal=true 网络无宿主端口
# 可达，探针必须从容器内以服务名访问 api/web/tushare-replay）。
# 用 mcr.microsoft.com/playwright 官方镜像：自带 chromium + node + python3，apt 可装 psql。
# 仓库以 rw 挂载 /repo（CI 临时 checkout），node_modules 在容器内生成（宿主的是 macOS 二进制）。
FROM mcr.microsoft.com/playwright:v1.64.1-noble

USER root
RUN apt-get update -qq && apt-get install -y -qq postgresql-client curl >/dev/null 2>&1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /repo

# 无 ENTRYPOINT：由 run_e2e.sh 编排（compose run --rm e2e-runner），退出码即 playwright 真实码。
CMD ["/bin/bash", "-c", "bash /repo/tests/e2e/scripts/run_e2e.sh"]
