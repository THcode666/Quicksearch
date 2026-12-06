"""机台截图自动抓取。

线上人员在反馈报错里点“🖥 抓取机台截图”时，从工程师在「设置」里指定的目录
按日期/时间倒序取最近的 N 张图片，自动填进反馈附件。

兼容三种目录组织方式（自动识别，换机台/换软件都不用重配）：
1. 按日期分子文件夹：``2026-12-06\\``、``2026_12_06\\``、``20261206\\``、``2026年12月06日\\``；
2. 图片平铺，文件名里带日期：``20261206_1030.png``、``2026-12-06 10-30-00.png``；
3. 都不带日期：按文件修改时间（mtime）判断日期。

只读操作：本模块只枚举与排序，不复制、不修改源目录里的任何文件。
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}

# 单次最多枚举的图片数：目录指错（如指到 C:\）时不会让界面卡死
MAX_SCAN = 20000

_DATE_PATTERNS = (
    # 2026-12-06 / 2026_12_06 / 2026.12.06 / 2026年12月06日
    re.compile(r"(20\d{2})[-_.年](\d{1,2})[-_.月](\d{1,2})"),
    # 20261206
    re.compile(r"(20\d{2})(\d{2})(\d{2})"),
)


def _date_from_text(text: str) -> date | None:
    """从文件夹名/文件名里解析日期；解析不出或非法返回 None。"""
    for pat in _DATE_PATTERNS:
        m = pat.search(str(text))
        if not m:
            continue
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            continue
        try:
            return date(y, mo, d)
        except ValueError:
            continue
    return None


def _is_image(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXTS


def iter_images(root: Path):
    """枚举根目录与一层子目录里的图片（不递归更深层，避免误指大目录时遍历海量文件）。"""
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    seen = 0
    for e in entries:
        if e.name.startswith("."):
            continue
        try:
            if e.is_dir(follow_symlinks=False):
                try:
                    sub = list(os.scandir(e.path))
                except OSError:
                    continue
                for s in sub:
                    if s.name.startswith(".") or not _is_image(s.name):
                        continue
                    try:
                        if s.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    yield Path(s.path)
                    seen += 1
                    if seen >= MAX_SCAN:
                        return
            elif _is_image(e.name):
                yield Path(e.path)
                seen += 1
                if seen >= MAX_SCAN:
                    return
        except OSError:
            continue


def _sort_key(path: Path) -> tuple[date, float] | None:
    """(所属日期, 文件修改时间)。日期优先取文件夹名，其次文件名，最后用 mtime。"""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    day = (_date_from_text(path.parent.name) or _date_from_text(path.stem)
           or datetime.fromtimestamp(mtime).date())
    return day, mtime


def pick_latest(root: Path, count: int, target_date: date | None = None) -> list[Path]:
    """取最近的 count 张图（新→旧）。

    target_date 给定时优先取当天的图；当天不足 count 张则按日期往前补齐，
    这样线上人员选 3 张但当天只有 1 张截图时，仍能拿到最近 3 张。
    """
    root = Path(root)
    if not root.is_dir():
        return []
    items: list[tuple[Path, tuple[date, float]]] = []
    for p in iter_images(root):
        key = _sort_key(p)
        if key is not None:
            items.append((p, key))
    if not items:
        return []
    if target_date is not None:
        same_day = [it for it in items if it[1][0] == target_date]
        others = [it for it in items if it[1][0] != target_date]
        same_day.sort(key=lambda it: it[1][1], reverse=True)
        others.sort(key=lambda it: it[1], reverse=True)
        items = same_day + others
    else:
        items.sort(key=lambda it: it[1], reverse=True)
    return [p for p, _k in items[:max(0, int(count))]]


def latest_date(root: Path) -> date | None:
    """目录里最新一张图所属的日期（用于设置页展示“最近可用截图”）。"""
    root = Path(root)
    if not root.is_dir():
        return None
    best: tuple[date, float] | None = None
    for p in iter_images(root):
        key = _sort_key(p)
        if key is not None and (best is None or key > best):
            best = key
    return best[0] if best else None


def available_count(root: Path, target_date: date | None = None) -> int:
    """目录里有多少张可用图片（可按日期过滤），用于抓取前的提示。"""
    root = Path(root)
    if not root.is_dir():
        return 0
    if target_date is None:
        return sum(1 for _ in iter_images(root))
    n = 0
    for p in iter_images(root):
        key = _sort_key(p)
        if key is not None and key[0] == target_date:
            n += 1
    return n
