from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from ..config import Settings
from ..storage import stable_id

EMBEDDING_PROVIDER = "openai_compatible_embedding"
EMBEDDING_SPACE_FIELD = "embedding_space_id"


def endpoint_identity(url: str) -> str:
    # Keep endpoint changes detectable without persisting URLs that may contain credentials.
    return stable_id("endpoint", url.rstrip("/"), length=64)


@dataclass(frozen=True)
class EmbeddingSpace:
    provider: str
    endpoint_id: str
    model: str
    dimension: int

    @classmethod
    def from_settings(cls, settings: Settings) -> EmbeddingSpace:
        return cls(
            provider=EMBEDDING_PROVIDER,
            endpoint_id=endpoint_identity(settings.embedding_base_url),
            model=settings.embedding_model,
            dimension=settings.embedding_dimension,
        )

    def metadata(self) -> dict[str, str | int]:
        return asdict(self)

    @property
    def id(self) -> str:
        return stable_id("embedding_space", json.dumps(self.metadata(), sort_keys=True), length=64)

    def matches_vector(self, vector: object) -> bool:
        return isinstance(vector, list) and len(vector) == self.dimension
