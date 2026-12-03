#!/usr/bin/env bash
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
set -eu
source "$1/kubectl.sh"
source "$1/deploy_handler.sh"
source "$1/global_vars.sh"
source "$1/var_handler.sh"
source "$1/template_handler.sh"
source "$1/component_handler.sh"
CONF_DIR="$2"
TEMPLATE_DIR="$1/templates"
SCRIPT_DIR="$1"
DEPLOY_VARS[WEB_TLS_VERIFY]="$3"
DEPLOY_VARS[WEB_TLS_HOSTS]="browser.example.test"
is_k8s_cluster() { return 1; }
in_array() { local item="$1"; shift; [[ " $* " == *" $item "* ]]; }
error() { echo "$*" >&2; exit 1; }
# Render the shipped Web template with the same mode normalization used by deploy.sh.
for placeholder in $(extract_placeholders "$TEMPLATE_DIR/web.template.yaml"); do
    key="${placeholder#<<}"; key="${key%>>}"; : "${DEPLOY_VARS[$key]:=fixture}"
done
DEPLOY_VARS[WEB_REPLICAS]=2
DEPLOY_VARS[WEB_IMAGE]=web:latest
resolve_web_tls_mode
render_component_files web >/dev/null
KCTL_SERVER=https://cluster.test
KCTL_TOKEN=test
fixture_certificate="$4"
kctl_http() {
    jq -n --arg cert "$fixture_certificate" '{spec:{host:"web.example.test",tls:{certificate:$cert}}}' > "$3"
    echo 200
}
python3() {
    [[ "${DEPLOY_VARS[WEB_TLS_VERIFY]}" == true && "$3" == browser.example.test,web.example.test ]] || return 1
    echo 'public test CA' > "$4"
    echo test-fingerprint
}
KCTL_NS=web-test
kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_patch_strategic() { kctl_patch "$@"; }
kctl_patch() {
    local name="${1##*/}" path="${1%/*}"
    printf '%s' "$2" > "$CONF_DIR/${path##*/}-${name}.json"
    echo 200
}
component_prepare web
reconcile_web_tls
reconcile_manager_web_probe
