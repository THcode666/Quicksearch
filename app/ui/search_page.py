"""首页：快速查找。

- 输入报警代码/关键词，点“🔍 搜索”（或回车）执行搜索：
  唯一命中直接打开；多个命中弹结果列表选择；
  未找到 → 提示“此报错暂无对应SOP”，并弹出与“⚠ 反馈报错”一致的反馈窗
  （报警内容预填、可粘贴截图 / 选图 / 抓取机台截图），提交后自动写入反馈记录，
  首张截图同时挂到该条搜索记录上，工程师在“搜索记录”“反馈记录”里都能看到。
- 输入时按库里的 SOP 名称/报警代码给出联想下拉（↑/↓ 选择、回车打开、Esc 收起）。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, QStringListModel, Qt, Signal
from PySide6.QtWidgets import (QCompleter, QDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout, QWidget)

from app import search
from app.config import Config
from app.store import Store
from .common import FlashLabel, elide
from .feedback_dialog import FeedbackDialog


class SearchPage(QWidget):
    open_sop = Signal(str)   # 携带 sop_id

    def __init__(self, store: Store, cfg: Config | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.cfg = cfg or Config()
        self._results: list = []

        root = QVBoxLayout(self)
        root.setContentsMargins(48, 40, 48, 32)

        # 顶部标题
        title = QLabel("SOP 快速查找")
        title.setObjectName("Title")
        title.setAlignment(Qt.AlignHCenter)
        sub = QLabel("输入机台报警代码或故障关键词，点击“搜索”，如：E4303、4303、module not found")
        sub.setObjectName("Subtitle")
        sub.setAlignment(Qt.AlignHCenter)

        # 搜索框 + 搜索按钮
        row = QHBoxLayout()
        row.setSpacing(10)
        self.input = QLineEdit()
        self.input.setObjectName("SearchInput")
        self.input.setPlaceholderText("在此输入报警代码 / 故障描述…")
        self.input.setClearButtonEnabled(True)
        self.input.returnPressed.connect(self._do_search)
        self.search_btn = QPushButton("🔍 搜 索")
        self.search_btn.setObjectName("SearchButton")
        self.search_btn.setCursor(Qt.PointingHandCursor)
        self.search_btn.clicked.connect(self._do_search)
        row.addWidget(self.input, 1)
        row.addWidget(self.search_btn)

        # 联想下拉：输入 4303 也能匹配到 E4303（包含匹配）
        self._completer_model = QStringListModel(self)
        self.completer = QCompleter(self._completer_model, self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setMaxVisibleItems(12)
        self.completer.activated.connect(self._on_completion_activated)
        self.input.setCompleter(self.completer)

        # 结果区
        self.count_label = QLabel("")
        self.count_label.setObjectName("Muted")
        self.count_label.setVisible(False)
        self.result_list = QListWidget()
        self.result_list.setObjectName("ResultList")
        self.result_list.itemClicked.connect(self._item_clicked)
        self.result_list.setVisible(False)
        self.result_list.setMaximumHeight(400)
        self.notfound_hint = QLabel("")
        self.notfound_hint.setObjectName("NotFoundHint")
        self.notfound_hint.setAlignment(Qt.AlignHCenter)
        self.notfound_hint.setWordWrap(True)
        self.notfound_hint.setVisible(False)

        # 底部操作
        bottom = QHBoxLayout()
        self.feedback_btn = QPushButton("⚠ 反馈报错（找不到SOP时点这里，可写备注、贴截图）")
        self.feedback_btn.setObjectName("Warn")
        self.feedback_btn.clicked.connect(self._submit_feedback)
        self.flash = FlashLabel()
        bottom.addWidget(self.feedback_btn)
        bottom.addWidget(self.flash)
        bottom.addStretch(1)

        root.addWidget(title)
        root.addWidget(sub)
        root.addSpacing(18)
        root.addLayout(row)
        root.addSpacing(10)
        root.addWidget(self.count_label)
        root.addWidget(self.result_list)
        root.addWidget(self.notfound_hint)
        root.addSpacing(8)
        root.addStretch(1)
        root.addLayout(bottom)

        self._rebuild_completions()

    # ---------- 对外 ----------
    def refresh(self) -> None:
        """回到首页时只聚焦输入框，保留上次结果，不重复搜索/记录。"""
        self._rebuild_completions()
        self.input.setFocus()

    def set_store(self, store: Store) -> None:
        self.store = store
        self._rebuild_completions()

    def set_cfg(self, cfg: Config) -> None:
        self.cfg = cfg

    def _shot_dir(self) -> Path | None:
        """工程师配置的机台截图目录（未配置返回 None）。"""
        text = str(self.cfg.data.get("machine_shot_dir") or "").strip()
        return Path(text) if text else None

    def _rebuild_completions(self) -> None:
        """联想词来自报警代码与 SOP 名称：代码在前（输入时最常用），名称在后。"""
        code_items: list[str] = []
        name_items: list[str] = []
        seen: set[str] = set()
        for sop in self.store.sops:
            for code in sop.alarm_codes:
                c = str(code).strip()
                if c and c.casefold() not in seen:
                    seen.add(c.casefold())
                    code_items.append(c)
            n = str(sop.name).strip()
            if n and n.casefold() not in seen:
                seen.add(n.casefold())
                name_items.append(n)
        self._completer_model.setStringList(code_items + name_items)

    def _on_completion_activated(self, data) -> None:
        """点选/回车选中联想条目：填入并直接执行搜索（唯一命中会直接打开）。

        Qt6 的 activated 有两个重载（str / QModelIndex），这里都兼容。
        """
        text = data if isinstance(data, str) else ""
        if not text and hasattr(data, "data"):
            text = str(data.data() or "")
        if not text:
            return
        self.input.setText(text)
        self._do_search()

    # ---------- 正式搜索 ----------
    def _do_search(self) -> None:
        # 搜索前重读共享数据：另一台电脑刚新增的 SOP 无需重启即可搜到
        try:
            self.store.reload()
        except OSError:
            pass   # 共享盘暂时不可达时用内存数据
        query = self.input.text().strip()
        self.result_list.clear()
        self._results = []
        self.count_label.setVisible(False)
        self.result_list.setVisible(False)
        self.notfound_hint.setVisible(False)
        if not query:
            self.flash.flash("请先输入报警代码或故障关键词。")
            self.input.setFocus()
            return

        self._results = search.search(self.store.sops, query)
        found = len(self._results) > 0
        # 自动写入搜索记录（JSONL 追加一行：多机并发安全，微秒级不卡搜索）
        try:
            rec = self.store.append_search_log(query, found)
        except OSError:
            rec = None   # 共享盘暂不可写时不影响搜索本身

        if not found:
            self.notfound_hint.setText(
                f"⚠ 未找到此报警：{elide(query, 60)}\n"
                "已记录到“搜索记录”；点“提交反馈”才会进入反馈记录，取消则只留搜索记录。")
            self.notfound_hint.setVisible(True)
            if rec is not None and self.isVisible():
                hint = ("⚠ 此报错暂无对应 SOP：\n"
                        f"「{elide(query, 80)}」\n\n"
                        "请提交机台报错截图（可直接粘贴、选图，或从机台截图目录一键抓取），"
                        "工程师会根据截图尽快补充对应 SOP。")
                dlg = FeedbackDialog(self.store, query=query, log_id=rec.id,
                                     shot_dir=self._shot_dir(), hint=hint, parent=self)
                if dlg.exec() == QDialog.Accepted:
                    self.flash.flash("✔ 已提交反馈，工程师会尽快补充对应 SOP。")
                else:
                    # 点“取消 / 关闭”＝只当一次普通搜索：反馈记录里不留痕，
                    # 只在搜索记录里留一条“缺少对应SOP”，方便工程师统计缺失项。
                    self.flash.flash("已记录到搜索记录（未提交反馈）。")
            return
        if len(self._results) == 1:
            self.open_sop.emit(self._results[0][0].id)   # 唯一结果直接打开
            return
        # 多个命中 → 列表供选择
        for sop, _score in self._results:
            self._make_item(sop)
        self.count_label.setText(f"共 {len(self._results)} 条匹配，单击选择对应 SOP")
        self.count_label.setVisible(True)
        self.result_list.setVisible(True)

    def _make_item(self, sop) -> None:
        codes = "、".join(sop.alarm_codes) if sop.alarm_codes else "（未填报警代码）"
        sub = f"报警代码：{codes}    |    {len(sop.pages)} 页    |    {elide(sop.solution, 60)}"
        item = QListWidgetItem()
        item.setData(Qt.UserRole, sop.id)
        item.setSizeHint(QSize(10, 64))
        widget = QWidget()
        lay = QVBoxLayout(widget)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        name = QLabel(f"{sop.name}")
        name.setObjectName("ResultName")
        sublab = QLabel(sub)
        sublab.setObjectName("ResultSub")
        lay.addWidget(name)
        lay.addWidget(sublab)
        self.result_list.addItem(item)
        self.result_list.setItemWidget(item, widget)

    def _item_clicked(self, item: QListWidgetItem) -> None:
        sop_id = item.data(Qt.UserRole)
        if sop_id:
            self.open_sop.emit(sop_id)

    def _submit_feedback(self) -> None:
        """手动反馈入口：与“搜索无结果”弹窗同一个界面，只是不关联搜索记录。"""
        dlg = FeedbackDialog(self.store, query=self.input.text(),
                             shot_dir=self._shot_dir(),
                             hint="请描述这次遇到的报警 / 故障；可附上机台截图，"
                                  "工程师会据此补充 SOP。",
                             parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.flash.flash("✔ 已记录反馈，工程师会尽快补充对应 SOP。")
