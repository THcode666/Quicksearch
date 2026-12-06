"""搜索记录页：自动记录每次搜索（日期、时间、所搜报警代码、是否找到SOP、报错截图）。

- 已搜到 → 绿色"已搜到"；缺少 SOP → 橙红"⚠ 缺少对应SOP"，工程师据此补 SOP
- 产线人员提交的机台报错截图显示为"📎 有截图"，双击行或点"查看截图"放大查看、可另存
- 存储为追加式日志（多机并发安全）；**页面只显示最近 10 条**——
  行数恒定，记录攒到几万条也不会拖慢界面
- 历史记录按月自动归档到「数据目录\\历史记录\\搜索记录_YYYY-MM.csv」（Excel 直开），
  归档在后台线程跑，不阻塞界面；详细规则见 app/archive.py 顶部说明
"""
from __future__ import annotations

import csv
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from app import archive
from app.store import Store
from .common import FlashLabel, confirm, info, warn
from .shot_dialog import ShotViewDialog

COLS = ["日期", "时间", "所搜报警代码", "结果", "截图"]
SHOW_ROWS = 10       # 界面只显示最近 10 条（历史走归档，界面不再随记录变多而变慢）
SOURCE_READ = 2000   # 筛选/统计时最多回看的条数（只看日志尾部，毫秒级）


class _ArchiveSignals(QObject):
    done = Signal(object)     # ArchiveReport（跨线程回主线程用信号，Qt 自动排队）


class _ArchiveTask(QRunnable):
    """后台跑归档：全量扫描只在换月后发生一次，量再大也不卡界面。"""

    def __init__(self, store: Store, signals: _ArchiveSignals, force: bool = False):
        super().__init__()
        self.store = store
        self.signals = signals
        self.force = force

    def run(self) -> None:                      # 在 QThreadPool 的工作线程里执行
        try:
            rep = archive.run_archive(self.store, force=self.force)
        except Exception as e:                  # 归档绝不能把界面带崩
            rep = archive.ArchiveReport(ran=True, error=f"归档异常：{e}")
        self.signals.done.emit(rep)



class SearchLogPage(QWidget):
    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self._shown: list = []      # 当前表格里显示的记录（按行取用，避免反复读盘）
        self._archive_running = False
        self._last_report: archive.ArchiveReport | None = None
        self._archive_signals = _ArchiveSignals()
        self._archive_signals.done.connect(self._on_archive_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("搜索记录")
        title.setObjectName("CardTitle")
        head.addWidget(title)
        tip = QLabel("（自动记录每一次搜索；界面只显示最近 10 条，更早的按月归档到「历史记录」文件夹）")
        tip.setObjectName("Muted")
        head.addWidget(tip)
        head.addStretch(1)
        self.flash = FlashLabel()
        head.addWidget(self.flash)
        root.addLayout(head)

        bar = QHBoxLayout()
        self.export_btn = QPushButton("📥 导出全部历史…")
        self.export_btn.setToolTip("把全部搜索记录（含归档）导出为 Excel 可直接打开的 CSV，"
                                   "方便车间统计与归档")
        self.shot_btn = QPushButton("🖼 查看截图")
        self.shot_btn.setToolTip("查看该记录提交的机台报错截图")
        self.del_btn = QPushButton("🗑 删除选中")
        self.del_btn.setObjectName("Danger")
        self.clear_btn = QPushButton("清空记录")
        self.clear_btn.setObjectName("Danger")
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("筛选所搜内容…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumWidth(150)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Muted")
        self.status_filter = QComboBox()
        self.status_filter.addItems(["全部", "仅缺少SOP", "有截图"])
        self.refresh_btn = QPushButton("⟳ 刷新")
        self.refresh_btn.setToolTip("多机共享时，查看其他电脑产生的搜索记录")
        bar.addWidget(self.export_btn)
        bar.addWidget(self.shot_btn)
        bar.addWidget(self.del_btn)
        bar.addWidget(self.clear_btn)
        bar.addStretch(1)
        bar.addWidget(self.filter_edit)
        bar.addWidget(QLabel("筛选："))
        bar.addWidget(self.status_filter)
        bar.addWidget(self.refresh_btn)
        root.addLayout(bar)

        meta_row = QHBoxLayout()
        meta_row.addWidget(self.count_label)
        meta_row.addStretch(1)
        self.archive_label = QLabel("")
        self.archive_label.setObjectName("Muted")
        self.recycle_btn = QPushButton("♻ 回收站")
        self.recycle_btn.setToolTip("查看被删除的搜索记录 / 反馈记录（保留 7 天，可恢复）")
        self.recycle_btn.clicked.connect(self._open_recycle)
        self.open_dir_btn = QPushButton("📂 历史文件夹")
        self.open_dir_btn.setToolTip("打开数据目录下的「历史记录」文件夹：\n"
                                     "每月一个 CSV（搜索记录_YYYY-MM.csv），Excel 双击即开")
        self.open_dir_btn.clicked.connect(self._open_archive_dir)
        meta_row.addWidget(self.archive_label)
        meta_row.addWidget(self.recycle_btn)
        meta_row.addWidget(self.open_dir_btn)
        root.addLayout(meta_row)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.itemDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._set_buttons_enabled)
        root.addWidget(self.table, 1)

        self.empty_label = QLabel("暂无搜索记录。产线人员在首页点击“搜索”后会自动记录在这里。")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        root.addWidget(self.empty_label)

        self.shot_btn.clicked.connect(self._view_shot)
        self.del_btn.clicked.connect(self._delete_selected)
        self.clear_btn.clicked.connect(self._clear_all)
        self.export_btn.clicked.connect(self._export_csv)
        self.refresh_btn.clicked.connect(self.refresh)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        self.filter_edit.textChanged.connect(self.refresh)
        self._set_buttons_enabled()

    # ---------- 按月归档（后台线程） ----------
    def start_archive(self, force: bool = False) -> None:
        """触发一次月度归档。已在本月跑过时只是一次小 JSON 读，几乎无开销。

        自测/无界面场景下可通过 app.archive.AUTORUN=False 关掉自动触发。
        """
        if not archive.AUTORUN or self._archive_running:
            return
        self._archive_running = True
        task = _ArchiveTask(self.store, self._archive_signals, force=force)
        QThreadPool.globalInstance().start(task)

    def _on_archive_done(self, rep: archive.ArchiveReport) -> None:
        self._archive_running = False
        self._last_report = rep
        text = self._archive_text(rep)
        if text:
            self.archive_label.setText(text)
            self.archive_label.setToolTip(self._archive_tooltip(rep))
            self.archive_label.setProperty("warn", bool(rep.error or rep.pending))
            self.archive_label.style().unpolish(self.archive_label)
            self.archive_label.style().polish(self.archive_label)
        if rep.written or rep.pending or rep.human_modified:
            # 归档可能刚生成了新文件，把页内统计也顺手刷新（不动筛选条件）
            self.refresh()

    @staticmethod
    def _archive_text(rep: archive.ArchiveReport) -> str:
        """一行短文案（详细内容放 tooltip，不挤占表格宽度）。"""
        if rep.error:
            return "⚠ 归档失败"
        bits: list[str] = []
        if rep.pending:
            bits.append(f"⏳ {len(rep.pending)} 个待补")
        if rep.human_modified:
            bits.append("✋ 未覆盖改动")
        if bits:
            return "；".join(bits)
        if not rep.archived:
            return ""
        months = rep.archived
        if len(months) == 1:
            return f"📁 已归档 {months[0]}"
        return f"📁 已归档至 {months[-1]}（{len(months)} 个月）"

    @staticmethod
    def _archive_tooltip(rep: archive.ArchiveReport) -> str:
        lines = ["历史记录按月归档为 Excel 可直接打开的 CSV："]
        lines += [f"  · {n}" for n in rep.written[:8]] or ["  （本次没有新文件）"]
        if rep.archived:
            lines.append(f"已归档月份：{rep.archived[0]} ~ {rep.archived[-1]}"
                         f"（共 {len(rep.archived)} 个月）")
        if rep.pending:
            lines.append("以下月份的文件正被 Excel 打开，已另存待补副本，关掉 Excel 后自动补写：")
            lines += [f"  · {n}" for n in rep.pending]
        if rep.human_modified:
            lines.append("以下文件被人工修改过，软件不会覆盖；新增记录另存为“补充”CSV：")
            lines += [f"  · {n}" for n in rep.human_modified]
        if rep.error:
            lines.append(f"错误：{rep.error}")
        return "\n".join(lines)

    def _open_archive_dir(self) -> None:
        d = archive.archive_dir_of(self.store)
        try:
            d.mkdir(parents=True, exist_ok=True)
            os.startfile(str(d))
        except OSError as e:
            warn(self, "打开失败", f"无法打开文件夹：\n{d}\n{e}")

    # ---------- 展示 ----------
    def set_store(self, store: Store) -> None:
        self.store = store
        self._last_report = None
        self.archive_label.setText("")
        self.refresh()

    def refresh(self) -> None:
        mode = self.status_filter.currentIndex()   # 0全部 1仅缺少SOP 2有截图
        # 只读取日志尾部（最近 SOURCE_READ 条，新→旧）：记录总量再多也毫秒级
        rows = self.store.read_search_logs(limit=SOURCE_READ)
        window = len(rows)
        text = self.filter_edit.text().strip().casefold()
        if text:
            rows = [r for r in rows if text in r.query.casefold()]
        if mode == 1:
            rows = [r for r in rows if not r.found]
        elif mode == 2:
            rows = [r for r in rows if r.shot]

        shown = rows[:SHOW_ROWS]
        self._shown = shown

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(shown))
            for row, r in enumerate(shown):
                date, _, time_part = r.time.partition(" ")
                items = [
                    QTableWidgetItem(date),
                    QTableWidgetItem(time_part),
                    QTableWidgetItem(r.query),
                    QTableWidgetItem("已搜到" if r.found else "⚠ 缺少对应SOP"),
                    QTableWidgetItem("📎 有截图" if r.shot else "—"),
                ]
                items[0].setData(Qt.UserRole, r.id)
                for col, it in enumerate(items):
                    if col != 2:
                        it.setTextAlignment(Qt.AlignCenter)
                    self.table.setItem(row, col, it)
                if r.found:
                    items[3].setForeground(QColor("#1e7f4f"))
                else:
                    items[3].setForeground(QColor("#d13438"))
                    f = items[3].font()
                    f.setBold(True)
                    items[3].setFont(f)
                if r.shot:
                    items[4].setForeground(QColor("#2f6fed"))
        finally:
            self.table.setUpdatesEnabled(True)

        missing = sum(1 for r in rows if not r.found)
        if window > SHOW_ROWS or len(rows) > SHOW_ROWS:
            label = f"显示最近 {len(shown)}/{window} 条 · 缺少SOP {missing} 条"
        else:
            label = f"共 {len(shown)} 条 · 缺少SOP {missing} 条"
        self.count_label.setText(label)
        self.empty_label.setVisible(len(shown) == 0)
        self._set_buttons_enabled()

    def _export_csv(self) -> None:
        """把全部搜索记录（含归档）导出为 Excel 可直接打开的 CSV。"""
        recs = self.store.read_all_search_logs()
        if not recs:
            info(self, "提示", "还没有任何搜索记录可导出。")
            return
        default_name = f"搜索记录导出_{datetime.now():%Y%m%d_%H%M%S}.csv"
        desktop = Path.home() / "Desktop"
        start_dir = str(desktop / default_name) if desktop.exists() else default_name
        path, _ = QFileDialog.getSaveFileName(
            self, "导出全部搜索记录（Excel 可直接打开）", start_dir,
            "CSV 文件 (*.csv);;所有文件 (*.*)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["日期", "时间", "所搜报警代码", "结果", "报错截图"])
                for r in recs:   # 旧→新，便于按时间阅读
                    d, _, t = r.time.partition(" ")
                    w.writerow([d, t, r.query,
                                "已搜到" if r.found else "缺少对应SOP",
                                "有截图" if r.shot else "无"])
        except OSError as e:
            warn(self, "导出失败",
                 f"写入失败：{e}\n\n若目标文件正被 Excel 打开，请先关闭它，"
                 "或另选一个保存位置。")
            return
        missing = sum(1 for r in recs if not r.found)
        info(self, "导出完成",
             f"已导出 {len(recs)} 条搜索记录（其中缺少SOP {missing} 条）到：\n{path}\n\n"
             "用 Excel/WPS 打开即可查看与统计（含归档文件中的全部历史记录）。")

    # ---------- 操作 ----------
    def _selected_record(self):
        """从当前显示的 10 条里取选中行对应的记录（不重新读盘）。"""
        sel = self.table.selectionModel()
        rows = sel.selectedRows() if sel else []
        if not rows:
            return None
        idx = rows[0].row()
        return self._shown[idx] if 0 <= idx < len(self._shown) else None

    def _set_buttons_enabled(self) -> None:
        rec = self._selected_record()
        self.del_btn.setEnabled(rec is not None)
        self.shot_btn.setEnabled(bool(rec and rec.shot))

    def _view_shot(self) -> None:
        rec = self._selected_record()
        if not rec or not rec.shot:
            return
        path = self.store.search_log_shot_path(rec)
        if path is None:
            warn(self, "提示", "截图文件不存在（可能已被移动或删除）。")
            return
        ShotViewDialog(rec.query, [path], parent=self).exec()

    def _on_double_click(self, item) -> None:
        rec = self._selected_record()
        if rec and rec.shot:
            self._view_shot()
        elif rec:
            info(self, "提示", "该记录没有提交截图。")

    def _open_recycle(self) -> None:
        from .recycle_dialog import RecycleDialog
        dlg = RecycleDialog(self.store, parent=self, on_changed=self.refresh)
        dlg.exec()
        self.refresh()

    def _delete_selected(self) -> None:
        rec = self._selected_record()
        if rec is None:
            return
        if not confirm(self, "删除记录",
                       f"确定删除这条搜索记录吗？\n\n「{rec.time}  {rec.query}」\n\n"
                       "删除后会移入「♻ 回收站」，保留 7 天，期间可随时恢复（截图一并保留）。"):
            return
        if self.store.delete_search_log(rec.id):
            self.refresh()
            self.flash.flash("✔ 已移入回收站，7 天内可恢复。")
        else:
            self.refresh()
            self.flash.flash("该记录已不存在，已刷新。")

    def _clear_all(self) -> None:
        total = self.store.count_search_logs()
        if not total:
            return
        if confirm(self, "清空搜索记录",
                   f"确定清空全部 {total} 条搜索记录吗？\n\n"
                   "记录与截图会先放进「♻ 回收站」保留 7 天，期间可恢复；"
                   "超过 7 天自动彻底删除。\n（建议先“导出全部历史”留一份）"):
            self.store.clear_search_logs()
            self.refresh()
            self.flash.flash(f"✔ 已清空 {total} 条，回收站保留 7 天。")
