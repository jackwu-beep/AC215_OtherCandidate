# 包含 PostgreSQL 的完整共享回归

完整数据库验收必须提供真实、隔离的 PostgreSQL 测试库，不能把数据库用例的 skip 算作通过。不配置数据库的快速检查可以保留，但必须单独报告跳过数量。

先完成 [测试依赖安装](../test/README.md#native-test-environment)，包括 `services/api/requirements-postgres.txt`、App依赖、认证附加依赖和本机Tesseract。数据库使用 PostgreSQL 15+；下方本机方式与本轮验收使用同类临时原生实例，不启动业务API或worker。

## 已有独立测试库

通过本机私有环境设置 `IBB_TEST_POSTGRES_URL`，指向允许创建和删除临时schema的专用测试库。不要使用业务库或将包含密码的连接串提交到Git。

```sh
: "${IBB_TEST_POSTGRES_URL:?请先设置独立 PostgreSQL 测试库连接串}"
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s test -v
```

第一行让遗漏配置直接失败，避免无意中再次跳过整批数据库验收。连接失败、依赖缺失和测试失败也必须解决，不能改用mock冒充数据库通过。

## 没有测试库：启动临时本机实例

从仓库根目录运行。需要 `initdb`、`pg_ctl`、`createdb` 已在PATH中；macOS使用Homebrew PostgreSQL 15时可先运行 `export PATH="$(brew --prefix postgresql@15)/bin:$PATH"`。

以下代码新建私有临时目录、随机密码、仅监听本机的随机端口，结束后停止这个实例。它不使用或停止已有PostgreSQL服务。不要以root运行 `initdb`。

```sh
(
set -eu
umask 077
ibb_test_pg_root="$(mktemp -d /tmp/ibb-pg-tests.XXXXXX)"
ibb_test_pg_port="$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1])
PY
)"
ibb_test_pg_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
printf '%s\n' "$ibb_test_pg_password" > "$ibb_test_pg_root/password"
trap 'pg_ctl -D "$ibb_test_pg_root/data" -m fast -w stop >/dev/null 2>&1 || true; rm -f "$ibb_test_pg_root/password"' EXIT
initdb -D "$ibb_test_pg_root/data" -U ibb_test_admin \
  --auth-host=scram-sha-256 --auth-local=scram-sha-256 \
  --pwfile="$ibb_test_pg_root/password" --no-locale --encoding=UTF8 \
  > "$ibb_test_pg_root/initdb.log" 2>&1
pg_ctl -D "$ibb_test_pg_root/data" -l "$ibb_test_pg_root/postgres.log" \
  -o "-p $ibb_test_pg_port -h 127.0.0.1 -k $ibb_test_pg_root" -w start
PGPASSWORD="$ibb_test_pg_password" createdb -h 127.0.0.1 -p "$ibb_test_pg_port" \
  -U ibb_test_admin ibb_shared_regression
export IBB_TEST_POSTGRES_URL="postgresql://ibb_test_admin:$ibb_test_pg_password@127.0.0.1:$ibb_test_pg_port/ibb_shared_regression"
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s test -v
)
```

这组共享测试使用本地fixture或mock模型，不调用付费provider。PostgreSQL连接和事务本身是真实的；各测试创建随机schema并在结束时清理。测试完成后可删除自己刚生成的临时目录；数据库、密码和运行日志不进入Git。

## 验收要求

- 数据库用例必须实际执行，不能出现 PostgreSQL / DSN 缺失导致的skip。
- 全部共享测试零错误、零失败；原始photo4如仍缺失，单独报告该一项skip。不要拿替代图片补成通过。
- 核对并发claim、锁、过期租约、SQLite迁移、goal记忆、用户隔离和跳转回执等数据库测试。
- 不触碰业务库，不复制真实预算账本，不增加模型额度。

本轮真实运行结果见 [PostgreSQL共享回归证据](evidence/postgres-regression-20261105/verification.json)。它补充此前的 [无数据库换机检查](evidence/test-portability-20261105/verification.json)，保留旧记录的81项skip，不回写历史结果。
