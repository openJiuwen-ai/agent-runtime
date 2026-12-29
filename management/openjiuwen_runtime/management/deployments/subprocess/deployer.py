# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""本地进程部署器

特性:
- 为每个部署创建独立的虚拟环境
- 支持WHL包部署
- 使用 python -m package_name 方式运行
- 支持跨进程管理（通过PID）
"""

import asyncio
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

from openjiuwen_runtime.foundation.config import settings
from openjiuwen_runtime.foundation.log import get_logger
from openjiuwen_runtime.foundation.log.utils import mask_userdata
from openjiuwen_runtime.foundation.venv_manager import VirtualEnvironmentManager

from ...models.enums import DeploymentStatus
from ..base.deployer import Deployer
from ..base.models import DeployContext, DeployResult
from .models import SubprocessParams

logger = get_logger(__name__)

# 子进程最小环境 allowlist（fix: F-017）：
# 租户 agent 子进程只继承运行所需的非敏感变量，
# 防止控制面凭据（DB/Redis/OBS/LLM API Key/加密密钥等）经环境泄露给租户进程。
_SUBPROCESS_ENV_ALLOWLIST = (
    "PATH",
    "PYTHONPATH",
    "LANG",
    "LC_ALL",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    # Windows Python 初始化与系统工具所需
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    # 代理出网与私有 CA 信任链（代理环境下运行期出网所需）
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    # 小写变体：Linux 常用小写代理变量名，且环境变量名区分大小写
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)
# 运维显式放行的扩展白名单（环境变量提供，逗号分隔变量名）。
# 名单内变量视为有意下发，豁免敏感名清理；未配置时保持最小环境。
_SUBPROCESS_ENV_EXTRA_ALLOWLIST_VAR = "RUNTIME_SUBPROCESS_ENV_ALLOWLIST"

# 敏感变量名兜底模式：即使被误配进 allowlist 也不下发
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?i)(PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIAL|API_?KEY|ACCESS_?KEY)"
)
_KEY_SUFFIX_RE = re.compile(r"(?i)(^|_)KEYS?$")

# 部署参数校验：包名仅允许安全字符，防止构造异常模块名。
# 使用 fullmatch 严格匹配整个字符串（"$" 锚点可被尾随换行绕过）
_PACKAGE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _is_sensitive_env_name(name: str) -> bool:
    upper = name.upper()
    if _SENSITIVE_ENV_NAME_RE.search(upper):
        return True
    return bool(_KEY_SUFFIX_RE.search(upper))


def _windows_system32_exe(filename: str) -> str:
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return str(Path(system_root) / "System32" / filename)


class LocalSubprocessDeployer(Deployer[SubprocessParams]):
    """本地进程部署器"""

    def __init__(
            self,
            default_host: str = "127.0.0.1",
            default_port_start: int = 8000,
    ):
        self.default_host = default_host
        self.default_port_start = default_port_start
        self.venv_manager = VirtualEnvironmentManager()
        self._processes: Dict[str, subprocess.Popen] = {}

    def _kill_by_pid(self, pid: int) -> bool:
        """通过 PID 终止进程（跨进程有效）"""
        try:
            if sys.platform == "win32":
                taskkill = _windows_system32_exe("taskkill.exe")
                result = subprocess.run(
                    [taskkill, "/F", "/PID", str(pid)],
                    shell=False,
                    capture_output=True,
                    text=True,
                )
                success = result.returncode == 0
                if success:
                    logger.info("Killed process %s", pid)
                else:
                    logger.warning("Failed to kill process %s: %s", pid, result.stderr)
                return success
            else:
                result = subprocess.run(
                    ["/bin/kill", "-9", str(pid)],
                    capture_output=True,
                    text=True,
                )
                success = result.returncode == 0
                if success:
                    logger.info("Killed process %s", pid)
                else:
                    logger.warning("Failed to kill process %s", pid)
                return success
        except Exception as e:
            logger.error("Error killing process %s: %s", pid, e)
            return False

    def _check_process_by_pid(self, pid: int) -> bool:
        """通过 PID 检查进程是否运行"""
        if sys.platform == "win32":
            tasklist = _windows_system32_exe("tasklist.exe")
            result = subprocess.run(
                [tasklist, "/FI", f"PID eq {pid}"],
                capture_output=True,
                text=True,
            )
            return str(pid) in result.stdout
        else:
            result = subprocess.run(
                ["/bin/kill", "-0", str(pid)],
                capture_output=True,
            )
            return result.returncode == 0

    def _get_venv_python_path(self, venv_path: str) -> str:
        """获取虚拟环境中的 Python 可执行文件路径"""
        if os.name == "nt":
            return os.path.join(venv_path, "Scripts", "python.exe")
        return os.path.join(venv_path, "bin", "python")

    def _get_venv_pip_path(self, venv_path: str) -> str:
        """获取虚拟环境中的 pip 可执行文件路径"""
        if os.name == "nt":
            return os.path.join(venv_path, "Scripts", "pip.exe")
        return os.path.join(venv_path, "bin", "pip")

    @staticmethod
    def _build_subprocess_env(
            venv_path: str, userdata: Optional[str],
    ) -> Dict[str, str]:
        """构造子进程最小环境（fix: F-017）

        仅从父进程环境复制 allowlist 变量，再叠加 VIRTUAL_ENV 与可选
        RUNTIME_USERDATA；运维可通过 RUNTIME_SUBPROCESS_ENV_ALLOWLIST
        显式放行额外变量（白名单内变量豁免敏感名清理）。
        """
        raw_extra = os.environ.get(_SUBPROCESS_ENV_EXTRA_ALLOWLIST_VAR, "")
        extra_allowlist = {name.strip() for name in raw_extra.split(",") if name.strip()}
        env: Dict[str, str] = {}
        for name, value in os.environ.items():
            if name not in _SUBPROCESS_ENV_ALLOWLIST and name not in extra_allowlist:
                continue
            if name not in extra_allowlist and _is_sensitive_env_name(name):
                # 兜底清理：敏感名变量即使被误配进 allowlist 也不下发
                continue
            env[name] = value
        env["VIRTUAL_ENV"] = str(venv_path)
        # 通过环境变量传递 userdata，避免在 ps/任务管理器中泄露敏感信息
        if userdata:
            env["RUNTIME_USERDATA"] = userdata
        return env

    async def deploy(self, ctx: DeployContext[SubprocessParams]) -> DeployResult:
        """使用WHL包部署应用

        流程:
        1. 创建独立虚拟环境
        2. 在虚拟环境中安装WHL包
        3. 使用 python -m name 启动应用

        Args:
            ctx: 部署上下文参数

        Returns:
            DeployResult: 部署结果
        """
        deployment_id = ctx.deployment_id
        logger.info("Deploying subprocess: deployment_id=%s, host=%s", ctx.deployment_id, ctx.host)
        try:
            subprocess_params = ctx.params or SubprocessParams()
            whl_path = subprocess_params.whl_path
            ir_path = subprocess_params.ir_path
            userdata = subprocess_params.userdata
            if ir_path:
                package_name = 'openjiuwen_runtime.examples.lowcode_agent'
            else:
                package_name = subprocess_params.package_name

            # 部署参数校验：包名仅允许安全字符，防止构造异常模块名
            if package_name and not _PACKAGE_NAME_RE.fullmatch(package_name):
                raise RuntimeError(
                    f"Invalid package_name for subprocess deployment: {package_name!r}"
                )

            # 创建虚拟环境
            venv_path = self.venv_manager.create_venv(deployment_id)
            logger.info("Virtual environment created: %s", venv_path)

            if settings.MODE == "dev":
                # 安装基础运行时 WHL（studio/foundation/management/service）
                base_whl_files = sorted(settings.dist_path.glob("openjiuwen_*.whl"))
                for whl_file in base_whl_files:
                    self.venv_manager.pip_install(deployment_id, str(whl_file))
                    logger.info("Installed base WHL: %s", whl_file.name)

                # 安装 CLI 指定的 agent/plugin WHL
                if whl_path and Path(whl_path).exists():
                    self.venv_manager.pip_install(deployment_id, str(whl_path))
                    logger.info("Installed agent WHL: %s", whl_path)
                else:
                    raise RuntimeError(f"Agent WHL not found: {whl_path}")
            else:
                # 从 PyPI仓库安装 lowcode-agent-runner
                self.venv_manager.pip_install(deployment_id, "lowcode-agent-runner")

            # 获取虚拟环境Python解释器
            python_executable = self.venv_manager.get_python_executable(deployment_id)

            # 5. 构建启动命令: python -m name --host --port [--irpath ir_path] [--userdata userdata]
            if not package_name:
                raise RuntimeError("package_name is required for subprocess deployment")

            # 未指定端口时自动分配可用端口
            port = ctx.port if ctx.port else self._get_available_port()

            cmd = [
                str(python_executable),
                "-m",
                package_name,
                "--host", "0.0.0.0",
                "--port", str(port)
            ]
            if ir_path:
                cmd.extend(["--irpath", ir_path])
            logger.debug("Command: %s", cmd)

            # 6. 启动进程 (Windows: 使用新进程组，避免Ctrl+C影响子进程)
            creation_flags = 0
            if sys.platform == "win32":
                creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP

            env = self._build_subprocess_env(venv_path, userdata)
            if userdata:
                logger.info("Using userdata: %s", mask_userdata(userdata))

            # 创建日志目录，将 stdout/stderr 重定向到日志文件
            log_dir = venv_path.parent / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "agent.log"
            log_fp = open(log_file, "a", encoding="utf-8")
            try:
                process = subprocess.Popen(
                    cmd,
                    env=env,
                    stdout=log_fp,
                    stderr=log_fp,
                    creationflags=creation_flags,
                )
            finally:
                # 子进程已继承日志句柄，父进程不再需要保留
                log_fp.close()
            # 登记进程，供 stop/get_status 精确管理
            self._processes[deployment_id] = process
            logger.info("Agent log file: %s", log_file)

            # 6. 等待进程启动并检查状态
            await asyncio.sleep(2)

            if process.poll() is not None:
                # 进程已经退出，从日志文件读取错误信息
                self._processes.pop(deployment_id, None)
                error_msg = "Unknown error"
                try:
                    error_msg = log_file.read_text(encoding="utf-8", errors="ignore").strip() or error_msg
                except Exception:
                    pass
                logger.error("Process exited for %s: %s", deployment_id, error_msg)
                raise RuntimeError(f"Process exited: {error_msg}")

            url = f"http://{settings.IP}:{port}/"
            logger.info(
                "Deployment %s succeeded, PID: %s, URL: %s",
                deployment_id,
                process.pid,
                url,
            )

            return DeployResult(
                success=True,
                deployment_id=deployment_id,
                message="Deployment started successfully",
                url=url,
                pid=process.pid,
                venv_path=str(venv_path),
            )

        except Exception as e:
            logger.error(
                "Subprocess deploy failed: deployment_id=%s, error=%s",
                ctx.deployment_id,
                str(e),
            )
            return DeployResult(success=False,
                                deployment_id=deployment_id, message=f"Deployment failed: {str(e)}")

    async def stop(self, deployment_id: str, **kwargs) -> DeployResult:
        """停止部署并清理虚拟环境

        Args:
            deployment_id: 部署ID
            **kwargs: pid (进程PID), venv_path (虚拟环境路径)

        Returns:
            DeployResult: 停止结果
        """
        pid = kwargs.get("pid")
        venv_path = kwargs.get("venv_path")
        logger.info("Stopping subprocess: deployment_id=%s, pid=%s", deployment_id, pid)
        try:
            if deployment_id in self._processes:
                process = self._processes.pop(deployment_id, None)
                if process is not None:
                    logger.debug(
                        "Terminating process: deployment_id=%s, pid=%s",
                        deployment_id,
                        process.pid,
                    )
                    process.terminate()
                    try:
                        await asyncio.to_thread(process.wait, 10)
                    except subprocess.TimeoutExpired:
                        logger.warning(
                            "Process did not terminate gracefully, killing: deployment_id=%s",
                            deployment_id,
                        )
                        process.kill()
                        try:
                            await asyncio.wait_for(asyncio.to_thread(process.wait), timeout=10)
                        except asyncio.TimeoutError:
                            logger.error(
                                "Process still alive after kill: deployment_id=%s",
                                deployment_id,
                            )
                            # keep it registered so the next stop or status check still sees it
                            self._processes[deployment_id] = process
                            return DeployResult(
                                success=False,
                                deployment_id=deployment_id,
                                message="Stop failed: process is still running after kill",
                            )
            elif pid:
                # kill -9 on a gone pid fails, so confirm the process is really alive
                if not self._kill_by_pid(pid) and self._check_process_by_pid(pid):
                    logger.error("Failed to kill process by pid: %s", pid)
                    return DeployResult(
                        success=False,
                        deployment_id=deployment_id,
                        message=f"Stop failed: process {pid} is still running",
                    )

            if venv_path and os.path.exists(venv_path):
                logger.debug("Deleting virtual environment: %s", venv_path)
                shutil.rmtree(venv_path, ignore_errors=True)

            logger.info("Subprocess stopped: deployment_id=%s", deployment_id)
            return DeployResult(
                success=True,
                deployment_id=deployment_id,
                message="Deployment stopped successfully"
            )

        except Exception as e:
            logger.error(
                "Subprocess stop failed: deployment_id=%s, error=%s",
                deployment_id,
                str(e),
            )
            return DeployResult(
                success=False,
                deployment_id=deployment_id,
                message=f"Stop failed: {str(e)}"
            )

    async def get_status(self, deployment_id: str, **kwargs) -> DeploymentStatus:
        """获取部署状态

        Args:
            deployment_id: 部署ID
            **kwargs: pid (进程PID)

        Returns:
            DeploymentStatus: 部署状态
        """
        pid = kwargs.get("pid")
        logger.debug(
            "Getting subprocess status: deployment_id=%s, pid=%s",
            deployment_id,
            pid,
        )

        if deployment_id in self._processes:
            process = self._processes[deployment_id]
            # poll() 会刷新 returncode，进程自然退出时也能被正确识别
            if process.poll() is None:
                return DeploymentStatus.RUNNING
            return DeploymentStatus.STOPPED

        if pid:
            is_running = self._check_process_by_pid(pid)
            return DeploymentStatus.RUNNING if is_running else DeploymentStatus.STOPPED

        return DeploymentStatus.PENDING

    def _get_available_port(self) -> int:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("", 0))
            s.listen(1)
            port = s.getsockname()[1]
        return port
