#!/usr/bin/env python3
"""模型访问凭据文件的编解码器（conf/model-api-key）。

- 明文态（去掉注释行后的有效内容为 sk- 访问串）→ 编码为混淆态落盘：
  随机盐(16B) + 真实凭据 XOR 盐后 base64 切块 + 随机干扰块，按盐派生的顺序交错
- 混淆态 → 解码出原始凭据输出到 stdout；文件保持混淆态，明文不回写

用法: python3 cred_codec.py <cred_file>
输出: 原始凭据写入 stdout（数据通道，供上游命令替换捕获，非日志）；过程信息走 stderr（logging）。
"""
import base64
import hashlib
import logging
import os
import random
import re
import sys

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("cred_codec")

SALT_LEN = 16
PAD_LEN = 48
CHUNK = 6
B64_RE = re.compile(r'^[A-Za-z0-9+/]+={0,2}$')
COMMENT_RE = re.compile(r'^\s*#')


def _xor(data: bytes, salt: bytes) -> bytes:
    return bytes(b ^ salt[i % len(salt)] for i, b in enumerate(data))


def _chunks(s: str):
    return [s[i:i + CHUNK] for i in range(0, len(s), CHUNK)]


def _seed(salt: bytes) -> int:
    return int(hashlib.md5(salt).hexdigest(), 16)


def _strip_comments_and_space(text: str) -> str:
    """去掉注释行与空白，返回有效内容"""
    valid_lines = []
    for raw_line in text.splitlines():
        if COMMENT_RE.match(raw_line):
            continue
        valid_lines.append(raw_line.strip())
    return "".join(valid_lines)


def encode(cred: str) -> str:
    salt = os.urandom(SALT_LEN)
    data = cred.encode().ljust(PAD_LEN, b' ')
    payload = _chunks(base64.b64encode(_xor(data, salt)).decode())
    k = len(payload)
    # 干扰块数量由盐哈希确定性推导（decode 端可直接由 len(chunks)-k 算出，
    # 不消耗 sample 的随机序列，保证两侧 positions 一致）
    junk_total = 4 + (int(hashlib.md5(salt).hexdigest(), 16) % 7)
    total = k + junk_total
    rng = random.Random(_seed(salt))
    positions = sorted(rng.sample(range(total), k))
    pset = set(positions)
    lines, pay_i = [], 0
    for i in range(total):
        if i in pset:
            lines.append(payload[pay_i])
            pay_i += 1
        else:
            lines.append(base64.b64encode(rng.randbytes(CHUNK)).decode()[:CHUNK])
    return "\n".join([base64.b64encode(salt).decode()] + lines) + "\n"


def decode(text: str) -> str:
    valid_lines = [chunk_line.strip() for chunk_line in text.splitlines()
                   if chunk_line.strip() and not COMMENT_RE.match(chunk_line)]
    if len(valid_lines) < 3:
        raise ValueError("not encoded")
    salt_line, chunks = valid_lines[0], valid_lines[1:]
    if len(salt_line) != 24 or not B64_RE.match(salt_line):
        raise ValueError("not encoded")
    if not all(B64_RE.match(chunk) and 4 <= len(chunk) <= CHUNK for chunk in chunks):
        raise ValueError("not encoded")
    salt = base64.b64decode(salt_line)
    if len(salt) != SALT_LEN:
        raise ValueError("not encoded")
    b64_len = 4 * ((PAD_LEN + 2) // 3)
    k = (b64_len + CHUNK - 1) // CHUNK
    # 干扰块数量由盐哈希确定性推导，取值恒在 [4, 10]（与 encode 一致）；
    # 行数被篡改/损坏时在此快速失败，避免采样错位仍“解码成功”输出垃圾凭据
    if not 4 <= len(chunks) - k <= 10:
        raise ValueError("not encoded")
    positions = sorted(random.Random(_seed(salt)).sample(range(len(chunks)), k))
    payload_b64 = "".join(chunks[p] for p in positions)
    data = base64.b64decode(payload_b64)
    if len(data) != PAD_LEN:
        raise ValueError("not encoded")
    return _xor(data, salt).decode().rstrip(" ")


def main() -> int:
    if len(sys.argv) < 2:
        logger.error("缺少参数：<cred_file>")
        return 1
    cred_path = sys.argv[1]
    if not os.path.isfile(cred_path):
        logger.error("凭据文件不存在：%s", cred_path)
        return 1
    with open(cred_path) as cred_fp:
        text = cred_fp.read()

    # 去注释/空白后的有效内容
    effective = _strip_comments_and_space(text)

    # 混淆态解码；解码失败视为明文态，走编码落盘
    try:
        cred = decode(text)
    except ValueError as decode_err:
        logger.debug("解码失败，按明文态处理：%s", decode_err)
        cred = None

    if cred is None:
        if not effective:
            logger.error("凭据文件为空")
            return 1
        if len(effective.encode()) > PAD_LEN:
            logger.error("凭据过长（超过 %d 字符），无法编码", PAD_LEN)
            return 1
        with open(cred_path, "w") as cred_fp:
            cred_fp.write(encode(effective))
        os.chmod(cred_path, 0o600)
        logger.info("凭据文件已混淆落盘")
        cred = effective
    # 结果数据通道：凭据写入 stdout 供上游命令替换捕获（run.sh: MODEL_AUTH="$(...)"
    # 与 manager_config.mjs: execSync 捕获），属程序产物而非日志，不适用 G.LOG.02；
    # 诊断信息一律走 logging→stderr，本脚本对 sys.stdout 无其他写入
    sys.stdout.flush()
    os.write(sys.stdout.fileno(), (cred + "\n").encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
