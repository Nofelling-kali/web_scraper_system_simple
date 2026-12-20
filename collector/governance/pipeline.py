"""Parse → validate → clean → deduplicate.

The governance layer is intentionally separate from fetching and storage. Raw
payloads remain untouched; cleaned records are derived and can be recomputed.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from typing import Any

from collector.core.errors import ValidationError
from collector.observability.metrics import Metrics


class GovernancePipeline:
    def __init__(
        self,
        *,
        max_bio_length: int = 500,
        metrics: Metrics | None = None,
    ) -> None:
        self._max_bio_length = max_bio_length
        self._metrics = metrics or Metrics()
        self._lock = threading.Lock()
        self._seen_user_ids: set[str] = set()

    def process(self, raw: Any) -> dict[str, Any] | None:
        """Return a cleaned record, or ``None`` for a duplicate.

        Raises:
            ValidationError: if the payload does not satisfy the contract.
        """

        parsed = self._parse(raw)
        cleaned = self._clean(parsed)
        self._validate(cleaned)

        user_id = cleaned["user_id"]
        with self._lock:
            if user_id in self._seen_user_ids:
                self._metrics.incr("governance.duplicates")
                return None
            self._seen_user_ids.add(user_id)

        self._metrics.incr("governance.valid")
        return cleaned

    def process_batch(
        self, records: Iterable[Any]
    ) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for record in records:
            try:
                cleaned = self.process(record)
            except ValidationError:
                self._metrics.incr("governance.invalid")
                continue
            if cleaned is not None:
                output.append(cleaned)
        return output

    @staticmethod
    def _parse(raw: Any) -> Mapping[str, Any]:
        if not isinstance(raw, Mapping):
            raise ValidationError("record must be a mapping")
        if "data" in raw and isinstance(raw["data"], Mapping):
            return raw["data"]
        return raw

    def _clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        user_id = str(raw.get("user_id", "")).strip()
        nickname = str(raw.get("nickname", "")).strip()
        bio = " ".join(str(raw.get("bio", "")).split())
        followers_raw = raw.get("followers", 0)

        if isinstance(followers_raw, bool):
            raise ValidationError("followers must be an integer, not a boolean")
        try:
            followers = int(followers_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                f"followers must be an integer, got {followers_raw!r}"
            ) from exc

        return {
            "user_id": user_id,
            "nickname": nickname,
            "bio": bio[: self._max_bio_length],
            "followers": followers,
        }

    @staticmethod
    def _validate(record: Mapping[str, Any]) -> None:
        if not record["user_id"]:
            raise ValidationError("user_id is required")
        if len(record["user_id"]) > 128:
            raise ValidationError("user_id is too long")
        if not record["nickname"]:
            raise ValidationError("nickname is required")
        if len(record["nickname"]) > 128:
            raise ValidationError("nickname is too long")
        if record["followers"] < 0:
            raise ValidationError("followers must be >= 0")
