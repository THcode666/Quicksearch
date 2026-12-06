"""回收站对话框：反馈记录 / 搜索记录删除后保留 7 天，可恢复，到期自动清理。

两个入口（反馈记录页、搜索记录页）共用同一个窗口，避免两套逻辑。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                               QHeaderView, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from app.recycle import RETENTION_DAYS
from app.store import Store
from .common import confirm, info

COLS = ["类型", "内容", "删除时间", "剩余", "到期时间"]


class RecycleDialog(QDialog):
    def __init__(self, store: Store, parent=None, on_changed=None):
        super().__init__(parent)
        self.store = store
        self.on_changed = on_changed
        self._entries: list[dict] = []
        self.setWindowTitle("回收站")
        self.setMinimumSize(760, 480)
        self.resize(900, 560)

        root = QVBoxLayout(self)
        tip = QLabel(f"删除的反馈记录与搜索记录会在这里保留 {RETENTION_DAYS} 天，"
                     f"期间可随时恢复；超过 {RETENTION_DAYS} 天自动彻底删除（含截图）。")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        root.addWidget(tip)

        bar = QHBoxLayout()
        self.restore_btn = QPushButton("↩ 恢复选中")
        self.restore_btn.setObjectName("Primary")
        self.purge_btn = QPushButton("🗑 彻底删除")
        self.purge_btn.setObjectName("Danger")
        self.clear_btn = QPushButton("清空回收站")
        self.clear_btn.setObjectName("Danger")
        self.kind_filter = QComboBox()
        self.kind_filter.addItems(["全部", "反馈记录", "搜索记录"])
        self.refresh_btn = QPushButton("⟳ 刷新")
        bar.addWidget(self.restore_btn)
        bar.addWidget(self.purge_btn)
        bar.addWidget(self.clear_btn)
        bar.addStretch(1)
        bar.addWidget(QLabel("类型："))
        bar.addWidget(self.kind_filter)
        bar.addWidget(self.refresh_btn)
        root.addLayout(bar)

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
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._set_enabled)
        self.table.itemDoubleClicked.connect(lambda _i: self._restore())
        root.addWidget(self.table, 1)

        self.empty_label = QLabel("回收站是空的。删除反馈记录或搜索记录后，会在这里保留 7 天。")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        root.addWidget(self.empty_label)

        bb = QDialogButtonBox()
        bb.addButton("关闭", QDialogButtonBox.RejectRole).clicked.connect(self.accept)
        root.addWidget(bb)

        self.restore_btn.clicked.connect(self._restore)
        self.purge_btn.clicked.connect(self._purge_one)
        self.clear_btn.clicked.connect(self._clear)
        self.refresh_btn.clicked.connect(self.refresh)
        self.kind_filter.currentIndexChanged.connect(self.refresh)
        self.refresh()

    # ---------- 展示 ----------
    def refresh(self) -> None:
        entries = self.store.recycle_entries()
        kind = ["", "feedback", "searchlog"][self.kind_filter.currentIndex()]
        if kind:
            entries = [e for e in entries if e.get("kind") == kind]
        self._entries = entries
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(entries))
            for row, e in enumerate(entries):
                items = [
                    QTableWidgetItem(e.get("kind_text", "")),
                    QTableWidgetItem(e.get("title", "")),
                    QTableWidgetItem(e.get("deleted_at", "")),
                    QTableWidgetItem(f"{e.get('days_left', 0)} 天"),
                    QTableWidgetItem(e.get("expire_at", "")),
                ]
                items[0].setData(Qt.UserRole, (e.get("kind"), e.get("id")))
                for col, it in enumerate(items):
                    if col != 1:
                        it.setTextAlignment(Qt.AlignCenter)
                    self.table.setItem(row, col, it)
                items[0].setForeground(QColor("#2f6fed" if e.get("kind") == "feedback"
                                              else "#68758a"))
                if int(e.get("days_left", 0)) <= 1:
                    items[3].setForeground(QColor("#d13438"))
        finally:
            self.table.setUpdatesEnabled(True)
        self.empty_label.setVisible(not entries)
        self._set_enabled()

    def _selected(self) -> dict | None:
        sel = self.table.selectionModel()
        rows = sel.selectedRows() if sel else []
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        key = it.data(Qt.UserRole) if it else None
        if not key:
            return None
        kind, rec_id = key
        return next((e for e in self._entries
                     if e.get("kind") == kind and e.get("id") == rec_id), None)

    def _set_enabled(self) -> None:
        has = self._selected() is not None
        self.restore_btn.setEnabled(has)
        self.purge_btn.setEnabled(has)
        self.clear_btn.setEnabled(bool(self._entries))

    # ---------- 操作 ----------
    def _restore(self) -> None:
        e = self._selected()
        if e is None:
            return
        if self.store.restore_recycle(e["kind"], e["id"]):
            self.refresh()
            if self.on_changed:
                self.on_changed()
        else:
            info(self, "无法恢复", "该记录已存在于原列表中（可能已恢复过），已刷新回收站。")
            self.refresh()

    def _purge_one(self) -> None:
        e = self._selected()
        if e is None:
            return
        if not confirm(self, "彻底删除",
                       f"彻底删除这条{e['kind_text']}吗？\n\n「{e['title']}」\n\n"
                       "删除后不可恢复，附带的截图也会一并删除。"):
            return
        self.store.purge_recycle_item(e["kind"], e["id"])
        self.refresh()
        if self.on_changed:
            self.on_changed()

    def _clear(self) -> None:
        total = self.store.recycle.count()
        if not total:
            return
        if not confirm(self, "清空回收站",
                       f"彻底删除回收站里的 {total} 条记录吗？\n\n"
                       "删除后不可恢复，附带的截图也会一并删除。"):
            return
        self.store.clear_recycle()
        self.refresh()
        if self.on_changed:
            self.on_changed()
