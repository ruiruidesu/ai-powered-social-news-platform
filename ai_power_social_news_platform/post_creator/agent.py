"""Agent 05 — Post Creator: approval gate, then publish through a publisher.

Publishing is a deterministic script, not an LLM task. The default publisher
drives x.com in a visible browser (x_browser.py) and records each step so
failures resume without duplicate posts (publisher.py).
"""

from ..contracts import HumanApproval, PublicationDraft, PublishedXPost
from ..review import require_approval
from .publisher import XWebPublisher


class PostCreator:
    """Publish approved text/video, then one source/evidence reply per link."""

    def __init__(self, publisher: XWebPublisher | None = None) -> None:
        self.publisher = publisher

    def run(self, draft: PublicationDraft, approval: HumanApproval) -> PublishedXPost:
        require_approval(draft, approval)
        if self.publisher is None:
            raise RuntimeError("Post Creator: no publisher configured; nothing was posted.")
        return self.publisher.publish(draft)
