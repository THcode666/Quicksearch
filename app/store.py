"""数据层：SOP 与反馈记录的内存模型 + JSON 持久化（原子写入，兼容网络共享盘）。"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
PPT_EXTS = {".ppt", ".pptx"}

STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"
STATUS_TEXT = {STATUS_PENDING: "待补充", STATUS_RESOLVED: "已解决"}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def natural_key(text: str) -> list:
    """自然排序键：数字按数值比较、字母忽略大小写，中文按原顺序稳定排列。"""
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", str(text))]


def save_json_atomic(path: Path, obj, indent=1) -> None:
    """原子化写 JSON。网络盘上 os.replace 可能因他人占用失败，退化为直接覆盖并重试。

    indent=None 生成紧凑 JSON：大体量的数据文件（搜索记录/反馈）体积更小、读写更快。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=indent)
    tmp = path.with_name(path.name + ".tmp")
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            try:
                os.replace(tmp, path)
            except OSError:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                try:
                    tmp.unlink()
                except OSError:
                    pass
            return
        except PermissionError as e:  # 共享盘上文件正被其他电脑读取
            last_err = e
            time.sleep(0.15 * (attempt + 1))
    raise OSError(f"写入失败：{path}（{last_err}）")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception:
        # 文件损坏时不让软件崩溃：备份坏文件后从头开始
        try:
            path.rename(path.with_name(f"{path.name}.corrupt-{new_id()}"))
        except OSError:
            pass
        return default


@dataclass
class Sop:
    id: str = ""
    name: str = ""
    alarm_codes: list = field(default_factory=list)   # 关联的报警代码，可多个
    solution: str = ""                                # 解决方式说明
    pages: list = field(default_factory=list)         # 页面文件名（相对 media/<id>/）
    originals: list = field(default_factory=list)     # 保留的 PPT 原文件 [{"file","name"}]
    source: str = "image"                             # image | ppt | mixed
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self):
        if not self.id:
            self.id = new_id()
        if not self.created_at:
            self.created_at = now_str()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Sop":
        s = Sop(
            id=str(d.get("id") or new_id()),
            name=str(d.get("name") or ""),
            alarm_codes=[str(c) for c in (d.get("alarm_codes") or [])],
            solution=str(d.get("solution") or ""),
            pages=[str(p) for p in (d.get("pages") or [])],
            originals=[{"file": str(o.get("file")), "name": str(o.get("name"))}
                       for o in (d.get("originals") or []) if isinstance(o, dict)],
            source=str(d.get("source") or "image"),
            created_at=str(d.get("created_at") or ""),
            updated_at=str(d.get("updated_at") or ""),
        )
        return s

    @property
    def code_text(self) -> str:
        return " ".join(self.alarm_codes)


@dataclass
class SopVersion:
    """SOP 的一个历史版本快照（页面图片存 Data/versions/<sop_id>/<version_id>/）。"""
    id: str = ""
    sop_id: str = ""
    saved_at: str = ""         # 快照时间
    name: str = ""
    alarm_codes: list = field(default_factory=list)
    solution: str = ""
    pages: list = field(default_factory=list)   # 版本目录内的页面文件名
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "SopVersion":
        return SopVersion(
            id=str(d.get("id") or new_id()),
            sop_id=str(d.get("sop_id") or ""),
            saved_at=str(d.get("saved_at") or ""),
            name=str(d.get("name") or ""),
            alarm_codes=[str(c) for c in (d.get("alarm_codes") or [])],
            solution=str(d.get("solution") or ""),
            pages=[str(p) for p in (d.get("pages") or [])],
            note=str(d.get("note") or ""),
        )


@dataclass
class TrashEntry:
    """回收站条目：被删除的 SOP + 删除时间（页面文件在 Data/trash/<sop_id>/）。"""
    sop: Sop
    deleted_at: str = ""

    def to_dict(self) -> dict:
        return {"sop": self.sop.to_dict(), "deleted_at": self.deleted_at}

    @staticmethod
    def from_dict(d: dict) -> "TrashEntry":
        return TrashEntry(sop=Sop.from_dict(d.get("sop") or {}),
                          deleted_at=str(d.get("deleted_at") or ""))


@dataclass
class Feedback:
    id: str = ""
    query: str = ""            # 报错名称 / 搜索内容
    remark: str = ""           # 备注
    status: str = STATUS_PENDING
    created_at: str = ""
    resolved_at: str = ""
    shots: list = field(default_factory=list)   # 反馈附件截图，相对 data_dir 的路径

    def __post_init__(self):
        if not self.id:
            self.id = new_id()
        if not self.created_at:
            self.created_at = now_str()

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Feedback":
        return Feedback(
            id=str(d.get("id") or new_id()),
            query=str(d.get("query") or ""),
            remark=str(d.get("remark") or ""),
            status=str(d.get("status") or STATUS_PENDING),
            created_at=str(d.get("created_at") or ""),
            resolved_at=str(d.get("resolved_at") or ""),
            shots=[str(s) for s in (d.get("shots") or [])],
        )


@dataclass
class SearchLog:
    """一条搜索记录：谁在什么时候搜了什么、有没有找到 SOP、是否提交了报错截图。

    日志文件是**只追加**的：修改截图/删除记录都是再追加一条同 id 的新行
    （删除时带 deleted=True），读取时按 id 去重、以最后一条为准。
    这样既不会把归档文件里的历史行复制进活动文件，也不用改写别人正在读的文件。
    """
    id: str = ""
    query: str = ""
    time: str = ""             # "2026-09-21 10:23:45"，日期与时间可按空格拆分显示
    found: bool = True
    shot: str = ""             # 机台报错截图，相对 data_dir 的路径（如 shots/<id>.png）
    deleted: bool = False      # 删除标记（tombstone）

    def __post_init__(self):
        if not self.id:
            self.id = new_id()
        if not self.time:
            self.time = now_str()

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def _coerce_found(value) -> bool:
        """旧版本 found 字段可能是 bool / "已搜到" / "缺少SOP" / 0.0 / "true"。"""
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value or "").strip().casefold()
        if text in ("1", "true", "yes", "y", "ok", "found", "已搜到", "找到", "已找到", "命中"):
            return True
        if text in ("0", "false", "no", "n", "miss", "未找到", "缺少sop", "没有", "无"):
            return False
        return True     # 认不出来时按"已找到"处理，避免把记录误标成缺失

    @staticmethod
    def from_dict(d: dict) -> "SearchLog":
        """容错解析：兼容 v1.7 及更早版本可能出现的字段名/时间格式差异。

        旧版本字段别名：keyword/keywords/alarm_code/code/text → query；
        result/ok/hit/success → found；screenshot/img/image/pic → shot；
        date + time 分开存 → 合并成 "YYYY-MM-DD HH:MM:SS"。
        """
        if not isinstance(d, dict):
            d = {}
        query = (d.get("query") or d.get("keyword") or d.get("keywords")
                 or d.get("alarm_code") or d.get("code") or d.get("text") or "")
        raw_time = (d.get("time") or d.get("datetime") or d.get("created_at")
                    or d.get("ts") or d.get("date") or "")
        if isinstance(raw_time, (int, float)) and raw_time > 1_000_000_000:
            try:
                raw_time = datetime.fromtimestamp(float(raw_time)).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError, OverflowError):
                raw_time = ""
        raw_time = str(raw_time or "").strip()
        date_part = str(d.get("date") or "").strip()
        # 只有日期 + 短时间（10:23:45）时才拼；已是完整时间戳就不动
        if date_part and raw_time and " " not in raw_time and raw_time != date_part:
            raw_time = f"{date_part} {raw_time}"
        elif not raw_time:
            raw_time = date_part
        found = SearchLog._coerce_found(d.get("found", d.get("result", d.get("ok", d.get("hit", True)))))
        shot = (d.get("shot") or d.get("screenshot") or d.get("img")
                or d.get("image") or d.get("pic") or "")
        return SearchLog(
            id=str(d.get("id") or new_id()),
            query=str(query or ""),
            time=raw_time,
            found=found,
            shot=str(shot or ""),
            deleted=bool(d.get("deleted", False)),
        )


class Store:
    """SOP 库 + 反馈记录 + 搜索记录 + 回收站 + 版本快照。所有数据都在 data_dir 下：

    Data/
      sops.json        SOP 索引（只含元数据，启动时整体载入内存，体积极小）
      feedback.json    反馈记录
      searchlog.jsonl  搜索记录（一行一条的追加式日志：多机并发只追加不覆盖，O(1)写入；
                       超 5MB 自动归档为 searchlog-<时间戳>.jsonl）
      versions.json    版本快照索引（每个 SOP 保留最近 MAX_VERSIONS 个版本）
      trash.json       回收站索引
      media/<sop_id>/  SOP 页面图片（查看时按需加载，不常驻内存）
      versions/<sop_id>/<版本id>/  各版本页面图片快照
      trash/<sop_id>/  回收站中 SOP 的页面图片
    """

    MAX_RENDER_ROWS = 500     # 列表页一次最多渲染的行数（超过部分用筛选缩小范围）
    SEARCHLOG_ROTATE_BYTES = 5 * 1024 * 1024   # 搜索日志超 5MB 自动归档
    SEARCHLOG_TAIL_BYTES = 256 * 1024          # 页面显示只解析日志尾部（约2千条）
    MAX_VERSIONS = 10         # 每个 SOP 保留的版本快照数（超出自动裁剪最旧的）

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.media_root = self.data_dir / "media"
        self.sops_path = self.data_dir / "sops.json"
        self.feedback_path = self.data_dir / "feedback.json"
        self.searchlog_path = self.data_dir / "searchlog.jsonl"
        self.versions_path = self.data_dir / "versions.json"
        self.trash_path = self.data_dir / "trash.json"
        self.sops: list[Sop] = []
        self.feedback: list[Feedback] = []
        self.trash: list[TrashEntry] = []
        self.versions: dict[str, list[SopVersion]] = {}   # sop_id → 旧→新
        # 各数据文件的 (mtime, size) 签名缓存：文件没变就跳过重新解析（多机同步的重读代价优化）。
        # 只比 mtime 会因 Windows 时间戳粒度漏掉同一时间片内的他机写入（append 必然改变 size，
        # 双特征可关闭该竞态窗口）；哨兵 object() 保证首次必读。
        self._sigs: dict[str, object] = {k: object() for k in
                                         ("sops", "feedback", "trash", "versions", "recycle")}
        # 回收站（反馈记录 / 搜索记录删除后保留 7 天）；延迟导入避免与 recycle.py 循环引用
        from .recycle import RecycleBin
        self.recycle = RecycleBin(self)
        self.load_all()

    # ---------- 基础 ----------
    @staticmethod
    def _file_sig(path: Path):
        try:
            st = os.stat(path)
            return (st.st_mtime, st.st_size)
        except OSError:
            return None

    def _changed(self, key: str, path: Path) -> bool:
        """文件签名与上次加载/保存时不一致 → 需要重读（首次必读）。"""
        return Store._file_sig(path) != self._sigs[key]

    def _mark(self, key: str, path: Path) -> None:
        self._sigs[key] = Store._file_sig(path)

    def _load_sops(self, force: bool = False) -> None:
        if not force and not self._changed("sops", self.sops_path):
            return
        raw = load_json(self.sops_path, {"version": 1, "sops": []})
        self.sops = [Sop.from_dict(d) for d in raw.get("sops", [])]
        self._mark("sops", self.sops_path)

    def _load_feedback(self, force: bool = False) -> None:
        if not force and not self._changed("feedback", self.feedback_path):
            return
        raw = load_json(self.feedback_path, {"version": 1, "records": []})
        self.feedback = [Feedback.from_dict(d) for d in raw.get("records", [])]
        self._mark("feedback", self.feedback_path)

    def _load_trash(self, force: bool = False) -> None:
        if not force and not self._changed("trash", self.trash_path):
            return
        raw = load_json(self.trash_path, {"version": 1, "records": []})
        self.trash = [TrashEntry.from_dict(d) for d in raw.get("records", [])]
        self._mark("trash", self.trash_path)

    def _load_versions(self, force: bool = False) -> None:
        if not force and not self._changed("versions", self.versions_path):
            return
        raw = load_json(self.versions_path, {"version": 1, "records": []})
        self.versions = {}
        for d in raw.get("records", []):
            v = SopVersion.from_dict(d)
            self.versions.setdefault(v.sop_id, []).append(v)
        self._mark("versions", self.versions_path)

    def load_all(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._migrate_searchlog()      # 老版本（searchlog.json）升级到 jsonl，必须在读日志之前
        self._load_sops()
        self._load_feedback()
        self._load_trash()
        self._load_versions()
        # 回收站：文件被别的电脑改过才重读，顺带清理超过 7 天的条目
        if self._changed("recycle", self.recycle.path):
            self.recycle.reload()
            try:
                self.recycle.purge_expired()
            except OSError:
                pass
            self._mark("recycle", self.recycle.path)

    # ---------- 搜索记录（JSONL 追加式：多机并发只追加不覆盖，写入 O(1)） ----------
    def _iter_searchlog_files(self) -> list[Path]:
        """[归档文件…, 活动文件]，按产生时间顺序排列。"""
        files = sorted(self.data_dir.glob("searchlog-*.jsonl"))
        if self.searchlog_path.exists():
            files.append(self.searchlog_path)
        return files

    LEGACY_SEARCHLOG_NAMES = ("searchlog.json", "search_log.json", "searchlogs.json")

    def _migrate_searchlog(self) -> None:
        """老版本的整份 JSON 数组（searchlog.json）→ 迁移为追加式 searchlog.jsonl。

        v1.8.1 之前这个方法定义了却**从未被调用**，所以从老版本升级上来时，
        旧日志一直躺在那儿、新界面读不到——这里补上调用，并且做了三件事：
          1. 认多个历史文件名（searchlog.json / search_log.json / searchlogs.json）；
          2. 既支持 JSON 数组、也支持 {"records": [...]} 和逐行 JSONL 三种内容；
          3. 按 id 去重后再追加，绝不重复；原文件改名 .bak 保留，不删用户数据。
        """
        for name in self.LEGACY_SEARCHLOG_NAMES:
            old = self.data_dir / name
            if not old.exists():
                continue
            try:
                text = old.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            records = self._parse_legacy_records(text)
            if records:
                try:
                    have = {r.id for r in self._read_jsonl_records(self.searchlog_path)}
                    with open(self.searchlog_path, "a", encoding="utf-8") as f:
                        for rec in records:
                            if rec.id in have:
                                continue
                            have.add(rec.id)
                            f.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
                except OSError:
                    continue      # 写不进去就别改名，下次再试，原文件保留
            try:
                old.rename(old.with_name(f"{name}.bak"))
            except OSError:
                pass

    @staticmethod
    def _parse_legacy_records(text: str) -> list["SearchLog"]:
        """把一个老日志文件的内容解析成 SearchLog 列表（三种格式都认）。"""
        text = (text or "").strip()
        if not text:
            return []
        raw: list = []
        try:
            obj = json.loads(text)
            if isinstance(obj, list):
                raw = obj
            elif isinstance(obj, dict):
                raw = (obj.get("records") or obj.get("items")
                       or obj.get("logs") or obj.get("list") or [])
        except json.JSONDecodeError:
            raw = []
            for ln in text.splitlines():
                ln = ln.strip().rstrip(",")
                if not ln:
                    continue
                try:
                    raw.append(json.loads(ln))
                except json.JSONDecodeError:
                    continue
        return [SearchLog.from_dict(d) for d in raw if isinstance(d, dict)]

    @staticmethod
    def _read_jsonl_records(path: Path) -> list["SearchLog"]:
        out: list["SearchLog"] = []
        if not path.exists():
            return out
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return out
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(SearchLog.from_dict(json.loads(ln)))
            except Exception:
                continue
        return out

    def append_search_log(self, query: str, found: bool) -> SearchLog:
        """追加一条搜索记录：单行写入、不读旧数据、多机并发互不覆盖。"""
        rec = SearchLog(query=query.strip(), found=found, time=now_str())
        self._append_log_record(rec)
        return rec

    def _append_log_record(self, rec: SearchLog) -> None:
        """搜索日志的唯一写入入口：永远只追加一行，从不改写已存在的行。"""
        self._rotate_searchlog_if_needed()
        line = json.dumps(rec.to_dict(), ensure_ascii=False)
        with open(self.searchlog_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    @staticmethod
    def _dedupe(records: list[SearchLog]) -> list[SearchLog]:
        """按 id 去重：后出现的行覆盖先出现的行，删除标记直接丢弃，保持旧→新顺序。

        日志只追加，因此"补截图""删除"都表现为同 id 的后续行；这里统一收敛，
        读取端就不会因为同一个 id 出现多次而重复显示/重复导出。
        """
        latest: dict[str, SearchLog] = {}
        for r in records:
            latest.pop(r.id, None)      # 重新插入到末尾，保证顺序跟随最新一次写入
            if not r.deleted:
                latest[r.id] = r
        return list(latest.values())

    def _rotate_searchlog_if_needed(self) -> None:
        """活动日志超限时归档改名（searchlog-<时间戳>.jsonl），新搜索写入新文件。

        同一秒内可能连续触发两次轮转（批量写入/慢盘），归档名必须保证唯一，
        否则第二次 os.replace 会覆盖掉前一个归档文件——历史记录会被静默丢掉。
        """
        try:
            if (self.searchlog_path.exists()
                    and self.searchlog_path.stat().st_size > self.SEARCHLOG_ROTATE_BYTES):
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                target = self.data_dir / f"searchlog-{ts}.jsonl"
                n = 1
                while target.exists():   # 同秒命名冲突：加序号，绝不覆盖已有归档
                    target = self.data_dir / f"searchlog-{ts}_{n}.jsonl"
                    n += 1
                os.replace(self.searchlog_path, target)
        except OSError:
            pass

    def read_search_logs(self, limit: int = 500) -> list[SearchLog]:
        """读取最近的记录（新→旧返回）。只解析日志尾部，记录总数再多也快。"""
        path = self.searchlog_path
        if not path.exists():
            return []
        try:
            data = path.read_bytes()
        except OSError:
            return []
        chunk = data[-self.SEARCHLOG_TAIL_BYTES:] if len(data) > self.SEARCHLOG_TAIL_BYTES else data
        lines = chunk.decode("utf-8", errors="replace").splitlines()
        if len(data) > self.SEARCHLOG_TAIL_BYTES and lines:
            lines = lines[1:]   # 丢弃可能被截断的首行
        recs: list[SearchLog] = []
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                recs.append(SearchLog.from_dict(json.loads(ln)))
            except Exception:
                continue
        recs = self._dedupe(recs)   # 旧→新（同 id 只留最后一次）
        recs.reverse()              # 新→旧
        return recs[:limit]

    def count_search_logs(self) -> int:
        """活动日志里的**有效记录数**（按 id 去重、不含删除标记）。

        解析整份活动文件（上限 5MB 自动归档），只在“清空记录”确认这类低频操作使用，
        所以准确优先于速度。
        """
        try:
            text = self.searchlog_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 0
        recs: list[SearchLog] = []
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                recs.append(SearchLog.from_dict(json.loads(ln)))
            except Exception:
                continue
        return len(self._dedupe(recs))

    def read_all_search_logs(self) -> list[SearchLog]:
        """全量读取（含归档文件），旧→新，按 id 去重。导出 Excel/CSV 时使用。"""
        out: list[SearchLog] = []
        for path in self._iter_searchlog_files():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for ln in text.splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(SearchLog.from_dict(json.loads(ln)))
                except Exception:
                    continue
        return self._dedupe(out)

    def _rewrite_searchlog(self, records: list[SearchLog]) -> None:
        """整份重写活动日志（仅“清空全部记录”这种全量操作使用）。

        注意：日常的补截图/删除请走 _append_log_record()，不要用它——
        整份重写会把已归档的历史行一并写回活动文件，导致导出时重复。
        """
        self._rotate_searchlog_if_needed()
        tmp = self.searchlog_path.with_name(self.searchlog_path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r.to_dict(), ensure_ascii=False) + "\n")
        os.replace(tmp, self.searchlog_path)

    def set_search_log_shot(self, log_id: str, src: Path) -> str:
        """把报错截图复制进数据目录，并给该条记录追加一行带 shot 的新版本。

        追加而不是整份重写：归档文件里的历史行不会被复制进活动日志，
        多台电脑同时补截图也不会互相覆盖。
        """
        rec = next((r for r in self.read_all_search_logs() if r.id == log_id), None)
        if rec is None:
            raise OSError(f"搜索记录不存在：{log_id}")
        shots_dir = self.data_dir / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        target = shots_dir / f"{log_id}{Path(src).suffix.lower() or '.png'}"
        shutil.copyfile(src, target)
        rel = f"shots/{target.name}"
        rec.shot = rel
        self._append_log_record(rec)
        return rel

    def search_log_shot_path(self, log_id: str | SearchLog):
        rec = log_id if isinstance(log_id, SearchLog) else None
        shot = rec.shot if rec is not None else ""
        if not shot:
            for r in self.read_all_search_logs():
                if r.id == log_id:
                    shot = r.shot
                    break
        if not shot:
            return None
        p = self.data_dir / shot
        return p if p.exists() else None

    def delete_search_log(self, log_id: str) -> bool:
        """删除单条记录：追加删除标记（不改写日志），并放进回收站保留 7 天。

        截图文件先不删——恢复时还要用；过期清理时才真正删掉。
        """
        rec = next((r for r in self.read_all_search_logs() if r.id == log_id), None)
        if rec is None:
            return False
        rec.deleted = True
        self._append_log_record(rec)
        self.recycle.add("searchlog", {**rec.to_dict(), "deleted": False})
        return True

    def restore_search_log(self, payload: dict) -> bool:
        """从回收站恢复一条搜索记录：再追加一行 deleted=False 覆盖删除标记。"""
        rec = SearchLog.from_dict({**payload, "deleted": False})
        rec.deleted = False
        self._append_log_record(rec)
        return True

    def clear_search_logs(self) -> None:
        """清空全部搜索记录（含归档）：整批放进回收站，7 天内还能恢复。

        截图文件同样保留到过期清理，避免"手一抖清空、截图也没了"。
        """
        recs = self.read_all_search_logs()
        if recs:
            self.recycle.add_many("searchlog",
                                  [{**r.to_dict(), "deleted": False} for r in recs])
        self._rewrite_searchlog([])
        for f in self.data_dir.glob("searchlog-*.jsonl"):
            try:
                f.unlink()
            except OSError:
                pass

    def reload(self) -> None:
        """从磁盘重读全部数据（多机共享时拉取其他电脑的最新内容）。"""
        self.load_all()

    def save_sops(self) -> None:
        save_json_atomic(self.sops_path, {"version": 1, "sops": [s.to_dict() for s in self.sops]})
        self._mark("sops", self.sops_path)

    def save_feedback(self) -> None:
        save_json_atomic(self.feedback_path,
                         {"version": 1, "records": [f.to_dict() for f in self.feedback]},
                         indent=None)   # 紧凑存储：记录多时体积/读写都减半以上
        self._mark("feedback", self.feedback_path)

    # ---------- SOP ----------
    def media_dir(self, sop_id: str) -> Path:
        return self.media_root / sop_id

    def page_path(self, sop: Sop, index: int) -> Path:
        return self.media_dir(sop.id) / sop.pages[index]

    def get_sop(self, sop_id: str) -> Sop | None:
        for s in self.sops:
            if s.id == sop_id:
                return s
        return None

    def add_sop(self, sop: Sop) -> None:
        self._load_sops(force=True)   # 先取最新，避免覆盖他机新增
        self.sops.append(sop)
        self.save_sops()

    def upsert_sop(self, sop: Sop) -> None:
        """按 id 更新或插入。强制读盘取最新列表再做替换，保留其他电脑新增的 SOP，
        避免多机维护时互相覆盖（合并路径不依赖时间戳缓存）。
        保存成功后自动记录一条版本快照（内容与上一版本相同则跳过）。"""
        self._load_sops(force=True)
        for i, s in enumerate(self.sops):
            if s.id == sop.id:
                self.sops[i] = sop
                break
        else:
            self.sops.append(sop)
        self.save_sops()
        try:
            self._snapshot_version(sop)
        except OSError:
            pass   # 版本快照失败不影响保存本身

    def update_sop(self) -> None:
        self.save_sops()

    def delete_sop(self, sop_id: str) -> bool:
        """删除进回收站（页面文件移入 Data/trash/），可恢复。返回是否成功。"""
        self._load_sops(force=True)
        sop = self.get_sop(sop_id)
        if sop is None:
            return False
        self._load_trash(force=True)
        self.trash.append(TrashEntry(sop=Sop.from_dict(sop.to_dict()),
                                     deleted_at=now_str()))
        self.sops = [s for s in self.sops if s.id != sop_id]
        self.save_sops()
        mdir = self.media_dir(sop_id)
        if mdir.exists():
            tdir = self.trash_item_dir(sop_id)
            tdir.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(tdir, ignore_errors=True)
            shutil.move(str(mdir), str(tdir))
        self.save_trash()
        return True

    def restore_sop(self, sop_id: str) -> Sop | None:
        """从回收站恢复 SOP（页面文件移回，并生成一条新的版本快照）。"""
        self._load_trash(force=True)
        entry = next((e for e in self.trash if e.sop.id == sop_id), None)
        if entry is None:
            return None
        tdir = self.trash_item_dir(sop_id)
        mdir = self.media_dir(sop_id)
        if tdir.exists():
            mdir.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(mdir, ignore_errors=True)
            shutil.move(str(tdir), str(mdir))
        self.trash = [e for e in self.trash if e.sop.id != sop_id]
        self.save_trash()
        self.upsert_sop(entry.sop)   # 重新入库并生成版本记录
        return entry.sop

    def purge_sop(self, sop_id: str) -> None:
        """彻底删除回收站中的 SOP（页面文件与版本记录一并清除，不可恢复）。"""
        self._load_trash(force=True)
        self.trash = [e for e in self.trash if e.sop.id != sop_id]
        self.save_trash()
        shutil.rmtree(self.trash_item_dir(sop_id), ignore_errors=True)
        shutil.rmtree(self.versions_dir(sop_id), ignore_errors=True)
        self.versions.pop(sop_id, None)
        self.save_versions()

    def empty_trash(self) -> None:
        """清空回收站（全部彻底删除，不可恢复）。"""
        self._load_trash(force=True)
        entries = self.trash
        self.trash = []
        self.save_trash()
        for e in entries:
            shutil.rmtree(self.trash_item_dir(e.sop.id), ignore_errors=True)
            shutil.rmtree(self.versions_dir(e.sop.id), ignore_errors=True)
            self.versions.pop(e.sop.id, None)
        self.save_versions()

    # ---------- 回收站 / 版本 ----------
    def trash_item_dir(self, sop_id: str) -> Path:
        return self.data_dir / "trash" / sop_id

    def versions_dir(self, sop_id: str) -> Path:
        return self.data_dir / "versions" / sop_id

    def version_dir(self, sop_id: str, version_id: str) -> Path:
        return self.versions_dir(sop_id) / version_id

    def save_trash(self) -> None:
        save_json_atomic(self.trash_path,
                         {"version": 1, "records": [e.to_dict() for e in self.trash]},
                         indent=None)
        self._mark("trash", self.trash_path)

    def save_versions(self) -> None:
        records = [v.to_dict() for vs in self.versions.values() for v in vs]
        save_json_atomic(self.versions_path, {"version": 1, "records": records},
                         indent=None)
        self._mark("versions", self.versions_path)

    def get_trash(self) -> list[TrashEntry]:
        """回收站条目，按删除时间新→旧。"""
        return sorted(self.trash, key=lambda e: e.deleted_at, reverse=True)

    def get_versions(self, sop_id: str) -> list[SopVersion]:
        """某 SOP 的版本列表，按时间新→旧。"""
        return list(reversed(self.versions.get(sop_id, [])))

    @staticmethod
    def _content_fingerprint(name: str, alarm_codes: list, solution: str, pages: list) -> tuple:
        return (name.casefold(), tuple(c.casefold() for c in alarm_codes),
                solution, tuple(pages))

    def _snapshot_version(self, sop: Sop) -> None:
        """把当前状态记录为一个版本快照（内容与最新版本相同则跳过；超上限裁剪最旧的）。"""
        self._load_versions(force=True)   # 多机合并：先取最新版本索引
        fp = self._content_fingerprint(sop.name, sop.alarm_codes, sop.solution, sop.pages)
        history = self.versions.get(sop.id, [])
        if history:
            last = history[-1]
            if self._content_fingerprint(last.name, last.alarm_codes,
                                         last.solution, last.pages) == fp:
                return   # 内容未变化，不重复记录
        ver = SopVersion(id=new_id(), sop_id=sop.id, saved_at=now_str(),
                         name=sop.name, alarm_codes=list(sop.alarm_codes),
                         solution=sop.solution, pages=list(sop.pages))
        vdir = self.version_dir(sop.id, ver.id)
        vdir.mkdir(parents=True, exist_ok=True)
        mdir = self.media_dir(sop.id)
        for name in sop.pages:
            src = mdir / name
            if src.exists():
                shutil.copyfile(src, vdir / name)
        history = history + [ver]
        if len(history) > self.MAX_VERSIONS:
            for old in history[:-self.MAX_VERSIONS]:
                shutil.rmtree(self.version_dir(sop.id, old.id), ignore_errors=True)
            history = history[-self.MAX_VERSIONS:]
        self.versions[sop.id] = history
        self.save_versions()

    def rollback_to_version(self, sop_id: str, version_id: str) -> Sop | None:
        """把 SOP 回滚到指定版本：恢复名称/代码/解决方式与页面图片，
        并将回滚后的状态记录为一个新版本。返回更新后的 SOP。"""
        self._load_versions(force=True)
        self._load_sops(force=True)
        cur = self.get_sop(sop_id)
        ver = next((v for v in self.versions.get(sop_id, []) if v.id == version_id), None)
        if cur is None or ver is None:
            return None
        vdir = self.version_dir(sop_id, ver.id)
        if not vdir.exists():
            return None
        mdir = self.media_dir(sop_id)
        mdir.mkdir(parents=True, exist_ok=True)
        for old in mdir.iterdir():
            if old.is_file() and re.fullmatch(r"\d{4}\..+", old.name):
                old.unlink()
        for f in vdir.iterdir():
            if f.is_file():
                shutil.copyfile(f, mdir / f.name)
        cur.name = ver.name
        cur.alarm_codes = list(ver.alarm_codes)
        cur.solution = ver.solution
        cur.pages = list(ver.pages)
        cur.updated_at = now_str()
        self.upsert_sop(cur)   # 回滚本身也生成一条版本记录
        return cur

    # ---------- 反馈 ----------
    def feedback_shots_dir(self, fb_id: str) -> Path:
        return self.data_dir / "feedback_shots" / fb_id

    def add_feedback(self, query: str, remark: str = "",
                     shot_sources: list[Path] | None = None) -> Feedback:
        """先读盘合并再追加：多台电脑同时提交反馈时互相保留。
        shot_sources 为待附带的截图文件，会被复制进 Data/feedback_shots/<id>/。"""
        self._load_feedback(force=True)
        fb = Feedback(query=query.strip(), remark=remark.strip(), status=STATUS_PENDING,
                      created_at=now_str())
        if shot_sources:
            fb.shots = self._store_feedback_shots(fb.id, shot_sources)
        self.feedback.append(fb)
        self.save_feedback()
        return fb

    def _store_feedback_shots(self, fb_id: str, sources: list[Path]) -> list[str]:
        """把反馈截图复制进数据目录，返回相对 data_dir 的路径列表。"""
        folder = self.feedback_shots_dir(fb_id)
        folder.mkdir(parents=True, exist_ok=True)
        rels: list[str] = []
        for i, src in enumerate(sources, 1):
            ext = Path(src).suffix.lower() or ".png"
            dst = folder / f"shot_{i:02d}{ext}"
            if Path(src).resolve() != dst.resolve():
                shutil.copyfile(src, dst)
            rels.append(f"feedback_shots/{fb_id}/{dst.name}")
        return rels

    def feedback_shot_paths(self, fb: Feedback) -> list[Path]:
        """反馈附件的实际文件路径（不存在/已移动的自动跳过）。"""
        return [p for p in (self.data_dir / rel for rel in fb.shots) if p.exists()]

    def get_feedback(self, fb_id: str) -> Feedback | None:
        for f in self.feedback:
            if f.id == fb_id:
                return f
        return None

    def set_feedback_status(self, fb_id: str, resolved: bool) -> None:
        self._load_feedback(force=True)   # 以共享盘最新状态为基准，保留其他电脑的新反馈
        fb = self.get_feedback(fb_id)
        if fb:
            fb.status = STATUS_RESOLVED if resolved else STATUS_PENDING
            fb.resolved_at = now_str() if resolved else ""
            self.save_feedback()

    def set_feedback_remark(self, fb_id: str, remark: str) -> None:
        self._load_feedback(force=True)
        fb = self.get_feedback(fb_id)
        if fb is not None:
            fb.remark = remark.strip()
            self.save_feedback()

    def delete_feedback(self, fb_id: str) -> bool:
        """删除反馈记录 → 先放进回收站（保留 7 天可恢复），图片暂不删。"""
        self._load_feedback(force=True)
        fb = self.get_feedback(fb_id)
        if fb is None:
            return False
        self.feedback = [f for f in self.feedback if f.id != fb_id]
        self.save_feedback()
        self.recycle.add("feedback", fb.to_dict())
        return True

    def restore_feedback(self, payload: dict) -> bool:
        """从回收站恢复一条反馈（原 id / 状态 / 截图路径全部保留）。"""
        self._load_feedback(force=True)
        fb = Feedback.from_dict(payload)
        if any(f.id == fb.id for f in self.feedback):
            return False
        self.feedback.append(fb)
        self.save_feedback()
        return True

    # ---------- 回收站（反馈记录 / 搜索记录，保留 7 天） ----------
    def recycle_entries(self) -> list[dict]:
        self.recycle.reload()      # 共享部署：先拉取别的电脑刚删的记录
        return self.recycle.entries()

    def recycle_count(self) -> int:
        return len(self.recycle_entries())

    def restore_recycle(self, kind: str, rec_id: str) -> bool:
        """从回收站恢复一条记录（feedback / searchlog）。"""
        item = self.recycle.take(kind, rec_id)
        if item is None:
            return False
        payload = item.get("payload") or {}
        if kind == "feedback":
            ok = self.restore_feedback(payload)
        elif kind == "searchlog":
            ok = self.restore_search_log(payload)
        else:
            ok = False
        if ok:
            self.recycle.reload()
            return True
        # 恢复失败（例如记录已存在）：把条目放回去，别丢
        self.recycle.add(kind, payload)
        return False

    def purge_recycle_item(self, kind: str, rec_id: str) -> bool:
        return self.recycle.remove(kind, rec_id)

    def clear_recycle(self) -> int:
        return self.recycle.clear()


