#!/usr/bin/env bash
# agent-gateway 仓门禁入口
# 在gateway仓库根目录下，预置操作：
#	git clone https://gitcode.com/openJiuwen/agent-runtime.git
#	cd agent-runtime/deploy/jiuwenswarm-ee-lite
#	chmod +x ci/gateway.sh
#	./ci/gateway.sh

export MODE=dev
# 指定gateway使用PR源代码
export GATEWAY_CODE_PATH=../../../

# 指定其他仓库地址
export RUNTIME_URL=${RUNTIME_URL}
export RUNTIME_BRANCH=${RUNTIME_BRANCH}
export JIUWENCLAW_URL=${JIUWENCLAW_URL}
export JIUWENCLAW_BRANCH=${JIUWENCLAW_BRANCH}

# 执行smoke脚本
chmod +x ci/run-smoke.sh
./ci/run-smoke.sh
