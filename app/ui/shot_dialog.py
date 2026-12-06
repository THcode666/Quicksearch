"""截图查看对话框（搜索记录 / 反馈记录共用）。

- 支持一张或多张：有上一张/下一张时显示页码；
- 图片按窗口大小等比缩放（只缩小不放大，避免糊）；
- “💾 另存为…” 可把当前这张保存到指定位置（PNG/JPG/BMP）。
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QVBoxLayout)

from .common import info, warn


def safe_filename(text: str, limit: int = 40) -> str:
    """把报警内容整理成合法文件名片段（去掉 Windows 非法字符）。"""
    text = re.sub(r'[\\/:*?"<>|\r\n\t]', " ", str(text)).strip()
    return text[:limit] or "截图"


class ShotViewDialog(QDialog):
    def __init__(self, caption: str, paths: list[Path],
                 title: str = "机台报错截图", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 600)
        self.caption = caption
        self._paths = [Path(p) for p in paths]
        self._idx = 0
        self._img = QImage()

        lay = QVBoxLayout(self)
        self.caption_label = QLabel(caption)
        self.caption_label.setObjectName("CardTitle")
        self.caption_label.setWordWrap(True)
        lay.addWidget(self.caption_label)

        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.canvas = QLabel()
        self.canvas.setAlignment(Qt.AlignCenter)
        self.area.setWidget(self.canvas)
        lay.addWidget(self.area, 1)

        row = QHBoxLayout()
        self.prev_btn = QPushButton("◀ 上一张")
        self.prev_btn.clicked.connect(lambda: self._goto(self._idx - 1))
        self.next_btn = QPushButton("下一张 ▶")
        self.next_btn.clicked.connect(lambda: self._goto(self._idx + 1))
        self.page_label = QLabel("")
        self.page_label.setObjectName("PageBadge")
        row.addWidget(self.prev_btn)
        row.addWidget(self.next_btn)
        row.addWidget(self.page_label)
        row.addStretch(1)
        self.save_btn = QPushButton("💾 另存为…")
        self.save_btn.setToolTip("把当前这张截图保存到指定文件夹（可选 PNG / JPG 格式）")
        self.save_btn.clicked.connect(self._save_as)
        row.addWidget(self.save_btn)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)

        if not self._paths:
            self.canvas.setText("截图文件不存在（可能已被移动或删除）。")
        self._load(0)

    # ---------- 显示 ----------
    def _load(self, idx: int) -> None:
        if not self._paths:
            self._img = QImage()
            self.save_btn.setEnabled(False)
            return
        idx = max(0, min(idx, len(self._paths) - 1))
        self._idx = idx
        path = self._paths[idx]
        self._img = QImage(str(path))
        if self._img.isNull():
            self.canvas.setPixmap(QPixmap())
            self.canvas.setText(f"截图加载失败：\n{path.name}")
        else:
            self._render()
        multi = len(self._paths) > 1
        self.prev_btn.setVisible(multi)
        self.next_btn.setVisible(multi)
        self.page_label.setVisible(multi)
        self.prev_btn.setEnabled(idx > 0)
        self.next_btn.setEnabled(idx < len(self._paths) - 1)
        self.page_label.setText(f"第 {idx + 1} / {len(self._paths)} 张")
        self.save_btn.setEnabled(not self._img.isNull())

    def _render(self) -> None:
        if self._img.isNull():
            return
        box = self.area.viewport().size()
        if box.width() < 40 or box.height() < 40:
            box = self.canvas.size()
        pm = QPixmap.fromImage(self._img)
        if pm.width() > box.width() or pm.height() > box.height():
            pm = pm.scaled(box, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.canvas.setPixmap(pm)
        self.canvas.setText("")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render()

    def _goto(self, idx: int) -> None:
        self._load(idx)

    # ---------- 另存为 ----------
    def _default_name(self) -> str:
        suffix = f"_第{self._idx + 1}张" if len(self._paths) > 1 else ""
        return f"报错截图_{safe_filename(self.caption, 30)}{suffix}.png"

    def _save_as(self) -> None:
        if self._img.isNull():
            return
        name = self._default_name()
        desktop = Path.home() / "Desktop"
        start = str(desktop / name) if desktop.exists() else name
        path, _selected = QFileDialog.getSaveFileName(
            self, "另存截图", start,
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg);;BMP 图片 (*.bmp)")
        if not path:
            return
        if self._save_to(Path(path)):
            info(self, "已保存", f"截图已保存到：\n{path}")

    def _save_to(self, dest: Path) -> bool:
        """把当前这张按 dest 的扩展名写出；成功返回 True（另存为与自检共用）。"""
        if self._img.isNull():
            warn(self, "提示", "截图未能加载，无法保存。")
            return False
        dest = Path(dest)
        if not dest.suffix:
            dest = dest.with_suffix(".png")
        img = self._img
        if dest.suffix.lower() in (".jpg", ".jpeg") and img.hasAlphaChannel():
            img = img.convertToFormat(QImage.Format_RGB32)   # JPEG 不支持透明通道
        if img.save(str(dest)):
            return True
        warn(self, "保存失败", f"无法写入：\n{dest}\n请检查该位置是否可写。")
        return False
