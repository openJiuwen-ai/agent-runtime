"""工作区扩容审批。"""

from .service import ApprovalService, PendingWorkspaceExpandExistsError

__all__ = ("ApprovalService", "PendingWorkspaceExpandExistsError")
