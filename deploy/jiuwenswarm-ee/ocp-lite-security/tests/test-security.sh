#!/usr/bin/env bash
# Offline smoke test. Never contact a cluster or change host policy.
set -euo pipefail
cd "$(dirname "$0")/.."
# The concrete CIL namespace determines the type requested by the sidecar.
block=$(awk '$1 == "(block" && $2 !~ /_base$/ {print $2}' jiuwenbox-lite-selinux.cil)
[[ $block == jiuwenbox_lite_selinux ]]
grep -Fq "JIUWENBOX_LITE_SELINUX_TYPE=\"$block.process\"" ../.env.example
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export LOG="$tmp/log"
cat > "$tmp/oc" <<'EOF'
#!/bin/bash
echo "$*" >> "$LOG"
case "$*" in
  *"apply -f -"*) cat >> "$LOG";;
  *"get scc jiuwenbox-lite-scc -o json"*) echo '{"seccompProfiles":["localhost/jiuwenbox-lite-seccomp.json"]}';;
  *"get rolebindings"*) echo '{"items":[{"roleRef":{"name":"jiuwenbox-lite-scc-use"}}]}';;
  *"delete --ignore-not-found -f -"*) cat >> "$LOG";;
  *"get secret"*) echo kubernetes.io/dockerconfigjson;;
  *"get nodes"*) echo '{"items":[{"status":{"addresses":[{"type":"InternalIP","address":"192.0.2.1"}]}}]}';;
esac
EOF
cat > "$tmp/ssh" <<'EOF'
#!/bin/bash
echo "ssh $*" >> "$LOG"
exit 42
EOF
cp "$tmp/ssh" "$tmp/scp"
chmod +x "$tmp/"{oc,ssh,scp}
export PATH="$tmp:$PATH"
./install-lite-security.sh --auth-only one two --pull-secret test-pull
LITE_AUTH_ONLY=1 ./install-lite-security.sh one
grep -q 'namespace: "one"' "$LOG"
grep -q 'namespace: "two"' "$LOG"
grep -q 'secrets link jiuwenbox-lite-sa test-pull --for=pull' "$LOG"
if grep -Eq 'ssh |get nodes|kind: SecurityContextConstraints|<<NAMESPACE>>' "$LOG"; then exit 1; fi
./rollback-lite-security.sh one 2>"$tmp/notice"
grep -q 'Shared SCC and Worker policies are retained' "$tmp/notice"
grep -q 'one delete --ignore-not-found' "$LOG"
if ./rollback-lite-security.sh --install-only; then exit 1; fi
grep -q 'get rolebindings -A' "$LOG"
if grep -Eq 'delete scc|ssh |get nodes|kind: SecurityContextConstraints' "$LOG"; then exit 1; fi
if ./install-lite-security.sh --auth-only --install-only; then exit 1; fi
if ./install-lite-security.sh --install-only; then exit 1; fi
if ./verify-lite-security.sh --install-only; then exit 1; fi
[[ $(grep -c 'get nodes' "$LOG") == 2 ]]
grep -q 'core@192.0.2.1' "$LOG"
# Exercise both installs against a private profile and a fake module store.
export STORE="$tmp/module"
sed "s|^dest=.*|dest=$tmp/profile|" lite-worker.sh > "$tmp/worker"
echo 'echo Enforcing' > "$tmp/getenforce"
cat > "$tmp/semodule" <<'EOF'
#!/bin/bash
case "$1" in
  -lfull) if [[ -f $STORE ]]; then echo '400 jiuwenbox_lite cil'; fi ;;
  -c)
    echo "Extracting module to jiuwenbox_lite.cil"
    if [[ ${NO_EXPORT:-0} != 1 ]]; then cp "$STORE" jiuwenbox_lite.cil; fi ;;
  -i) echo installed >> "$LOG"; cp "$2" "$STORE" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$tmp/"{getenforce,semodule}
cil=$(sha256sum jiuwenbox-lite-selinux.cil | cut -d' ' -f1)
profile=$(sha256sum jiuwenbox-lite-seccomp.json | cut -d' ' -f1)
for op in install install verify; do
  bash "$tmp/worker" "$op" "$cil" "$profile" "$PWD"
done
[[ $(grep -cx installed "$LOG") == 1 ]]
if NO_EXPORT=1 bash "$tmp/worker" verify "$cil" "$profile"; then exit 1; fi
echo invalid > "$STORE"
if bash "$tmp/worker" verify "$cil" "$profile"; then exit 1; fi
bash "$tmp/worker" install "$cil" "$profile" "$PWD"
[[ $(grep -cx installed "$LOG") == 2 ]]
echo invalid > "$tmp/profile"
if bash "$tmp/worker" verify "$cil" "$profile"; then exit 1; fi
echo PASS
