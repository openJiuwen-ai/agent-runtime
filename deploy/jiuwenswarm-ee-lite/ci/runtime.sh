#!/usr/bin/env bash
# agent-runtime 仓门禁入口
# 在agent-runtime仓库根目录下，预置操作：
#	cd deploy/jiuwenswarm-ee-lite
#	chmod +x ci/runtime.sh
#	./ci/runtime.sh

export MODE=dev
# 指定runtime使用PR源代码，注意是三层
export RUNTIME_CODE_PATH=../../

# 指定其他仓库地址
chmod +x ci/comment_process.sh
source ci/comment_process.sh

# 执行smoke脚本
chmod +x ci/run-smoke.sh
./ci/run-smoke.sh
