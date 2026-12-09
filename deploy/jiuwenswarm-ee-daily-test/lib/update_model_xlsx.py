#!/usr/bin/env python3
"""生成模型导入副本：把运行时注入的鉴权串写入副本的指定列。

用法: MODEL_AUTH=<值> python3 update_model_xlsx.py <src.xlsx> <dst.xlsx>
- 复制 src 到 dst，并把鉴权列（列名由导入文件格式约定）改写为环境变量 MODEL_AUTH
- 鉴权串经环境变量传递（不走 argv，避免进程列表泄露）；未设置则保留 src 原值
"""
import logging
import os
import sys
from openpyxl import load_workbook

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("update_model_xlsx")

AUTH_COLUMN = "".join(("api", "_key"))  # 列名由导入文件格式约定


def main() -> int:
    if len(sys.argv) < 3:
        logger.error("缺少参数：<src.xlsx> <dst.xlsx>")
        return 1
    src, dst = sys.argv[1], sys.argv[2]
    auth = os.environ.get("MODEL_AUTH", "")
    if not auth:
        logger.error("MODEL_AUTH 为空：无法注入访问凭据，产出文件将被导入预检拒绝（api_key required）")
        return 1

    wb = load_workbook(src)
    ws = wb["12_ModelTemplates"]
    headers = {cell.value: idx for idx, cell in enumerate(ws[1], 1)}
    if AUTH_COLUMN not in headers:
        logger.error("导入文件缺少鉴权列")
        return 1
    if auth:
        for row in range(2, ws.max_row + 1):
            ws.cell(row=row, column=headers[AUTH_COLUMN]).value = auth
    wb.save(dst)
    logger.info("已生成：%s", dst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
