"""Independent Human Review & Approval boundary; no approval automation."""

from .contracts import HumanApproval, PublicationDraft


def require_approval(draft: PublicationDraft, approval: HumanApproval) -> None:
    """Reject absent/negative decisions and decisions about different content."""
    if not isinstance(approval, HumanApproval) or approval.approved is not True:
        raise PermissionError("Human approval is required before publishing.")
    if not approval.reviewer.strip():
        raise PermissionError("Human approval must identify its reviewer.")
    if approval.reviewed_draft != draft:
        raise PermissionError("The publication draft differs from the reviewed draft; review it again.")
