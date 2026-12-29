#!/usr/bin/env bash
# Exercise the real deploy helpers without contacting a cluster.
set -eo pipefail
if (( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] < 403 )); then
  exit 77  # read_env_from_file requires namerefs.
fi
cd "$(dirname "${BASH_SOURCE[0]}")/.."
DEPLOY_CONF_DIR="${1:?temporary test directory required}"
DEPLOY_ENV_FILE="$DEPLOY_CONF_DIR/.env.custom"

source ./common.sh
source ./global_vars.sh
source ./envfile_handler.sh
source ./template_handler.sh
source ./component_handler.sh
source ./deploy_handler.sh

read_env_from_file "$CUSTOM_ENV_FILE" DEPLOY_VARS
DEPLOY_VARS[WEB_IMAGE]=web:test
DEPLOY_VARS[WEB_SERVICE_SCHEME]=https
DEPLOY_VARS[IDENTITY_SVC_URL]=http://identity
DEPLOY_VARS[MANAGER_SVC_URL]=http://manager
DEPLOY_VARS[MANAGER_WEB_RESOLVER]=127.0.0.1
DEPLOY_VARS[OBS_URL]=http://obs
render_component_files web >/dev/null
yq -o=json 'select(.kind == "Deployment")' "$CONF_DIR/web.yaml" > "$CONF_DIR/rendered.json"

kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_kind_path() { echo "/$1"; }
kctl_patch_strategic() {
  if [[ "$1" == /Deployment/* ]]; then printf '%s\n' "$2" > "$CONF_DIR/patch.json"; fi
  echo 200
}
kctl_patch() { echo 200; }
reconcile_web_tls
