"""Agent 02 — Evidence Provider: interface only."""

from ..contracts import CollectedPosts, EvidenceResult


class EvidenceProvider:
    """Research claims across sources and trace original reporting.

    Takes raw Collected Posts independently of Text Summarizer. A future
    implementation must connect claim evidence_ids to Supporting Evidence IDs
    and attempt to identify the earliest traceable reporter without asserting
    that the earliest known source is necessarily the first-ever report.
    """

    def run(self, collected_posts: CollectedPosts) -> EvidenceResult:
        raise NotImplementedError("Evidence Provider: research and verification are not implemented.")
