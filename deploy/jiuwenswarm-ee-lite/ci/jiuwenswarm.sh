#!/usr/bin/env bash
# jiuwenswarm 仓门禁入口
# 在jiuwenswarm仓库根目录下，预置操作：
#	git clone https://gitcode.com/openJiuwen/agent-runtime.git
#	cd agent-runtime/deploy/jiuwenswarm-ee-lite
#	chmod +x ci/jiuwenswarm.sh
#	./ci/jiuwenswarm.sh

export MODE=dev
# 指定jiuwenswarm使用PR源代码
export SWARM_CODE_PATH=../../../

# 指定其他仓库地址
export GATEWAY_URL=${GATEWAY_URL}
export GATEWAY_BRANCH=${GATEWAY_BRANCH}
export RUNTIME_URL=${RUNTIME_URL}
export RUNTIME_BRANCH=${RUNTIME_BRANCH}

# 执行smoke脚本
chmod +x ci/run-smoke.sh
./ci/run-smoke.sh
