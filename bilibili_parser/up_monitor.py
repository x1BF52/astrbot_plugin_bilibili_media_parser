"""Persistence and state tracking for Bilibili UP-owner new video monitoring.

Kept free of AstrBot imports so it can be unit tested directly.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_SEEN_BVIDS = 30


@dataclass(frozen=True, slots=True)
class UpVideoBrief:
    bvid: str
    title: str
    created: int


class UpSubscriptionStore:
    """In-memory + JSON-persisted mapping of UP UIDs to sessions and seen videos."""

    def __init__(self) -> None:
        self._subscriptions: dict[int, list[str]] = {}
        self._up_names: dict[int, str] = {}
        self._last_pubdates: dict[int, int] = {}
        self._seen_bvids: dict[int, list[str]] = {}

    def uids(self) -> list[int]:
        return list(self._subscriptions.keys())

    def umos_for(self, uid: int) -> list[str]:
        return list(self._subscriptions.get(int(uid), ()))

    def items(self) -> list[tuple[int, str]]:
        pairs: list[tuple[int, str]] = []
        for uid, umos in self._subscriptions.items():
            for umo in umos:
                pairs.append((uid, umo))
        return pairs

    def up_name(self, uid: int) -> str:
        return self._up_names.get(int(uid), "")

    def set_up_name(self, uid: int, name: str) -> None:
        clean = str(name or "").strip()
        if clean and int(uid) in self._subscriptions:
            self._up_names[int(uid)] = clean

    def add(
        self,
        uid: int,
        umo: str,
        *,
        up_name: str = "",
        initial_videos: list[UpVideoBrief] | None = None,
    ) -> tuple[bool, str]:
        uid = int(uid)
        umo = str(umo or "").strip()
        if uid <= 0 or not umo:
            return False, "UP 主 UID 或会话无效。"

        umos = self._subscriptions.setdefault(uid, [])
        if umo in umos:
            return False, f"本会话已经监控了 UP 主（UID {uid}）。"
        umos.append(umo)
        if up_name.strip():
            self._up_names[uid] = up_name.strip()
        if initial_videos and uid not in self._seen_bvids:
            self.record_videos(uid, initial_videos)
        return True, "已添加监控。"

    def remove(self, uid: int, umo: str) -> tuple[bool, str]:
        uid = int(uid)
        umos = self._subscriptions.get(uid)
        if not umos or umo not in umos:
            return False, f"本会话没有监控 UP 主（UID {uid}）。"
        umos.remove(umo)
        if not umos:
            self._cleanup_uid_state(uid)
        return True, "已取消监控。"

    def remove_umo(self, umo: str) -> int:
        removed = 0
        for uid in list(self._subscriptions):
            umos = self._subscriptions[uid]
            if umo in umos:
                umos.remove(umo)
                removed += 1
            if not umos:
                self._cleanup_uid_state(uid)
        return removed

    def _cleanup_uid_state(self, uid: int) -> None:
        self._subscriptions.pop(uid, None)
        self._up_names.pop(uid, None)
        self._last_pubdates.pop(uid, None)
        self._seen_bvids.pop(uid, None)

    def has_baseline(self, uid: int) -> bool:
        uid = int(uid)
        return uid in self._seen_bvids or uid in self._last_pubdates

    def detect_new_videos(
        self, uid: int, latest: list[UpVideoBrief]
    ) -> list[UpVideoBrief]:
        """Return newly published videos in chronological (oldest-first) order.

        If no baseline exists yet (e.g. an older state file or failed initial
        fetch), the current list establishes the baseline and returns [].
        """
        uid = int(uid)
        if not latest:
            return []
        if not self.has_baseline(uid):
            self.record_videos(uid, latest)
            return []

        seen = set(self._seen_bvids.get(uid, ()))
        last_pubdate = self._last_pubdates.get(uid, 0)
        new_items = [
            item
            for item in latest
            if item.bvid
            and item.bvid not in seen
            and (last_pubdate <= 0 or item.created > last_pubdate)
        ]
        new_items.sort(key=lambda item: item.created)
        return new_items

    def record_videos(self, uid: int, videos: list[UpVideoBrief]) -> None:
        uid = int(uid)
        if not videos:
            self._seen_bvids.setdefault(uid, [])
            self._last_pubdates.setdefault(uid, 0)
            return

        existing = list(self._seen_bvids.get(uid, ()))
        seen_set = set(existing)
        # Keep newest BVIDs first in the bounded seen list.
        ordered_new = sorted(videos, key=lambda v: v.created, reverse=True)
        merged = [v.bvid for v in ordered_new if v.bvid and v.bvid not in seen_set]
        merged.extend(existing)
        self._seen_bvids[uid] = merged[:MAX_SEEN_BVIDS]

        max_created = max((v.created for v in videos), default=0)
        if max_created > self._last_pubdates.get(uid, 0):
            self._last_pubdates[uid] = max_created

    def to_dict(self) -> dict[str, Any]:
        return {
            "subscriptions": {
                str(uid): list(umos) for uid, umos in self._subscriptions.items()
            },
            "up_names": {
                str(uid): name for uid, name in self._up_names.items() if name
            },
            "last_videos": {
                str(uid): {
                    "pubdate": int(self._last_pubdates.get(uid, 0)),
                    "seen_bvids": list(self._seen_bvids.get(uid, ())),
                }
                for uid in self._subscriptions
                if self.has_baseline(uid)
            },
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, raw: str | None) -> UpSubscriptionStore:
        store = cls()
        if not raw:
            return store
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            return store
        if not isinstance(decoded, dict):
            return store

        subs = decoded.get("subscriptions")
        if isinstance(subs, dict):
            for raw_uid, raw_umos in subs.items():
                try:
                    uid = int(raw_uid)
                except (TypeError, ValueError):
                    continue
                if uid <= 0 or not isinstance(raw_umos, list):
                    continue
                cleaned = list(
                    dict.fromkeys(
                        str(umo).strip() for umo in raw_umos if str(umo or "").strip()
                    )
                )
                if cleaned:
                    store._subscriptions[uid] = cleaned

        names = decoded.get("up_names")
        if isinstance(names, dict):
            for raw_uid, raw_name in names.items():
                try:
                    uid = int(raw_uid)
                except (TypeError, ValueError):
                    continue
                if uid in store._subscriptions and str(raw_name or "").strip():
                    store._up_names[uid] = str(raw_name).strip()

        last_videos = decoded.get("last_videos")
        if isinstance(last_videos, dict):
            for raw_uid, state in last_videos.items():
                try:
                    uid = int(raw_uid)
                except (TypeError, ValueError):
                    continue
                if uid not in store._subscriptions or not isinstance(state, dict):
                    continue
                try:
                    pubdate = int(state.get("pubdate") or 0)
                except (TypeError, ValueError):
                    pubdate = 0
                raw_seen = state.get("seen_bvids")
                seen = (
                    [
                        str(b).strip()
                        for b in raw_seen
                        if str(b or "").strip()
                    ][:MAX_SEEN_BVIDS]
                    if isinstance(raw_seen, list)
                    else []
                )
                store._last_pubdates[uid] = max(pubdate, 0)
                store._seen_bvids[uid] = seen

        return store


def save_store_atomic(path: Path, store: UpSubscriptionStore) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(store.to_json(), encoding="utf-8")
    os.replace(tmp_path, path)
