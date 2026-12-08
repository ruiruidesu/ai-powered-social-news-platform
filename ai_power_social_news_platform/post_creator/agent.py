"""Agent 05 — Post Creator: interface and approval gate only."""

from ..contracts import HumanApproval, PublicationDraft, PublishedXPost
from ..review import require_approval


class PostCreator:
    """Publish approved text/video and source/evidence links in X replies.

    No X API client is configured. Even an approved request remains explicitly
    unimplemented; no success receipt is fabricated.
    """

    def run(self, draft: PublicationDraft, approval: HumanApproval) -> PublishedXPost:
        require_approval(draft, approval)
        raise NotImplementedError("Post Creator: X publishing and source replies are not implemented.")
