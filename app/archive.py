"""搜索记录按月归档 → Excel 可直接打开的 CSV（数据目录下的「历史记录」文件夹）。

与「把全部记录塞进一个 Excel」的本质区别：
  * **JSONL 是主账本**：只追加、多机并发互不覆盖、写入 O(1)；
  * **CSV 是按月产物**：给人看、给车间统计。生成后软件不会无缘无故改写它，
    所以工程师在 Excel 里加的备注/公式/列宽不会被下次归档覆盖；
  * 归档文件正被 Excel 打开（Windows 独占锁）导致写不进去时，**不报错、不丢数据**：
    先落一份「待补」副本，等 Excel 关掉后下次进软件自动补写正式文件；
  * 只有两种情况才会改写某月 CSV：① 文件不存在（首次归档或被误删）；
    ② 文件内容与本程序上次写入的 SHA1 完全一致（说明没人动过）且该月又有新记录追加。
    只要 SHA1 对不上（人工改过、或别的机器/手工放的文件），一律不覆盖。

文件命名（定长，便于按文件名排序与检索）：
    历史记录/搜索记录_2026-11.csv
    历史记录/搜索记录_2026-11_待补_20261206_2115.csv      （Excel 占用时的临时兜底副本）
    历史记录/搜索记录_2026-11_补充_20261220_0900.csv      （原文件被人工改过时的新增副本）
    历史记录/_归档状态.json                                （归档进度与文件指纹，勿手改）
"""
from __future__ import annotations

import csv
import hashlib
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .store import SearchLog, Store, load_json, save_json_atomic

ARCHIVE_DIRNAME = "历史记录"
STATE_FILENAME = "_归档状态.json"
LOCK_FILENAME = ".归档.lock"
LOCK_STALE_SECS = 180          # 锁文件超过 3 分钟视为上次进程异常退出
PENDING_RETRY_SECS = 300       # 待补副本的重试间隔（避免每次切页都全量扫描）
CSV_HEADER = ["日期", "时间", "所搜报警代码", "结果", "报错截图"]
AUTORUN = True                 # 自测时可关掉后台自动归档，保证断言确定性


@dataclass
class ArchiveReport:
    """一次归档的结果（供界面显示提示）。"""
    ran: bool = False
    reason: str = ""                       # 未执行的原因（已是最新 / 另一台电脑在跑…）
    scanned: int = 0                       # 扫描到的有效记录数（按 id 去重后）
    written: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    human_modified: list[str] = field(default_factory=list)
    unknown_time: int = 0                  # 时间字段损坏、无法判断月份的记录数
    archived: list[str] = field(default_factory=list)   # 当前已有 CSV 的月份（升序）
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def archive_dir_of(store: Store) -> Path:
    return Path(store.data_dir) / ARCHIVE_DIRNAME


def _sha1_file(path: Path, chunk: int = 64 * 1024) -> str:
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
    except OSError:
        return ""
    return h.hexdigest()


def month_of(rec: SearchLog) -> str | None:
    """从 "YYYY-MM-DD HH:MM:SS" 里取 "YYYY-MM"；格式不对返回 None（不归档、留在日志里）。"""
    t = (rec.time or "").strip()
    if len(t) < 7 or t[4] != "-" or not (t[:4].isdigit() and t[5:7].isdigit()):
        return None
    m = int(t[5:7])
    if not 1 <= m <= 12:
        return None
    return t[:7]


def _csv_row_count(path: Path) -> int:
    """CSV 里的数据行数（不含表头）；读不到（正被 Excel 独占）返回 -1。"""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return -1
    return max(0, len([ln for ln in text.splitlines() if ln.strip()]) - 1)


def _write_csv_atomic(path: Path, rows: list[SearchLog]) -> None:
    """原子写入 CSV（UTF-8 BOM，Excel/WPS 双击不乱码）。

    目标文件被 Excel 打开时 os.replace 会抛 PermissionError，原样抛给调用方处理。
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(CSV_HEADER)
            for r in rows:
                d, _, t = r.time.partition(" ")
                w.writerow([d, t, r.query,
                            "已搜到" if r.found else "缺少对应SOP",
                            "有截图" if r.shot else "无"])
        os.replace(tmp, path)          # 目标被占用 → PermissionError（WinError 32/5）
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _acquire_lock(adir: Path) -> Path | None:
    """跨机器的轻量互斥：20 台电脑共用共享盘时，避免同时写同一个月的 CSV。"""
    lp = adir / LOCK_FILENAME
    for _ in range(2):
        try:
            fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lp.stat().st_mtime > LOCK_STALE_SECS:
                    lp.unlink()        # 上次进程崩了留下的死锁
                    continue
            except OSError:
                pass
            return None
        except OSError:
            return None                # 目录不可写：静默跳过，下次再试
        try:
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
        finally:
            os.close(fd)
        return lp
    return None


def _release_lock(lp: Path) -> None:
    try:
        lp.unlink()
    except OSError:
        pass


def _drop_pending(adir: Path, item: dict) -> None:
    """待补副本已被正式文件取代：核对指纹一致后删除，避免目录里堆重复文件。"""
    name = str(item.get("file") or "")
    if not name:
        return
    p = adir / name
    try:
        if p.exists() and _sha1_file(p) == str(item.get("sha1") or ""):
            p.unlink()
    except OSError:
        pass


def run_archive(store: Store, now: datetime | None = None,
                force: bool = False) -> ArchiveReport:
    """把「上个月及更早」的记录写成 CSV。当月仍在追加，不归档。"""
    now = now or datetime.now()
    cur_month = now.strftime("%Y-%m")
    rep = ArchiveReport()
    adir = archive_dir_of(store)
    state_path = adir / STATE_FILENAME
    state = load_json(state_path, {"version": 1, "months": {}, "pending": [],
                                   "last_scan_month": "", "last_attempt": 0})
    if not isinstance(state, dict):
        state = {"version": 1, "months": {}, "pending": []}
    pending: list[dict] = [p for p in (state.get("pending") or []) if isinstance(p, dict)]
    rep.archived = sorted(k for k in (state.get("months") or {}) if isinstance(k, str))

    # 快速路径：本月已扫描过且没有待补 → 什么都不做（只读一个小 JSON）
    if not force:
        if state.get("last_scan_month") == cur_month and not pending:
            rep.reason = "本月已归档过，无需重复扫描"
            return rep
        if pending and time.time() - float(state.get("last_attempt") or 0) < PENDING_RETRY_SECS:
            rep.reason = "上次归档没写成（文件可能正被 Excel 打开），稍后自动重试"
            return rep

    adir.mkdir(parents=True, exist_ok=True)
    lock = _acquire_lock(adir)
    if lock is None:
        rep.reason = "另一台电脑正在归档，稍后自动重试"
        return rep

    try:
        rep.ran = True
        records = store.read_all_search_logs()       # 按 id 去重后的旧→新全量
        rep.scanned = len(records)
        buckets: dict[str, list[SearchLog]] = {}
        for r in records:
            m = month_of(r)
            if m is None:
                rep.unknown_time += 1
                continue
            buckets.setdefault(m, []).append(r)

        months_state: dict = state.setdefault("months", {})
        for month in sorted(buckets):
            if month >= cur_month:                   # 当月还在写，不归档
                continue
            rows = buckets[month]
            target = adir / f"搜索记录_{month}.csv"
            prev = months_state.get(month)
            if prev is None:
                prev = months_state.setdefault(month, {})
            stored_sha = str(prev.get("sha1") or "")
            stored_rows = int(prev.get("rows") or 0)
            if target.exists():
                actual = _sha1_file(target)          # 被 Excel 独占时读不到 → 返回 ""
                if not actual:
                    if not stored_sha:
                        continue      # 指纹未知又读不到：宁可不碰，等下次
                    # 自己的文件但暂时读不到（正被 Excel 打开）：照常尝试重写，
                    # 写不进去会落到「待补」副本，数据不会丢
                elif not stored_sha or actual != stored_sha:
                    # 文件被人动过（加备注/加列/或不是本程序生成）→ 绝不覆盖
                    if not prev.get("human_flagged"):
                        prev["human_flagged"] = True
                        rep.human_modified.append(target.name)
                    _maybe_supplement(adir, month, rows, prev, rep, now)
                    continue
                elif len(rows) <= stored_rows:
                    continue                         # 本程序写的、且没有新记录 → 不动
            _save_month(adir, month, rows, target, months_state, pending, rep, now)

        # 待补副本补写正式文件（Excel 关掉之后）
        still: list[dict] = []
        for item in pending:
            month = str(item.get("month") or "")
            if not month:
                continue
            target = adir / f"搜索记录_{month}.csv"
            if target.exists():
                # 正式文件里已有的行数 >= 待补副本 → 已经有更完整的版本，删掉待补副本收工；
                # 读不到（Excel 还开着）或行数不足 → 继续尝试补写
                if _csv_row_count(target) >= int(item.get("rows") or 0):
                    months_state.setdefault(month, {})
                    _drop_pending(adir, item)
                    continue
            rows = buckets.get(month, [])
            if not rows:
                continue                             # 记录被删光了，放弃这份待补
            try:
                _write_csv_atomic(target, rows)
            except OSError:
                still.append(item)                   # Excel 还开着，下次再来
                continue
            months_state[month] = {"file": target.name, "sha1": _sha1_file(target),
                                   "rows": len(rows),
                                   "written_at": now.strftime("%Y-%m-%d %H:%M:%S")}
            rep.written.append(target.name)
            _drop_pending(adir, item)
        state["pending"] = still
        rep.archived = sorted(months_state)

        state["last_scan_month"] = cur_month
        state["last_attempt"] = time.time()
        save_json_atomic(state_path, state)
        _write_readme_once(adir)
    except OSError as e:
        rep.error = f"归档失败：{e}"
    finally:
        _release_lock(lock)
    return rep


def _save_month(adir: Path, month: str, rows: list[SearchLog], target: Path,
                months_state: dict, pending: list[dict], rep: ArchiveReport,
                now: datetime) -> None:
    """写某月正式 CSV；被 Excel 占用则落「待补」副本（数据一个字节都不丢）。"""
    try:
        _write_csv_atomic(target, rows)
    except OSError as e:
        pname = f"搜索记录_{month}_待补_{datetime.now():%Y%m%d_%H%M%S}.csv"
        ppath = adir / pname
        try:
            _write_csv_atomic(ppath, rows)
        except OSError as e2:
            rep.error = f"{month} 归档失败：{e2}"
            return
        # 数据已经安全落在待补副本里，关掉 Excel 后会自动补写成正式文件
        pending.append({"month": month, "file": pname, "sha1": _sha1_file(ppath),
                        "rows": len(rows),
                        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "reason": str(e)})
        rep.pending.append(pname)
        return
    months_state[month] = {"file": target.name, "sha1": _sha1_file(target),
                           "rows": len(rows),
                           "written_at": now.strftime("%Y-%m-%d %H:%M:%S")}
    rep.written.append(target.name)


def _maybe_supplement(adir: Path, month: str, rows: list[SearchLog], prev: dict,
                      rep: ArchiveReport, now: datetime) -> None:
    """原文件被人工改过：新增记录另存一份「补充」CSV，让人自己合并，绝不覆盖原件。"""
    stored_rows = int(prev.get("rows") or 0)
    if len(rows) <= stored_rows:
        return
    sup = prev.get("supplement") or {}
    if sup.get("file"):
        sp = adir / str(sup["file"])
        if sp.exists() and _sha1_file(sp) == str(sup.get("sha1") or "") \
                and len(rows) <= int(sup.get("rows") or 0):
            return
    name = f"搜索记录_{month}_补充_{datetime.now():%Y%m%d_%H%M%S}.csv"
    path = adir / name
    try:
        _write_csv_atomic(path, rows)
    except OSError:
        return
    prev["supplement"] = {"file": name, "sha1": _sha1_file(path), "rows": len(rows),
                          "at": now.strftime("%Y-%m-%d %H:%M:%S")}
    rep.written.append(name)


def _write_readme_once(adir: Path) -> None:
    """放一份简短说明，免得现场同事以为这些 CSV 是主数据库。"""
    p = adir / "说明.txt"
    if p.exists():
        return
    try:
        p.write_text(
            "搜索记录历史归档（由 Quicksearch 自动生成）\n"
            "================================================\n"
            "1. 本文件夹里每月一个 CSV，用 Excel / WPS 双击即可打开。\n"
            "2. 软件自动生成的文件不会被随便改写；你在这份表里加的备注、公式、\n"
            "   列宽都会保留——除非当月又产生新记录且该表未被改动过。\n"
            "3. 若你手工改过某月的表，软件不会再动它；当月又有新记录时，\n"
            "   会另存一份「搜索记录_YYYY-MM_补充_日期.csv」，请你自行合并。\n"
            "4. 「_待补_」文件是当时该表正被 Excel 打开、写不进去时的临时副本，\n"
            "   关掉 Excel 后软件会自动补写成正式文件并删除它。\n"
            "5. 原始数据仍是数据目录下的 searchlog*.jsonl（一行一条），\n"
            "   CSV 删了也能重新生成；「导出全部历史」可随时导出完整记录。\n",
            encoding="utf-8-sig")
    except OSError:
        pass
