# coding: utf-8
"""e2e 校验入口:发现并执行注册的用例(用例定义在 tools/e2e_cases/ 包)。

加新用例的规范见 tools/e2e_cases/README.md —— 核心执行器不因新增用例而修改。
"""

import argparse
import logging
import sys

# GBK 等传统控制台打不出部分符号——统一 UTF-8 输出,缺字替换
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from e2e_cases import CASES, run_cases            # noqa: E402
from e2e_cases.context import E2EContext, load_seed  # noqa: E402


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(description="lite 端到端校验")
    ap.add_argument("--manager", required=True)
    ap.add_argument("--identity", required=True)
    ap.add_argument("--gateway", required=True)
    ap.add_argument("--runtime", required=True)
    ap.add_argument("--user-backend", required=True)
    ap.add_argument("--user-web", required=True)
    ap.add_argument("--user-web-port", required=True)
    ap.add_argument("--manager-web", required=True)
    ap.add_argument("--mock", required=True)
    ap.add_argument("--gateway-db", required=True)
    ap.add_argument("--manager-db", required=True)
    ap.add_argument("--seed-env", required=True)
    ap.add_argument("--user", default="user1")
    ap.add_argument("--user-password", required=True)
    ap.add_argument("--admin-password", required=True)
    ap.add_argument("--list", action="store_true", help="只列出已注册用例,不执行")
    ap.add_argument("--suite", default="full", choices=("full", "basic"),
                    help="用例套件:full=全部(smoke 用);basic=仅基础 chat 链路"
                         "(握手/聊天/pod,verify 等快速校验用)")
    ap.add_argument("--case", action="append", metavar="ID",
                    help="只执行指定 id 的用例(可重复传入;优先于 --suite)")
    a = ap.parse_args()

    if a.list:
        for c in CASES:
            print(f"{c.phase:8} {c.id:36} owner={c.owner} {c.title}")
        return 0

    # 用例选择:--case 精确指定优先;其次 --suite;默认 full
    if a.case:
        unknown = set(a.case) - {c.id for c in CASES}
        if unknown:
            print(f"未知用例 id: {sorted(unknown)}(--list 查看全部)")
            return 1
        cases = [c for c in CASES if c.id in set(a.case)]
    elif a.suite == "basic":
        basic_ids = ("e2e/gateway-ws-handshake", "e2e/chat-final", "e2e/pod-spawned")
        cases = [c for c in CASES if c.id in basic_ids]
        missing = set(basic_ids) - {c.id for c in cases}
        if missing:
            print(f"basic 套件缺少用例: {sorted(missing)}")
            return 1
        print(f"[suite=basic] 仅执行基础 chat 用例 ×{len(cases)}"
              f"(全套用例由 smoke 执行)")
    else:
        cases = None

    if a.list:
        for c in CASES:
            print(f"{c.phase:8} {c.id:36} owner={c.owner} {c.title}")
        return 0

    ctx = E2EContext(args=a, seed=load_seed(a.seed_env))
    if not ctx.jid:
        print("seed.env 缺 SEED_JID —— 先跑 60-seed.sh / deploy.sh bind")
        return 1

    try:
        ctx.user_token  # 预热:identity 未就绪/密码错在此暴露
    except Exception as exc:
        print(f"user1 token 签发失败: {exc}")
        return 1

    # 套件过滤逻辑已上移(--case 优先于 --suite)

    fail_count = run_cases(ctx, cases)
    return 1 if fail_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
