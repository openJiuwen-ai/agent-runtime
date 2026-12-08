#!/usr/bin/env bash
[ -n "${_DEPLOY_IMPORT_DEFAULTS_HANDLER_SH:-}" ] && return 0
_DEPLOY_IMPORT_DEFAULTS_HANDLER_SH=1

# import_defaults_handler.sh —— deploy.sh init：将 conf/agentserver.json（或 --from）直连写入管理面 DB
# 选库：-mn / INIT_MANAGER_NS → 未显式配置时派生 MANAGER_DB_NAME（mysql/mariadb: manager_<mn>）
#       / MANAGER_PG_SCHEMA（postgresql: schema=mn）；.env.custom 显式值优先不覆盖
# 运行面：-n / NAMESPACE → 写入模板 namespace
# 连通：可解析 DB_HOST → 本机 mysql/psql；否则 NodePort；再否则 kubectl/oc exec 进 DB Pod

_init_cli() { # → stdout: kubectl|oc
  if command -v kubectl >/dev/null 2>&1; then
    echo kubectl
  elif command -v oc >/dev/null 2>&1; then
    echo oc
  else
    error "init 需要 kubectl 或 oc（直连失败时用于 exec 进数据库 Pod）"
  fi
}

_init_tcp_ok() { # $1=host $2=port
  local host="$1" port="$2"
  if command -v nc >/dev/null 2>&1; then
    nc -z -w 2 "$host" "$port" >/dev/null 2>&1 && return 0
  fi
  # bash /dev/tcp fallback
  (exec 3<>"/dev/tcp/$host/$port") >/dev/null 2>&1 && { exec 3<&-; exec 3>&-; return 0; }
  return 1
}

_init_nodeport() { # $1=db_type → stdout: host:port 或空
  local db_type="$1" cli svc_name ns host port json
  cli=$(_init_cli) || return 1
  ns="${DEPLOY_VARS["BASE_SVC_NS"]:-default}"
  case "$db_type" in
    mariadb) svc_name=mariadb-nodeport;;
    mysql)   svc_name=mysql-nodeport;;
    postgresql) svc_name=postgresql-nodeport;;
    *) return 1;;
  esac
  json=$("$cli" get svc "$svc_name" -n "$ns" -o json 2>/dev/null) || return 1
  port=$(printf '%s' "$json" | yq -r '.spec.ports[0].nodePort // ""' 2>/dev/null)
  [ -n "$port" ] && [ "$port" != null ] || return 1
  host=$("$cli" get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null)
  [ -n "$host" ] || return 1
  echo "${host}:${port}"
}

_init_db_pod() { # $1=db_type → stdout: ns/pod
  local db_type="$1" cli ns pod label
  cli=$(_init_cli) || return 1
  ns=$(component_ns "$db_type" 2>/dev/null || echo "${DEPLOY_VARS["BASE_SVC_NS"]:-default}")
  label="app=${db_type}"
  pod=$("$cli" get pods -n "$ns" -l "$label" \
    --field-selector=status.phase=Running \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
  [ -n "$pod" ] || error "未找到运行中的 ${db_type} Pod（ns=$ns label=$label）；请确认基础库已部署"
  echo "${ns}/${pod}"
}

# 解析落库连接：设置 INIT_MODE=direct|exec 与相关变量
resolve_init_endpoint() {
  local db_type="${DEPLOY_VARS["DB_TYPE"]}" host port np
  host="${DEPLOY_VARS["DB_HOST"]}"
  port="${DEPLOY_VARS["DB_PORT"]}"
  INIT_MODE=""
  INIT_HOST=""
  INIT_PORT=""
  INIT_POD=""
  INIT_POD_NS=""

  if [ "${DEPLOY_VARS["ENABLE_EXTERNAL_DB"]}" = "true" ]; then
    INIT_MODE=direct
    INIT_HOST="$host"
    INIT_PORT="$port"
    info "init：外挂库 ${INIT_HOST}:${INIT_PORT}"
    return 0
  fi

  if _init_tcp_ok "$host" "$port"; then
    INIT_MODE=direct
    INIT_HOST="$host"
    INIT_PORT="$port"
    info "init：直连 ${INIT_HOST}:${INIT_PORT}"
    return 0
  fi

  if np=$(_init_nodeport "$db_type"); then
    INIT_HOST="${np%%:*}"
    INIT_PORT="${np##*:}"
    if _init_tcp_ok "$INIT_HOST" "$INIT_PORT"; then
      INIT_MODE=direct
      info "init：经 NodePort ${INIT_HOST}:${INIT_PORT}"
      return 0
    fi
  fi

  local loc
  loc=$(_init_db_pod "$db_type") || error "无法定位数据库 Pod"
  INIT_MODE=exec
  INIT_POD_NS="${loc%%/*}"
  INIT_POD="${loc#*/}"
  info "init：kubectl/oc exec → ${INIT_POD_NS}/${INIT_POD}"
}

# 构造传给 python --sql-command 的客户端 argv（写入全局数组 INIT_SQL_CMD）
build_init_sql_cmd() {
  local db_type="${DEPLOY_VARS["DB_TYPE"]}"
  local user="${DEPLOY_VARS["MANAGER_DB_USER"]}"
  local pass="${DEPLOY_VARS["MANAGER_DB_PASSWORD"]}"
  local dbname="${DEPLOY_VARS["MANAGER_DB_NAME"]}"
  local cli
  INIT_SQL_CMD=()

  if [ "$INIT_MODE" = direct ]; then
    case "$db_type" in
      mariadb|mysql)
        command -v mysql >/dev/null 2>&1 \
          || error "直连模式需要本机 mysql 客户端（或改用可 kubectl/oc exec 的环境）"
        # MYSQL_PWD 避免 -p 出现在进程列表；仍可能被同用户读取环境
        export MYSQL_PWD="$pass"
        INIT_SQL_CMD=(
          mysql -h "$INIT_HOST" -P "$INIT_PORT"
          -u "$user" --protocol=TCP --batch --raw --skip-column-names
          "$dbname"
        );;
      postgresql)
        command -v psql >/dev/null 2>&1 \
          || error "直连模式需要本机 psql 客户端（或改用可 kubectl/oc exec 的环境）"
        export PGPASSWORD="$pass"
        INIT_SQL_CMD=(
          psql -h "$INIT_HOST" -p "$INIT_PORT"
          -U "$user" -d "$dbname" -v ON_ERROR_STOP=1 -t -A
        );;
    esac
    return 0
  fi

  cli=$(_init_cli)
  case "$db_type" in
    mariadb|mysql)
      INIT_SQL_CMD=(
        "$cli" exec -i -n "$INIT_POD_NS" "$INIT_POD"
        -- env MYSQL_PWD="$pass" mysql -u "$user" --batch --raw --skip-column-names "$dbname"
      );;
    postgresql)
      INIT_SQL_CMD=(
        "$cli" exec -i -n "$INIT_POD_NS" "$INIT_POD"
        -- env PGPASSWORD="$pass" psql -U "$user" -d "$dbname" -v ON_ERROR_STOP=1 -t -A
      );;
  esac
}

run_init() {
  local src="$INIT_FROM" dialect schema="" out
  [ -f "$src" ] || error "缺少 $src
先执行 ./deploy.sh up runtime --render-only（或完整部署 runtime）生成 agentserver.json"
  command -v python3 >/dev/null 2>&1 || error "init 需要 python3"
  dialect="${DEPLOY_VARS["DB_TYPE"]}"
  [[ "$dialect" =~ ^(mariadb|mysql|postgresql)$ ]] \
    || error "DB_TYPE 非法: $dialect"

  if [ "$INIT_DRY_RUN" = 1 ]; then
    info "init --dry-run：$src → 管理面库 ${DEPLOY_VARS["MANAGER_DB_NAME"]}（运行面=${DEPLOY_VARS["NAMESPACE"]} 管理面=${INIT_MANAGER_NS}）"
    python3 "$SCRIPT_DIR/import_defaults.py" \
      --from "$src" --dialect "$dialect" \
      --runtime-namespace "${DEPLOY_VARS["NAMESPACE"]}" --dry-run \
      || error "init 预览失败"
    success "dry-run 完成（未写库）"
    return 0
  fi

  resolve_builtin_svc_locations
  resolve_init_endpoint
  build_init_sql_cmd

  [ "$dialect" = postgresql ] && schema="${DEPLOY_VARS["MANAGER_PG_SCHEMA"]:-$INIT_MANAGER_NS}"

  info "init：$src → ${DEPLOY_VARS["MANAGER_DB_NAME"]}（运行面=${DEPLOY_VARS["NAMESPACE"]} 管理面=${INIT_MANAGER_NS} mode=${INIT_MODE}）"
  # 注意：--sql-command 用 argparse.REMAINDER，其后不能再插单独的 "--"，
  # 否则会被当成未识别参数（见 import_defaults.py）
  # import_defaults.py 经 logging 输出到 stderr；2>&1 以便汇总成功摘要
  out=$(python3 "$SCRIPT_DIR/import_defaults.py" \
    --from "$src" --dialect "$dialect" --schema "$schema" \
    --runtime-namespace "${DEPLOY_VARS["NAMESPACE"]}" \
    --sql-command "${INIT_SQL_CMD[@]}" 2>&1) \
    || error "init 落库失败${out:+: $out}"
  success "$out"
}
