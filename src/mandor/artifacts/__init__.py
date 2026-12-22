"""Artifact storage backends."""

from .local import ArtifactRef, LocalArtifactStore

__all__ = ["ArtifactRef", "LocalArtifactStore"]
