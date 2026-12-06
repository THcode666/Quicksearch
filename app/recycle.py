"""回收站：被删除的「反馈记录」与「搜索记录」保留 7 天，可恢复，到期自动清理。

为什么单独一份 `recycle.json` 而不是直接复用 SOP 的 `trash.json`：
  * SOP 回收站是「整份文件 + 页面图片目录」，删除粒度是目录；
  * 这两类是纯 JSON 记录，删除粒度是单条，且要带 7 天到期时间；
  * 混在一起字段语义会打架（Sop 有 pages/name，反馈只有 query/remark）。

条目格式：
    {"kind": "feedback"|"searchlog", "id": "...", "deleted_at": "2026-12-06 21:00:00",
     "expire_at": "2026-12-13 21:00:00", "payload": {...原始记录...}}

设计取舍：删除时**不动截图文件**——恢复要能拿回图片；真正删文件只在「过期清理」
或「彻底删除」时发生，这期间占用很小（截图都是几十 KB）。
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .store import Feedback, SearchLog, Store, load_json, save_json_atomic

RETENTION_DAYS = 7                    # 保留天数（需求：自动保留 7 天防误删）
KIND_TEXT = {"feedback": "反馈记录", "searchlog": "搜索记录"}
_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def _now() -> datetime:
    return datetime.now()


def _parse(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, _TIME_FMT)
    except (TypeError, ValueError):
        return None


class RecycleBin:
    """挂在 Store 上的轻量回收站（同一份数据目录由多台电脑共用）。"""

    def __init__(self, store: Store):
        self.store = store
        self.path = store.data_dir / "recycle.json"
        self._items: list[dict] | None = None

    # ---------- 读写 ----------
    def _load(self, force: bool = False) -> list[dict]:
        if self._items is not None and not force:
            return self._items
        raw = load_json(self.path, {"version": 1, "records": []})
        recs = raw.get("records", []) if isinstance(raw, dict) else []
        self._items = [r for r in recs if isinstance(r, dict) and r.get("id")]
        return self._items

    def _save(self) -> None:
        save_json_atomic(self.path, {"version": 1, "records": self._items or []},
                         indent=None)      # 紧凑：条目可能上千

    def reload(self) -> None:
        self._items = None

    # ---------- 写 ----------
    def add(self, kind: str, payload: dict, deleted_at: datetime | None = None) -> None:
        self.add_many(kind, [payload], deleted_at)

    def add_many(self, kind: str, payloads: list[dict],
                 deleted_at: datetime | None = None) -> None:
        """批量入回收站（清空搜索记录时一次写盘，避免 N 次 save）。"""
        items = self._load(force=True)
        when = deleted_at or _now()
        expire = when + timedelta(days=RETENTION_DAYS)
        for payload in payloads:
            rec_id = str(payload.get("id") or "")
            if not rec_id:
                continue
            items = [r for r in items if not (r.get("kind") == kind and r.get("id") == rec_id)]
            items.append({"kind": kind, "id": rec_id,
                          "deleted_at": when.strftime(_TIME_FMT),
                          "expire_at": expire.strftime(_TIME_FMT),
                          "payload": payload})
        self._items = items
        self._save()

    # ---------- 读 ----------
    def entries(self) -> list[dict]:
        """有效条目（先清理过期），新删的排前面，附带 kind_text / title / days_left。"""
        self.purge_expired()
        out = []
        for r in sorted(self._load(), key=lambda x: x.get("deleted_at", ""), reverse=True):
            payload = r.get("payload") or {}
            exp = _parse(str(r.get("expire_at") or ""))
            # 向上取整：刚删的显示 7 天，而不是被截断成 6
            days = (max(0, math.ceil((exp - _now()).total_seconds() / 86400))
                    if exp else 0)
            out.append({**r, "kind_text": KIND_TEXT.get(r.get("kind"), r.get("kind")),
                        "title": self._title(r.get("kind"), payload),
                        "days_left": days})
        return out

    @staticmethod
    def _title(kind: str, payload: dict) -> str:
        if kind == "feedback":
            fb = Feedback.from_dict(payload)
            n = len(fb.shots)
            return fb.query + (f"（{n} 张截图）" if n else "")
        rec = SearchLog.from_dict(payload)
        return rec.query + ("（有截图）" if rec.shot else "")

    def count(self) -> int:
        self.purge_expired()
        return len(self._load())

    # ---------- 恢复 / 彻底删除 ----------
    def take(self, kind: str, rec_id: str) -> dict | None:
        """从回收站取出条目（并立即落盘移除），调用方负责把数据写回业务列表。"""
        items = self._load(force=True)
        for i, r in enumerate(items):
            if r.get("kind") == kind and r.get("id") == rec_id:
                item = items.pop(i)
                self._items = items
                self._save()
                return item
        return None

    def remove(self, kind: str, rec_id: str) -> bool:
        """彻底删除：条目 + 关联截图文件一起删。"""
        items = self._load(force=True)
        target = next((r for r in items
                       if r.get("kind") == kind and r.get("id") == rec_id), None)
        if target is None:
            return False
        self._items = [r for r in items if r is not target]
        self._save()
        self._delete_files(kind, target.get("payload") or {})
        return True

    def clear(self) -> int:
        items = self._load(force=True)
        self._items = []
        self._save()
        for r in items:
            self._delete_files(str(r.get("kind") or ""), r.get("payload") or {})
        return len(items)

    # ---------- 过期清理 ----------
    def purge_expired(self, now: datetime | None = None) -> int:
        items = self._load(force=True)
        now = now or _now()
        kept, expired = [], []
        for r in items:
            exp = _parse(str(r.get("expire_at") or ""))
            (expired if exp and exp <= now else kept).append(r)
        if not expired:
            self._items = kept
            return 0
        self._items = kept
        self._save()
        for r in expired:
            self._delete_files(str(r.get("kind") or ""), r.get("payload") or {})
        return len(expired)

    # ---------- 文件清理 ----------
    def _delete_files(self, kind: str, payload: dict) -> None:
        import shutil
        data_dir = self.store.data_dir
        if kind == "feedback":
            shutil.rmtree(data_dir / "feedback_shots" / str(payload.get("id") or ""),
                          ignore_errors=True)
        elif kind == "searchlog":
            shot = str(payload.get("shot") or "")
            if shot:
                p = data_dir / shot
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
