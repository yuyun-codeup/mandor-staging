"""Artifact storage backends."""

from mandor.object_storage import (
    ArtifactHandle,
    ArtifactStoreError,
    FakeObjectStorage,
    LocalObjectStorage,
    ObjectStorage,
)

from .local import ArtifactRef, LocalArtifactStore

__all__ = [
    "ArtifactHandle",
    "ArtifactRef",
    "ArtifactStoreError",
    "FakeObjectStorage",
    "LocalArtifactStore",
    "LocalObjectStorage",
    "ObjectStorage",
]
