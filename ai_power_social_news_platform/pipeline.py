"""Backward-compatible import for the single Internal Orchestration Layer."""

from .orchestrator import Orchestrator

# Keep existing callers working without maintaining a second workflow engine.
Pipeline = Orchestrator

__all__ = ["Pipeline"]
