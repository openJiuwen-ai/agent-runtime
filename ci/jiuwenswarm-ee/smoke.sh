# PyInstaller构建，工具版本python3.11
pip config set global.index-url https://repo.huaweicloud.com/repository/pypi/simple
pip config set global.trusted-host repo.huaweicloud.com

pip install uv==0.8.13 -i https://repo.huaweicloud.com/repository/pypi/simple
# 强制卸载旧版本
pip uninstall -y setuptools
# 安装依赖
pip install setuptools==82.0.1


# 设置UV依赖源
export UV_DEFAULT_INDEX=https://repo.huaweicloud.com/repository/pypi/simple
export UV_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple
export UV_INDEX_STRATEGY=unsafe-best-match


# 进入 JiuwenSwarm 企业轻量版目录
cd deploy/jiuwenswarm-ee-lite
# 加执行权限
chmod +x deploy.sh


# 更改agent runtime仓库路径为本仓
export MODE=dev
export RUNTIME_CODE_PATH="../../"

# 执行冒烟测试
./deploy.sh smoke
