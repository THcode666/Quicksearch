"""生成界面预览截图（不弹出窗口）：tools/take_screens.py → shots/*.png

构造一套演示数据（含中文SOP、多报警代码、多页SOP、反馈记录），
依次抓取各页面。用于开发自检，不影响正式数据。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.config import Config
from app.store import Sop, Store


def make_page(path: Path, title: str, lines: list[str]) -> None:
    img = QImage(1600, 1000, QImage.Format_RGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setPen(QColor("#24539f"))
    p.fillRect(0, 0, 1600, 130, QColor("#24539f"))
    p.setPen(QColor("white"))
    p.setFont(QFont("Microsoft YaHei", 34, QFont.Bold))
    p.drawText(img.rect().adjusted(50, 0, -50, -130), Qt.AlignVCenter, title)
    p.setPen(QColor("#223047"))
    p.setFont(QFont("Microsoft YaHei", 22))
    y = 220
    for ln in lines:
        p.drawText(90, y, ln)
        y += 78
    p.setPen(QColor("#9db2cf"))
    p.setFont(QFont("Microsoft YaHei", 14))
    p.drawText(90, 950, "Quicksearch 演示数据 · 仅供界面预览")
    p.end()
    img.save(str(path))


def build_demo(data_dir: Path) -> Store:
    st = Store(data_dir)
    # 烽火台截图文件提前生成（beacon upsert 会拷入其目录）
    demo_shots = data_dir / "demo_shots"
    demo_shots.mkdir(parents=True, exist_ok=True)
    from PySide6.QtGui import QImage as _QImage
    _s1 = demo_shots / "shot_01.png"
    _img = _QImage(960, 640, _QImage.Format_RGB32)
    _img.fill(QColor("#ffffff"))
    _p = QPainter(_img)
    _p.setPen(QColor("#c62828"))
    _p.setFont(QFont("Microsoft YaHei", 26, QFont.Bold))
    _p.drawText(_img.rect().adjusted(20, 20, -20, -20), int(Qt.AlignCenter),
                "E4303 module not found 报警截图（演示）")
    _p.end()
    _img.save(str(_s1))
    demo = [
        ("E4303 module not found 处理流程", ["E4303"],
         "1. 重新插拔 module；\n2. 检查模块供电电压（DC24V）；\n3. 仍报警则更换备用模块并通知设备工程师。",
         ["步骤：确认报警信息", "步骤：重新插拔模块", "步骤：更换备用模块"]),
        ("E4304 风扇转速异常处理", ["E4304"],
         "清洁风扇滤网；转速仍低于阈值时更换风扇。",
         ["步骤：清洁滤网", "步骤：更换风扇"]),
        ("探针卡清洗保养SOP", ["E7101", "E7102"],
         "使用无水酒精清洗探针卡针尖，晾干后装机测试。",
         ["步骤：拆卸探针卡", "步骤：清洗与晾干"]),
        ("E4305 模块通信超时处理", ["E4305"],
         "检查通信线缆连接；重插中继板；仍超时更换通信模块。",
         ["步骤：检查线缆", "步骤：更换通信模块"]),
    ]
    for i, (name, codes, solution, page_titles) in enumerate(demo):
        sop = Sop(name=name, alarm_codes=codes, solution=solution,
                  pages=[f"{j:04d}.png" for j in range(1, len(page_titles) + 1)])
        st.add_sop(sop)
        mdir = st.media_dir(sop.id)
        mdir.mkdir(parents=True, exist_ok=True)
        for j, t in enumerate(page_titles, 1):
            make_page(mdir / f"{j:04d}.png", f"{name} · 第{j}页",
                      [f"{t}", "1. 按SOP步骤执行操作", "2. 完成后确认报警是否消除",
                       "3. 若未消除，升级处理并记录"])
    st.add_feedback("E9999 wafer map 读取失败", "机台AL-07，周六夜班出现，搜不到SOP",
                    shot_sources=[_s1])   # 带截图：验证反馈页 📎 与“查看截图”
    fb = st.add_feedback("E4304 风扇报警一直出现", "已按SOP处理，建议补充滤网型号")
    st.set_feedback_status(fb.id, True)
    st.set_feedback_remark(fb.id, "已在 E4304 SOP 中补充滤网型号信息。")
    st.append_search_log("E4303", True)
    st.append_search_log("430", True)
    st.append_search_log("E5201 chamber 门传感器异常", False)
    st.append_search_log("E4304", True)
    # 往月记录：让「按月归档」在截图里也看得出来（生成 历史记录\搜索记录_YYYY-MM.csv）
    from app.store import SearchLog
    for q, when, found in (
            ("E4302 温度超限", "2026-09-08 08:12:30", True),
            ("E8811 wafer 传输超时", "2026-09-21 20:41:05", False),
            ("E4303", "2026-10-04 09:05:11", True),
            ("E5201 门传感器", "2026-10-19 14:22:40", True),
            ("E9101 probe card 磨损", "2026-10-28 22:03:00", False)):
        st._append_log_record(SearchLog(query=q, found=found, time=when))

    from app.beacons import Beacon, BeaconStore
    bs = BeaconStore(data_dir)
    demo_beacons = [
        Beacon(date="2026-11-17", machine="AL-07", recipe="RD07x",
               test_od="OD2", probe_card="PC-88", probe_card_len="230um",
               description="E4303 报警复现，重启后消失，换备用针卡后未再出现",
               shots=["shot_01.png"]),
        Beacon(date="2026-11-16", machine="AL-12", description="WF end 后 map 少检，待复判",
               shots=[]),
    ]
    bs.upsert_beacon(demo_beacons[0], [_s1])   # 带截图
    bs.upsert_beacon(demo_beacons[1], [])      # 无截图
    from app.reportgen import generate_report
    for b in bs.get_all():
        paths = [bs.shot_path(b, i) for i in range(len(b.shots))]
        generate_report(b, paths, bs.beacon_dir(b.id) / "report.html")
    return st


def main() -> int:
    shots = ROOT / "shots"
    shots.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="qs_shots_"))
    app = QApplication(sys.argv)
    from app.ui.theme import STYLE
    app.setStyleSheet(STYLE)

    try:
        build_demo(tmp / "Data")
        cfg = Config(tmp / "config.json")
        # 机台截图目录演示数据：今天的子文件夹 + 平铺文件混合，验证自动识别
        from datetime import date, timedelta
        shot_root = tmp / "机台截图"
        today_dir = shot_root / date.today().isoformat()
        today_dir.mkdir(parents=True, exist_ok=True)
        for i, name in enumerate([today_dir / "机台截图_01.png",
                                  today_dir / "机台截图_02.png",
                                  shot_root / f"{(date.today() - timedelta(days=1)):%Y%m%d}_03.png"], 1):
            img = QImage(1200, 720, QImage.Format_RGB32)
            img.fill(QColor("#0f172a"))
            p = QPainter(img)
            p.setPen(QColor("#ffd166"))
            p.setFont(QFont("Consolas", 30, QFont.Bold))
            p.drawText(img.rect().adjusted(40, 40, -40, -40), int(Qt.AlignTop),
                       f"E5201  Chamber door sensor alarm\nMachine: AL-07   Recipe: RD07x\n"
                       f"Time: 2026-12-06 10:3{i}:00   Shot {i}")
            p.end()
            img.save(str(name))
        cfg.data["machine_shot_dir"] = str(shot_root)
        cfg.save()

        from app.ui.main_window import MainWindow
        from app.ui.editor_dialog import EditorDialog
        from app.ui.settings_dialog import SettingsDialog
        from app.ui.feedback_dialog import FeedbackDialog

        win = MainWindow(data_dir_override=tmp / "Data", cfg=cfg)
        win.resize(1180, 760)
        win.show()                  # 不 show 的话布局不激活，某些标签宽度为 0，截图会缺文字
        app.processEvents()

        # 窗口可见后，"搜不到"会真的弹出反馈窗（模态会卡住脚本）——截图时用不弹窗的替身
        from PySide6.QtWidgets import QDialog as _QDialog
        from app.ui import search_page as _sp_mod
        _RealFeedbackDialog = _sp_mod.FeedbackDialog

        class _NoPopupDialog(_RealFeedbackDialog):
            def exec(self):
                return _QDialog.Rejected

        _sp_mod.FeedbackDialog = _NoPopupDialog

        def snap(name: str, w=None) -> None:
            app.processEvents()          # 先让布局/文字尺寸生效，再抓图（否则新设的标签宽度为 0）
            target = w or win
            target.grab().save(str(shots / f"{name}.png"))
            print("截取", name)

        # 01 首页
        win.show_page(0)
        snap("01_首页_搜索")
        # 02 多结果列表（模糊搜索 430 命中 3 条）
        win.search_page.input.setText("430")
        win.search_page._do_search()
        snap("02_搜索结果列表")
        # 03 未找到提示
        win.search_page.input.setText("E5201 chamber 门传感器异常")
        win.search_page._do_search()
        snap("03_未找到提示")
        # 11 反馈报错弹窗（与无结果弹窗同一界面；演示“抓取机台截图”）
        fd = FeedbackDialog(
            win.store, query="E5201 chamber 门传感器异常",
            shot_dir=Path(cfg.data["machine_shot_dir"]),
            hint=("⚠ 此报错暂无对应 SOP：\n「E5201 chamber 门传感器异常」\n\n"
                  "请提交机台报错截图（可直接粘贴、选图，或从机台截图目录一键抓取），"
                  "工程师会根据截图尽快补充对应 SOP。"),
            parent=win)
        fd.grab_count.setValue(2)
        fd._grab_machine_shots()
        fd.resize(820, 660)
        fd.show()
        app.processEvents()
        snap("11_反馈报错弹窗", fd)
        fd.close()
        # 04 查看器
        sops = win.store.sops
        win.open_sop(sops[0].id)
        snap("04_SOP查看器")
        # 05 SOP库
        win.show_page(1)
        win.library_page.refresh()
        snap("05_SOP库")
        # 06 编辑器
        dlg = EditorDialog(win.store, cfg, sop=sops[0], parent=win)
        dlg.resize(860, 700)
        dlg.show()
        app.processEvents()
        snap("06_SOP编辑器", dlg)
        dlg.close()
        # 07 反馈
        win.show_page(2)
        win.feedback_page.refresh()
        snap("07_反馈记录")
        # 13 回收站（删一条反馈 + 一条搜索记录，演示 7 天保留/可恢复）
        from app.ui.recycle_dialog import RecycleDialog
        victim = win.store.add_feedback("E5201 chamber 门传感器异常",
                                        "误提交的重复反馈（演示回收站）")
        win.store.delete_feedback(victim.id)
        rec_victim = win.store.append_search_log("E7100 误输入", False)
        win.store.delete_search_log(rec_victim.id)
        rdlg = RecycleDialog(win.store, parent=win)
        rdlg.resize(900, 460)
        rdlg.show()
        app.processEvents()
        snap("13_回收站", rdlg)
        rdlg.close()
        win.feedback_page.refresh()
        # 12 反馈截图查看窗（选中带截图的记录后打开的同一对话框）
        fp = win.feedback_page
        fb_with_shot = next((f for f in win.store.feedback if f.shots), None)
        if fb_with_shot is not None:
            from app.ui.shot_dialog import ShotViewDialog
            svd = ShotViewDialog(fb_with_shot.query,
                                 win.store.feedback_shot_paths(fb_with_shot),
                                 title="反馈附件截图", parent=win)
            svd.resize(760, 600)
            svd.show()
            app.processEvents()
            snap("12_反馈截图查看", svd)
            svd.close()
        # 08 烽火台
        win.show_page(4)
        win.beacon_page.refresh()
        snap("08_烽火台")
        # 10 新建异常汇报弹窗（实拍验证弹窗可正常构建显示）
        from app.ui.beacon_dialog import BeaconDialog
        bdlg = BeaconDialog(win.beacon_store, None, parent=win)
        bdlg.resize(760, 640)
        bdlg.show()
        app.processEvents()
        snap("10_新建异常汇报", bdlg)
        bdlg.close()
        # 09 搜索记录
        from app import archive
        archive.AUTORUN = False          # 截图脚本里同步跑，保证状态文案已就位
        win.show_page(3)
        win.searchlog_page._on_archive_done(archive.run_archive(win.store, force=True))
        win.searchlog_page.refresh()
        snap("09_搜索记录")
        # 09 设置
        from app.security import PasswordGate
        sd = SettingsDialog(PasswordGate(win.store.data_dir), cfg, win.store, win)
        sd._check_shot_dir()   # 让“检查”结果一并出现在截图里
        sd.resize(680, 580)
        sd.show()
        app.processEvents()
        snap("09_设置", sd)
        sd.close()
        print("完成 →", shots)
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
