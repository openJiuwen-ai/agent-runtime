
# 设置UV依赖源
export UV_DEFAULT_INDEX=https://repo.huaweicloud.com/repository/pypi/simple
export UV_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple
export UV_INDEX_STRATEGY=unsafe-best-match

# 进入 JiuwenSwarm 企业轻量版目录
cd deploy/jiuwenswarm-ee-lite
# 加执行权限
chmod +x deploy.sh

# 刷新运行配置
sed -i 's/^MODE=product$/MODE=dev/' .env.custom
# 更改agent runtime仓库路径为本仓
sed -i 's|RUNTIME_CODE_PATH=""|RUNTIME_CODE_PATH="../../"|' .env.custom

# 执行冒烟测试
./deploy.sh smoke
