#!/usr/bin/env bash
# jiuwenswarm 仓门禁入口
# 在jiuwenswarm仓库根目录下，预置操作：
#	git clone https://gitcode.com/openJiuwen/agent-runtime.git
#	cd agent-runtime/deploy/jiuwenswarm-ee-lite
#	chmod +x ci/jiuwenswarm.sh
#	./ci/jiuwenswarm.sh

if [[ -n "$TARGET_BRANCH" && "$TARGET_BRANCH" != "develop" ]]; then
    echo "仅 develop 分支运行 JiuwenSwarm 企业版冒烟门禁"
    exit 0
fi

export MODE=dev
# 指定jiuwenswarm使用PR源代码
export SWARM_CODE_PATH=../../../

# 指定其他仓库地址
chmod +x ci/comment_process.sh
source ci/comment_process.sh

# 执行smoke脚本
chmod +x ci/run-smoke.sh
./ci/run-smoke.sh
