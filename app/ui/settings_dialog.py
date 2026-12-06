"""设置对话框：数据目录（支持共享路径）、PPT 转换清晰度、数据备份。"""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QSpinBox, QVBoxLayout)

from app.config import APP_VERSION, Config
from app.security import PasswordGate
from app.store import Store


class ChangePasswordDialog(QDialog):
    """修改 SOP 库访问密码（需先验证旧密码）。"""

    def __init__(self, gate: PasswordGate, parent=None):
        super().__init__(parent)
        self.gate = gate
        self.changed = False
        self.setWindowTitle("修改 SOP 库密码")
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setSpacing(8)
        root.addWidget(QLabel("旧密码："))
        self.old_edit = QLineEdit()
        self.old_edit.setEchoMode(QLineEdit.Password)
        root.addWidget(self.old_edit)
        root.addWidget(QLabel("新密码（至少 4 位）："))
        self.new_edit = QLineEdit()
        self.new_edit.setEchoMode(QLineEdit.Password)
        root.addWidget(self.new_edit)
        root.addWidget(QLabel("确认新密码："))
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setEchoMode(QLineEdit.Password)
        root.addWidget(self.confirm_edit)
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color:#c62828;")
        self.error_label.hide()
        root.addWidget(self.error_label)

        bb = QDialogButtonBox()
        ok = bb.addButton("修改", QDialogButtonBox.AcceptRole)
        ok.setObjectName("Primary")
        bb.addButton("取消", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._submit)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def _submit(self) -> None:
        old = self.old_edit.text()
        new = self.new_edit.text().strip()
        confirm_txt = self.confirm_edit.text()
        if len(new) < 4:
            self.error_label.setText("新密码至少需要 4 位。")
            self.error_label.show()
            return
        if new != confirm_txt:
            self.error_label.setText("两次输入的新密码不一致。")
            self.error_label.show()
            return
        if not self.gate.change(old, new):
            self.error_label.setText("旧密码不正确。")
            self.error_label.show()
            return
        self.changed = True
        self.accept()


class SettingsDialog(QDialog):
    def __init__(self, gate: PasswordGate, cfg: Config, store: Store, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.store = store
        self.pwd_gate = gate
        self.data_dir_changed = False
        self.setWindowTitle("设置")
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # ---- 数据目录 ----
        root.addWidget(QLabel("数据目录（SOP 库和反馈记录的存放位置）："))
        row = QHBoxLayout()
        self.dir_edit = QLineEdit()
        self.dir_edit.setReadOnly(True)
        self.dir_edit.setText(str(store.data_dir))
        row.addWidget(self.dir_edit, 1)
        browse = QPushButton("更改…")
        browse.clicked.connect(self._browse)
        open_btn = QPushButton("打开文件夹")
        open_btn.clicked.connect(self._open_dir)
        row.addWidget(browse)
        row.addWidget(open_btn)
        root.addLayout(row)

        tip = QLabel(
            "· 单机使用：保持默认即可（exe 旁边的 Data 文件夹，拷走 exe 时把 Data 一起拷走）。\n"
            "· 多台电脑共用：把数据目录改为局域网共享路径，如 \\\\服务器\\share\\QuicksearchData，\n"
            "  各电脑都指向同一路径即可共用一套 SOP 库（建议同一时间由一名工程师维护）。\n"
            "· 更改后立即生效并重新加载数据。")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        root.addWidget(tip)

        # ---- 机台截图目录 ----
        root.addWidget(QLabel("机台截图目录（反馈报错时一键抓取最近截图用）："))
        shot_row = QHBoxLayout()
        self.shot_dir_edit = QLineEdit()
        self.shot_dir_edit.setPlaceholderText(
            r"例如：\\服务器\share\MachineShots  或  D:\机台截图")
        self.shot_dir_edit.setText(str(cfg.data.get("machine_shot_dir") or ""))
        shot_row.addWidget(self.shot_dir_edit, 1)
        shot_browse = QPushButton("更改…")
        shot_browse.clicked.connect(self._browse_shot_dir)
        shot_check = QPushButton("检查")
        shot_check.setToolTip("检查目录是否可读，并显示最近可用的截图日期")
        shot_check.clicked.connect(self._check_shot_dir)
        shot_row.addWidget(shot_browse)
        shot_row.addWidget(shot_check)
        root.addLayout(shot_row)

        self.shot_status = QLabel("")
        self.shot_status.setObjectName("Muted")
        self.shot_status.setWordWrap(True)
        root.addWidget(self.shot_status)

        shot_tip = QLabel(
            "· 机台截图后自动保存到这个文件夹即可，软件按“日期子文件夹 / 文件名日期 / 修改时间”\n"
            "  自动判断日期，抓取时取最近的几张（当天不足会自动往前补齐）。\n"
            "· 留空表示不启用抓取，线上人员仍可粘贴截图或从文件夹选图。")
        shot_tip.setObjectName("Muted")
        shot_tip.setWordWrap(True)
        root.addWidget(shot_tip)

        # ---- PPT 清晰度 ----
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("PPT 转图片的清晰度（宽度像素）："))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(720, 2560)
        self.width_spin.setSingleStep(160)
        self.width_spin.setValue(int(cfg.data.get("ppt_width", 2560) or 2560))
        self.width_spin.setToolTip("默认 2560（最高，SOP 截图放大也清晰）。"
                                   "调低可减小图片体积，弱配置电脑转换更快。")
        row2.addWidget(self.width_spin)
        row2.addStretch(1)
        root.addLayout(row2)

        # ---- 备份 ----
        backup_row = QHBoxLayout()
        backup_btn = QPushButton("备份数据…")
        backup_btn.clicked.connect(self._backup)
        backup_row.addWidget(backup_btn)
        backup_row.addStretch(1)
        root.addLayout(backup_row)

        # ---- SOP 库密码 ----
        pwd_row = QHBoxLayout()
        pwd_btn = QPushButton("修改 SOP 库密码…")
        pwd_btn.setToolTip("修改进入 SOP 库所需的访问密码（多机共享时全网络统一生效）")
        pwd_btn.clicked.connect(self._change_password)
        pwd_row.addWidget(pwd_btn)
        pwd_row.addStretch(1)
        root.addLayout(pwd_row)

        # ---- 关于 ----
        about = QLabel(f"Quicksearch v{APP_VERSION} — 机台报警 SOP 快速查找 / SOP 库管理 / 反馈跟踪")
        about.setObjectName("Muted")
        root.addWidget(about)

        # ---- 签名（最下方一行） ----
        sign = QLabel("无论以何种方式帮助他人，你都在帮助这个世界")
        sign.setObjectName("Signature")
        sign.setAlignment(Qt.AlignCenter)
        root.addWidget(sign)

        bb = QDialogButtonBox()
        save = bb.addButton("保存", QDialogButtonBox.AcceptRole)
        save.setObjectName("Primary")
        bb.addButton("取消", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择数据目录", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _open_dir(self) -> None:
        try:
            os.startfile(self.dir_edit.text())
        except OSError as e:
            QMessageBox.warning(self, "打开失败", f"无法打开文件夹：\n{e}")

    def _browse_shot_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "选择机台截图目录", self.shot_dir_edit.text())
        if d:
            self.shot_dir_edit.setText(d)

    def _check_shot_dir(self) -> None:
        """检查目录可读性与最近可用截图日期（不复制任何文件）。"""
        from app.machineshots import latest_date
        text = self.shot_dir_edit.text().strip()
        if not text:
            self.shot_status.setStyleSheet("color:#b25e09;")
            self.shot_status.setText("未设置机台截图目录（抓取按钮会提示联系工程师）。")
            return
        folder = Path(text)
        if not folder.is_dir():
            self.shot_status.setStyleSheet("color:#c62828;")
            self.shot_status.setText(f"目录不存在或不可访问：{folder}")
            return
        day = latest_date(folder)
        if day is None:
            self.shot_status.setStyleSheet("color:#b25e09;")
            self.shot_status.setText("目录可读，但没找到图片（png/jpg/bmp/gif/webp）。")
        else:
            self.shot_status.setStyleSheet("color:#1e7f4f;")
            self.shot_status.setText(f"目录可读，最近一张截图属于 {day:%Y-%m-%d}。")

    def _backup(self) -> None:
        dest = QFileDialog.getExistingDirectory(self, "选择备份保存位置")
        if not dest:
            return
        name = f"Quicksearch备份_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        target = Path(dest) / name
        try:
            self.setCursor(Qt.WaitCursor)
            shutil.copytree(self.store.data_dir, target,
                            ignore=shutil.ignore_patterns(".staging_*", "*.tmp"))
        except OSError as e:
            QMessageBox.critical(self, "备份失败", f"{e}")
            return
        finally:
            self.unsetCursor()
        QMessageBox.information(self, "备份完成", f"已备份到：\n{target}")

    def _change_password(self) -> None:
        from .common import info
        dlg = ChangePasswordDialog(self.pwd_gate, self)
        dlg.exec()
        if dlg.changed:
            info(self, "修改完成",
                 "SOP 库密码已修改。\n其他电脑下次进入 SOP 库时需输入新密码（无需重启）。")

    def _save(self) -> None:
        new_dir = self.dir_edit.text().strip()
        old_dir = str(self.store.data_dir)
        self.cfg.data["ppt_width"] = self.width_spin.value()
        self.cfg.data["machine_shot_dir"] = self.shot_dir_edit.text().strip()
        if new_dir and new_dir != old_dir:
            self.cfg.data["data_dir"] = new_dir
            self.data_dir_changed = True
        self.cfg.save()
        self.accept()
