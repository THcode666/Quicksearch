"""统一的“反馈报错”对话框（搜索页无结果弹窗 与 “⚠ 反馈报错”按钮共用同一个）。

内容：报警/故障内容（必填）+ 备注 + 附件截图（粘贴 / 选文件 / 从机台截图目录抓取）。
两种入口只差一句提示语和是否带搜索记录 id：
- 搜索无结果时弹窗带橙色提示，并记住 log_id，提交后把首张截图也挂到该条搜索记录上；
- 手动反馈入口只创建反馈记录。
"""
from __future__ import annotations

import shutil
import tempfile
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton,
                               QSpinBox, QVBoxLayout, QWidget)

from app.machineshots import IMAGE_EXTS as SHOT_EXTS, latest_date, pick_latest
from app.store import Store, new_id

from .common import confirm, elide, info, warn


class FeedbackDialog(QDialog):
    def __init__(self, store: Store, query: str = "", log_id: str | None = None,
                 shot_dir: Path | None = None, hint: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.log_id = log_id
        self.shot_dir = Path(shot_dir) if shot_dir else None
        self.feedback_id: str | None = None
        self._shots: list[Path] = []
        self._tmpdir = Path(tempfile.mkdtemp(prefix="qs_fb_"))

        self.setWindowTitle("反馈报错 — 补充缺失的 SOP")
        self.setMinimumSize(QSize(760, 620))

        root = QVBoxLayout(self)
        root.setSpacing(8)

        if hint:
            tip = QLabel(hint)
            tip.setObjectName("NotFoundHint")
            tip.setWordWrap(True)
            tip.setAlignment(Qt.AlignLeft)
            root.addWidget(tip)

        root.addWidget(QLabel("报警 / 故障内容（必填）："))
        self.query_edit = QLineEdit(query.strip())
        self.query_edit.setPlaceholderText("例如：E4303 module not found")
        root.addWidget(self.query_edit)

        root.addWidget(QLabel("备注（选填）："))
        self.remark_edit = QPlainTextEdit()
        self.remark_edit.setPlaceholderText(
            "可以补充现象、机台号、Recipe、处理经过等，方便工程师补充对应 SOP")
        self.remark_edit.setFixedHeight(90)
        root.addWidget(self.remark_edit)

        # ---- 附件截图 ----
        head = QHBoxLayout()
        head.addWidget(QLabel("报错截图（可多张，会随反馈一起提交）："))
        self.count_label = QLabel("")
        self.count_label.setObjectName("Muted")
        head.addWidget(self.count_label)
        head.addStretch(1)
        root.addLayout(head)

        mid = QHBoxLayout()
        self.shot_list = QListWidget()
        self.shot_list.setFixedWidth(260)
        self.shot_list.currentRowChanged.connect(self._show_preview)
        mid.addWidget(self.shot_list)

        right = QVBoxLayout()
        self.preview = QLabel("按 Ctrl+V 粘贴截图，或点下方按钮选择 / 抓取机台截图")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setWordWrap(True)
        self.preview.setMinimumSize(300, 200)
        self.preview.setStyleSheet(
            "background:#f7f9fc; border:2px dashed #c9d6ee; border-radius:10px; color:#8a97ac;")
        right.addWidget(self.preview, 1)

        # 第一行：粘贴 / 选图 / 移除
        btns = QHBoxLayout()
        self.paste_btn = QPushButton("📋 粘贴截图")
        self.paste_btn.setToolTip("把刚截的图（PrintScreen / 聊天工具截图）直接粘贴为附件 (Ctrl+V)")
        self.paste_btn.clicked.connect(self._paste)
        self.file_btn = QPushButton("📁 选择图片…")
        self.file_btn.setToolTip("从电脑文件夹里选择一张或多张报错截图")
        self.file_btn.clicked.connect(self._pick_files)
        self.rm_btn = QPushButton("移除")
        self.rm_btn.clicked.connect(self._remove_shot)
        btns.addWidget(self.paste_btn)
        btns.addWidget(self.file_btn)
        btns.addStretch(1)
        btns.addWidget(self.rm_btn)
        right.addLayout(btns)

        # 第二行：从工程师配置的机台截图目录里抓取最近 N 张
        grab_row = QHBoxLayout()
        self.grab_btn = QPushButton("🖥 抓取机台截图")
        self.grab_btn.setToolTip("从工程师在「设置 → 机台截图目录」中配置的文件夹，"
                                 "按日期抓取最近的若干张截图")
        self.grab_btn.clicked.connect(self._grab_machine_shots)
        self.grab_count = QSpinBox()
        self.grab_count.setRange(1, 20)
        self.grab_count.setValue(3)
        self.grab_count.setSuffix(" 张")
        self.grab_count.setToolTip("要抓取的最新截图数量")
        grab_row.addWidget(self.grab_btn)
        grab_row.addWidget(QLabel("最近"))
        grab_row.addWidget(self.grab_count)
        grab_row.addStretch(1)
        right.addLayout(grab_row)

        src_tip = QLabel("机台截图目录由工程师在「⚙ 设置」里指定；未配置时只能用粘贴 / 选图。")
        src_tip.setObjectName("Muted")
        src_tip.setWordWrap(True)
        right.addWidget(src_tip)
        mid.addLayout(right, 1)
        root.addLayout(mid, 1)

        # ---- 底部 ----
        foot = QHBoxLayout()
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color:#c62828;")
        foot.addWidget(self.error_label)
        foot.addStretch(1)
        bb = QDialogButtonBox()
        self.submit_btn = bb.addButton("提交反馈", QDialogButtonBox.AcceptRole)
        self.submit_btn.setObjectName("Primary")
        bb.addButton("取消", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._submit)
        bb.rejected.connect(self.reject)
        foot.addWidget(bb)
        root.addLayout(foot)

        sc = QShortcut(QKeySequence("Ctrl+V"), self)
        sc.activated.connect(self._paste)

        self.finished.connect(lambda *_: shutil.rmtree(self._tmpdir, ignore_errors=True))
        self._refresh_shots()
        self.query_edit.setFocus()

    # ---------- 附件列表 ----------
    def _refresh_shots(self) -> None:
        self.shot_list.clear()
        for i, p in enumerate(self._shots, 1):
            self.shot_list.addItem(QListWidgetItem(f"截图 {i} — {Path(p).name}"))
        if self._shots:
            self.shot_list.setCurrentRow(len(self._shots) - 1)
        self.count_label.setText(f"已附 {len(self._shots)} 张" if self._shots else "尚未添加")
        self._update_rm_btn()

    def _update_rm_btn(self) -> None:
        self.rm_btn.setEnabled(bool(self._shots))

    def _show_preview(self, row: int) -> None:
        if not (0 <= row < len(self._shots)):
            return
        img = QImage(str(self._shots[row]))
        if img.isNull():
            self.preview.setText("图片无法预览")
            return
        pm = QPixmap.fromImage(img).scaled(
            self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.preview.setPixmap(pm)
        self.preview.setText("")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 窗口尺寸变化后按新尺寸重新缩放预览图，避免图片被裁掉一半
        self._show_preview(self.shot_list.currentRow())

    def _add_image_object(self, img: QImage) -> None:
        fp = self._tmpdir / f"paste_{new_id()}.png"
        if not img.save(str(fp)):
            warn(self, "提示", "截图保存失败，请重试。")
            return
        self._shots.append(fp)
        self._refresh_shots()

    def _add_paths(self, paths: list[Path]) -> None:
        self._shots.extend(Path(p) for p in paths)
        self._refresh_shots()

    # ---------- 三种来源 ----------
    def _paste(self) -> None:
        from PySide6.QtWidgets import QApplication
        cb = QApplication.clipboard()
        md = cb.mimeData()
        if md.hasImage():
            img = cb.image()
            if not img.isNull():
                self._add_image_object(img)
                return
        if md.hasUrls():
            for url in md.urls():
                p = Path(url.toLocalFile())
                if p.suffix.lower() in SHOT_EXTS and p.exists():
                    self._add_paths([p])
                    return
            info(self, "提示", "剪贴板里复制的文件不是图片。\n"
                               "请复制 png/jpg 图片文件，或先截图再按 Ctrl+V。")
            return
        info(self, "提示", "剪贴板里没有图片。\n请先截图（PrintScreen 或聊天工具截图），"
                           "或在资源管理器里复制图片文件后再按 Ctrl+V。")

    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择报错截图（可多选）", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*.*)")
        if files:
            self._add_paths([Path(f) for f in sorted(files)])

    def _grab_machine_shots(self) -> None:
        """按日期抓取机台截图目录里最近的 N 张图片（工程师在设置里配置路径）。"""
        if self.shot_dir is None or not str(self.shot_dir).strip():
            warn(self, "未配置机台截图目录",
                 "请联系工程师在「⚙ 设置 → 机台截图目录」里指定机台保存截图的文件夹，"
                 "配置后这里就能一键抓取。")
            return
        if not self.shot_dir.is_dir():
            warn(self, "目录不可用",
                 f"机台截图目录不存在或当前不可访问：\n{self.shot_dir}\n\n"
                 "请联系工程师确认路径（共享目录请检查网络）。")
            return
        n = int(self.grab_count.value())
        today = date.today()
        picked = pick_latest(self.shot_dir, n, target_date=today)
        if not picked:
            warn(self, "没有可用截图",
                 f"该目录下没有找到图片：\n{self.shot_dir}\n\n"
                 "请确认机台已把截图保存到该文件夹。")
            return
        self._add_paths(picked)
        day = latest_date(self.shot_dir)
        when = f"，最近日期 {day:%Y-%m-%d}" if day else ""
        msg = f"✔ 已抓取 {len(picked)} 张机台截图{when}"
        if len(picked) < n:
            msg += f"（当天不足 {n} 张，已按日期往前补齐）"
        self.error_label.setText(msg)
        self.error_label.setStyleSheet("color:#1e7f4f;")
        self.query_edit.setFocus()

    def _remove_shot(self) -> None:
        row = self.shot_list.currentRow()
        if 0 <= row < len(self._shots):
            del self._shots[row]
            self.shot_list.clearSelection()
            self._refresh_shots()

    # ---------- 提交 ----------
    def _submit(self) -> None:
        query = self.query_edit.text().strip()
        if not query:
            self.error_label.setStyleSheet("color:#c62828;")
            self.error_label.setText("请填写报警 / 故障内容。")
            self.query_edit.setFocus()
            return
        missing = [str(p) for p in self._shots if not Path(p).exists()]
        if missing:
            self.error_label.setStyleSheet("color:#c62828;")
            self.error_label.setText("部分截图文件不存在，请移除后重试。")
            return
        if not self._shots:
            if not confirm(self, "尚未添加截图",
                           "还没有添加报错截图。只提交文字反馈吗？\n"
                           "（附上机台截图能让工程师更快补充 SOP）"):
                return
        try:
            fb = self.store.add_feedback(query, self.remark_edit.toPlainText(),
                                         shot_sources=self._shots)
        except OSError as e:
            warn(self, "提交失败",
                 f"写入失败：{e}\n若使用共享目录请检查网络与权限。")
            return
        # 搜索无结果入口：首张截图同时挂到那条搜索记录上（搜索记录页可见 📎）
        if self.log_id and self._shots:
            try:
                self.store.set_search_log_shot(self.log_id, self._shots[0])
            except OSError:
                pass   # 挂截图失败不影响反馈本身，反馈里已有全部截图
        self.feedback_id = fb.id
        self.accept()

    # ---------- 供调用方提示用 ----------
    def summary(self) -> str:
        n = len(self._shots)
        return elide(self.query_edit.text().strip(), 40) + (
            f"（含 {n} 张截图）" if n else "（无截图）")
