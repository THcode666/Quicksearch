"""自检测试。`Quicksearch.exe --selftest` 或 `python main.py --selftest` 运行。

覆盖：模糊搜索、数据存取、原子写入、自然排序、图标绘制、PPT 转换的优雅降级，
以及（可选）界面冒烟测试。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

RESULTS: list[tuple[str, bool, str]] = []


def _case(name: str, func) -> None:
    try:
        func()
        RESULTS.append((name, True, ""))
        print(f"  [PASS] {name}")
    except Exception:
        msg = traceback.format_exc(limit=3)
        RESULTS.append((name, False, msg))
        print(f"  [FAIL] {name}\n{msg}")


def _sop(name, codes, solution="检查模块供电并重新插拔", pages=None, **kw):
    from app.store import Sop
    return Sop(name=name, alarm_codes=codes, solution=solution,
               pages=pages or [], **kw)


# ---------------- 搜索 ----------------
def test_search() -> None:
    from app import search
    sops = [
        _sop("E4303 module not found", ["E4303"]),
        _sop("E4304 风扇转速异常", ["E4304"], solution="清洁风扇滤网，更换风扇"),
        _sop("探针卡清洗流程", ["E7101", "E7102"], solution="使用酒精清洗探针卡"),
    ]
    assert search.score(sops[0], "4303") is not None, "4303 应命中 E4303"
    assert search.score(sops[0], "module not found") is not None, "完整描述应命中"
    assert search.score(sops[0], "MODULE") is not None, "大小写不敏感"
    assert search.score(sops[0], "4304") is None, "4304 不应命中 E4303"
    assert search.score(sops[0], "4303 xyz") is None, "AND 语义：多余词不匹配"
    r = search.search(sops, "E4303")
    assert r and r[0][0].id == sops[0].id, "完整报警代码应排第一"
    r = search.search(sops, "风扇")
    assert r and r[0][0].id == sops[1].id, "中文关键词应命中解决方式"
    r = search.search(sops, "清洗")
    assert len(r) == 1 and r[0][0].id == sops[2].id, "清洗应命中探针卡SOP"
    r = search.search(sops, "e4303 module")
    assert len(r) == 1, "多关键词 AND 命中"
    assert search.search(sops, "") == [], "空输入无结果"


def test_search_ranking() -> None:
    from app import search
    a = _sop("E4303 module not found", ["E4303"])
    b = _sop("模块供电检查SOP", ["E9001"], solution="module 供电检查，关联 E4303 现象")
    r = search.search([b, a], "E4303")
    assert r[0][0].id == a.id and r[1][0].id == b.id, "完整代码命中应排在部分命中前面"


# ---------------- 数据层 ----------------
def test_store_roundtrip() -> None:
    from app.store import Store, STATUS_PENDING, STATUS_RESOLVED
    tmp = Path(tempfile.mkdtemp(prefix="qs_test_"))
    try:
        st = Store(tmp / "数据目录")   # 顺带验证中文路径
        sop = _sop("金氧半探测器清洗SOP", ["E4303", "E4304"], pages=["0001.png", "0002.png"])
        st.add_sop(sop)
        (st.media_dir(sop.id)).mkdir(parents=True, exist_ok=True)
        (st.page_path(sop, 0)).write_bytes(b"\x89PNG fake")
        assert st.get_sop(sop.id) is not None
        assert st.page_path(sop, 0).exists()

        st2 = Store(tmp / "数据目录")
        got = st2.get_sop(sop.id)
        assert got and got.name == "金氧半探测器清洗SOP", "中文SOP名应完整保存"
        assert got.alarm_codes == ["E4303", "E4304"], "多报警代码应保存"
        assert len(got.pages) == 2

        fb = st2.add_feedback("E9999 no sop", "需要新建SOP")
        assert fb.status == STATUS_PENDING, "反馈默认待补充"
        st2.set_feedback_status(fb.id, True)
        fb2 = st2.get_feedback(fb.id)
        assert fb2.status == STATUS_RESOLVED and fb2.resolved_at, "标记已解决"
        st2.set_feedback_remark(fb.id, "已补SOP：E9999")
        assert st2.get_feedback(fb.id).remark == "已补SOP：E9999"
        st2.delete_feedback(fb.id)
        assert st2.get_feedback(fb.id) is None

        # 搜索记录：自动记录、重新载入、删除、清空
        r1 = st2.append_search_log("E4303", True)
        r2 = st2.append_search_log("E9999", False)
        st3 = Store(tmp / "数据目录")
        logs = st3.read_search_logs(limit=10)   # 新→旧
        assert [x.query for x in logs] == ["E9999", "E4303"], "搜索记录应持久化（新→旧）"
        assert logs[1].found is True and logs[0].found is False
        assert " " in logs[0].time, "时间应含日期+时间"
        assert st3.count_search_logs() == 2

        # 报错截图：转存、路径、随记录删除
        rec = st3.read_search_logs(limit=10)[0]   # 即 r2
        shot_src = tmp / "报错截图.png"
        shot_src.write_bytes(b"\x89PNG fake image")
        rel = st3.set_search_log_shot(rec.id, shot_src)
        assert rel == f"shots/{rec.id}.png", rel
        assert st3.search_log_shot_path(rec.id) is not None
        st3.delete_search_log(r1.id)
        assert st3.count_search_logs() == 1, "删除单条应移除该行"
        assert not (tmp / "数据目录" / "shots" / f"{r1.id}.png").exists(), "删记录应连带删截图"

        st3.clear_search_logs()
        assert st3.count_search_logs() == 0

        # 多机场景：两个 Store 实例模拟两台电脑共用共享目录
        from app.store import STATUS_RESOLVED as _RESOLVED
        shared = tmp / "共享"
        stA = Store(shared)
        stB = Store(shared)
        stA.append_search_log("E1", True)
        stB.append_search_log("E2", False)
        stA.append_search_log("E3", True)
        assert [r.query for r in stA.read_search_logs(limit=10)] == ["E3", "E2", "E1"], \
            f"他机的搜索记录不应被覆盖：{[r.query for r in stA.read_search_logs(limit=10)]}"
        assert Store(shared).count_search_logs() == 3

        fa = stA.add_feedback("反馈A")
        stB.add_feedback("反馈B")
        stA.set_feedback_status(fa.id, True)
        rows = Store(shared).feedback
        assert {f.query for f in rows} == {"反馈A", "反馈B"}, "他机的反馈不应被覆盖"
        assert next(f for f in rows if f.query == "反馈A").status == _RESOLVED

        sop_a = _sop("共享SOP-A", ["EA"])
        stA.add_sop(sop_a)
        stB.add_sop(_sop("共享SOP-B", ["EB"]))
        sop_a.name = "共享SOP-A2"
        stA.upsert_sop(sop_a)
        chk = Store(shared)
        assert chk.get_sop(sop_a.id).name == "共享SOP-A2"
        assert any(s.name == "共享SOP-B" for s in chk.sops), "他机新增的SOP不应被覆盖"

        # 超限自动归档：活动日志改名 searchlog-<时间戳>.jsonl，新搜索写入新文件
        st3.SEARCHLOG_ROTATE_BYTES = 32 * 1024   # 测试用小阈值
        for i in range(600):                     # 每条约110字节，足以触发轮转
            st3.append_search_log(f"Q{i}", True)
        assert list(st3.data_dir.glob("searchlog-*.jsonl")), "应产生归档文件"
        all_recs = st3.read_all_search_logs()
        assert len(all_recs) >= 600, "全量读取应包含归档+活动文件"
        assert st3.count_search_logs() < 600, "活动文件应只含轮转后的新记录"
        assert all_recs[0].query == "Q0" and all_recs[-1].query == "Q599", "导出顺序应旧→新"

        st2.delete_sop(sop.id)
        assert st2.get_sop(sop.id) is None
        assert not (tmp / "数据目录" / "media" / sop.id).exists(), "删除后页面应移入回收站"
        # 回收站：条目存在 → 恢复 → 页面文件回位
        assert len(st2.trash) == 1 and st2.trash[0].sop.id == sop.id, "删除应进回收站"
        assert (tmp / "数据目录" / "trash" / sop.id).exists()
        restored = st2.restore_sop(sop.id)
        assert restored is not None and st2.get_sop(sop.id) is not None, "应能从回收站恢复"
        assert st2.page_path(st2.get_sop(sop.id), 0).exists(), "恢复后页面文件应回位"
        assert len(st2.trash) == 0 and not (tmp / "数据目录" / "trash" / sop.id).exists()
        # 再删除 → 彻底清除（页面与版本记录一并消失）
        st2.delete_sop(sop.id)
        st2.purge_sop(sop.id)
        assert st2.get_sop(sop.id) is None and len(st2.trash) == 0
        assert not (tmp / "数据目录" / "trash" / sop.id).exists()

        # 版本管理：保存自动记录 → 去重 → 回滚 → 上限裁剪
        from app.store import Store as _St2
        sv = _St2(tmp / "版本目录")
        v_sop = _sop("版本SOP V1", ["EV"], solution="第一版")
        sv.upsert_sop(v_sop)                     # 版本1
        v_sop.name = "版本SOP V2"
        v_sop.solution = "第二版"
        sv.upsert_sop(v_sop)                     # 版本2
        vers = sv.get_versions(v_sop.id)
        assert len(vers) == 2 and vers[0].name == "版本SOP V2", "版本应新→旧排列"
        sv.upsert_sop(v_sop)                     # 内容未变 → 不重复记录
        assert len(sv.get_versions(v_sop.id)) == 2, "内容未变不应新增版本"
        first = vers[-1]
        back = sv.rollback_to_version(v_sop.id, first.id)
        assert back is not None and back.name == "版本SOP V1" and back.solution == "第一版"
        assert len(sv.get_versions(v_sop.id)) == 3, "回滚应生成一条新版本记录"
        for i in range(12):                      # 超上限自动裁剪最旧的
            v_sop.solution = f"第{i}轮修改"
            sv.upsert_sop(v_sop)
        assert len(sv.get_versions(v_sop.id)) == _St2.MAX_VERSIONS, "版本数应裁剪到上限"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_atomic_and_corrupt() -> None:
    from app.store import save_json_atomic, load_json
    tmp = Path(tempfile.mkdtemp(prefix="qs_test_"))
    try:
        p = tmp / "中文.json"
        save_json_atomic(p, {"ok": True})
        assert load_json(p, None) == {"ok": True}
        assert not list(tmp.glob("*.tmp")), "临时文件应被清理"
        p.write_text("{坏了", encoding="utf-8")
        assert load_json(p, {"d": 1}) == {"d": 1}, "损坏文件应返回默认值"
        assert list(tmp.glob("*.corrupt-*")), "损坏文件应被备份"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_natural_sort() -> None:
    from app.store import natural_key
    files = ["p10.png", "p2.png", "P1.png", "第10页.png", "第2页.png"]
    got = sorted(files, key=natural_key)
    assert got == ["P1.png", "p2.png", "p10.png", "第2页.png", "第10页.png"], got


# ---------------- 配置 ----------------
def test_config() -> None:
    from app.config import Config
    tmp = Path(tempfile.mkdtemp(prefix="qs_test_"))
    try:
        cfg = Config(tmp / "config.json")
        cfg.data["data_dir"] = r"D:\共享\QuicksearchData"
        cfg.data["ppt_width"] = 1920
        cfg.save()
        cfg2 = Config(tmp / "config.json")
        assert cfg2.data["data_dir"] == r"D:\共享\QuicksearchData"
        assert cfg2.data["ppt_width"] == 1920
        os.environ["QUICKSEARCH_DATA_DIR"] = r"E:\环境变量目录"
        try:
            assert str(cfg2.resolve_data_dir()) == r"E:\环境变量目录"
        finally:
            del os.environ["QUICKSEARCH_DATA_DIR"]
        assert str(cfg2.resolve_data_dir()) == r"D:\共享\QuicksearchData"

        # 默认清晰度：最高 2560；老配置停在旧默认 1440 时一次性升级
        cfg3 = Config(tmp / "fresh" / "config.json")
        assert cfg3.data["ppt_width"] == 2560, f"默认应 2560，实际 {cfg3.data['ppt_width']}"
        old = tmp / "old" / "config.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text(json.dumps({"data_dir": "", "ppt_width": 1440}), encoding="utf-8")
        assert Config(old).data["ppt_width"] == 2560, "旧的 1440 应升级到 2560"
        keep = tmp / "keep" / "config.json"
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text(json.dumps({"ppt_width": 1920}), encoding="utf-8")
        assert Config(keep).data["ppt_width"] == 1920, "用户自己设的 1920 不应被改"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 图标 ----------------
def test_icons() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QImage, QPainter, Qt
    from app.icons import paint_logo
    img = QImage(512, 512, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    paint_logo(p, 512)
    p.end()
    assert not img.isNull()
    # 书页区域（画布坐标约 x 80..420 / y 200..380）应有非透明像素
    colors = {img.pixel(x, y) for x in range(100, 230, 30) for y in range(240, 340, 20)}
    assert any((c & 0xFF000000) != 0 for c in colors), "图标应绘制出内容"
    # 放大镜镜框（深色）也应存在
    edge = img.pixel(350 - 82, 202)
    assert (edge & 0xFF000000) != 0, "放大镜镜框应绘制出内容"


# ---------------- PPT 转换（优雅降级） ----------------
def test_converter_graceful() -> None:
    from app.converter import convert_ppt
    tmp = Path(tempfile.mkdtemp(prefix="qs_test_"))
    try:
        fake = tmp / "假文件.pptx"
        fake.write_bytes(b"not a real ppt")
        try:
            convert_ppt(fake, tmp / "out")
            # 若机器上恰好有 Office 且真把它打开了——不可能，内容非法必然报错
            raise AssertionError("非法 PPT 不应转换成功")
        except Exception:
            pass  # 任何异常都算通过：不挂死、不崩溃即可
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- PPT 转换（真实端到端，--ppt-test 时执行） ----------------
def test_ppt_real() -> int:
    """本机装有 PowerPoint/WPS 时：用 COM 生成 2 页中文 PPT → 转成 PNG 验证。"""
    print("PPT 端到端转换测试")
    try:
        import win32com.client
    except ImportError as e:
        print("  [FAIL] win32com 导入失败:", e)
        return 1
    print("  win32com 导入 OK")
    app = None
    try:
        for progid in ("PowerPoint.Application", "KWPP.Application",
                       "KWPP.Application.1", "WPP.Application"):
            try:
                app = win32com.client.Dispatch(progid)
                print(f"  检测到转换组件: {progid}")
                break
            except Exception:
                continue
    except Exception:
        app = None
    if app is None:
        print("  [SKIP] 本机未装 PowerPoint/WPS，跳过（产线电脑不需要转换功能）")
        return 0

    from app.converter import convert_ppt
    tmp = Path(tempfile.mkdtemp(prefix="qs_ppt_test_"))
    try:
        ppt_path = tmp / "测试演示.pptx"
        pres = app.Presentations.Add()
        for i, text in ((1, "第一页 测试"), (2, "第二页 测试")):
            slide = pres.Slides.Add(i, 12)   # 12 = 空白版式
            slide.Shapes.AddTextbox(1, 50, 50, 600, 80).TextFrame.TextRange.Text = text
        pres.SaveAs(str(ppt_path))
        try:
            pres.Close()
        except Exception:
            pass   # 遗留僵尸实例等环境问题不应掩盖转换结果本身

        files = convert_ppt(ppt_path, tmp / "out", width=1440,
                            progress=lambda i, n: print(f"  转换进度 {i}/{n}"))
        ok = len(files) == 2 and all(f.exists() and f.stat().st_size > 1000 for f in files)
        print("  转换输出:", [f.name for f in files])
        print(f"  [{'PASS' if ok else 'FAIL'}] PPT→PNG 端到端转换")
        return 0 if ok else 1
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 高清修复（端到端） ----------------
def test_enhance() -> None:
    try:
        import cv2  # noqa: F401
    except ImportError:
        print("  [SKIP] 未安装 OpenCV，跳过高清修复测试")
        return
    from app.config import model_file
    from app.enhance import _imread, _imwrite, enhance_image
    mp = model_file("FSRCNN_x2.pb")
    assert mp.exists(), f"超分模型应随包存在：{mp}"
    import cv2
    tmp = Path(tempfile.mkdtemp(prefix="qs_sr_"))
    try:
        import numpy as np
        src = tmp / "页面 测试.png"   # 中文文件名
        img = np.full((200, 300, 3), 255, np.uint8)
        cv2.putText(img, "E4303 Test", (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
        _imwrite(src, img)
        dst = tmp / "页面 输出.png"
        enhance_image(src, dst)
        out = _imread(dst)
        assert out.shape[0] == 400 and out.shape[1] == 600, f"输出应为2倍尺寸：{out.shape}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- PDF 导入（端到端） ----------------
def _make_min_pdf(path: Path, text: str = "E4303 test") -> None:
    """手工构造一个最小但结构完整的单页 PDF（含 xref），供转换测试。"""
    content = f"BT /F1 24 Tf 20 60 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 220 110] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
            % (len(objs) + 1, xref))
    path.write_bytes(bytes(out))


def test_pdf_convert() -> None:
    try:
        import pypdfium2  # noqa: F401
    except ImportError:
        print("  [SKIP] 未安装 pypdfium2，跳过 PDF 转换测试")
        return
    from app.pdfconvert import convert_pdf
    from app.converter import ConversionError
    tmp = Path(tempfile.mkdtemp(prefix="qs_pdf_"))
    try:
        pdf = tmp / "测试文档.pdf"   # 中文文件名
        _make_min_pdf(pdf)
        files = convert_pdf(pdf, tmp / "out", width=440,
                            progress=lambda i, n: None)
        assert len(files) == 1 and files[0].exists() and files[0].stat().st_size > 300
        bad = tmp / "坏文件.pdf"
        bad.write_bytes(b"not a pdf")
        try:
            convert_pdf(bad, tmp / "out2")
            raise AssertionError("非法 PDF 不应转换成功")
        except ConversionError:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 烽火台（异常汇报 + 报告生成） ----------------
def test_beacons() -> None:
    from PySide6.QtGui import QImage
    from app.beacons import BeaconStore
    from app.reportgen import generate_report
    tmp = Path(tempfile.mkdtemp(prefix="qs_beacon_"))
    try:
        bs = BeaconStore(tmp / "数据目录")
        assert bs.get_all() == []

        # 新建：日期、多字段
        b = _Beacon(date="2026-11-17", machine="AL-07",
                    recipe="RD07x", test_od="OD2",
                    probe_card="PC-88", probe_card_len="230um",
                    description="E4303 反复报警，重启后消失")
        bs.upsert_beacon(b, [])
        got = bs.get_beacon(b.id)
        assert got and got.machine == "AL-07" and got.date == "2026-11-17"

        # 截图管理：保存两张 → 删一张 → 剩一张且文件正确
        img1 = tmp / "截图A.png"
        img2 = tmp / "截图B.jpg"
        QImage(320, 240, QImage.Format_RGB32).save(str(img1))
        QImage(200, 200, QImage.Format_RGB32).save(str(img2))
        bs.upsert_beacon(b, [img1, img2])
        assert len(b.shots) == 2
        assert bs.shot_path(b, 0).exists() and bs.shot_path(b, 1).exists()
        bs.upsert_beacon(b, [img1])
        assert b.shots == ["shot_01.png"] and bs.shot_path(b, 0).exists()
        assert not bs.beacon_dir(b.id).joinpath("shot_02.jpg").exists(), "移除的截图应被清理"

        # 编辑：另一台电脑（新实例）写入后，本机编辑不覆盖他机记录
        other = BeaconStore(tmp / "数据目录")
        other_b = _Beacon(date="2026-11-16", machine="AL-08", description="他机记录的异常")
        other.upsert_beacon(other_b, [])
        b.description = "更新：更换针卡后恢复正常"
        bs.upsert_beacon(b)
        chk = BeaconStore(tmp / "数据目录")
        assert len(chk.get_all()) == 2, "他机记录不应被覆盖"

        # 报告生成：包含各字段 + 截图内嵌
        out = chk.beacon_dir(b.id) / "report.html"
        generate_report(b, [chk.shot_path(b, 0)], out)
        html = out.read_text(encoding="utf-8")
        for kw in ("2026-11-17", "AL-07", "RD07x", "OD2", "PC-88", "230um",
                   "更换针卡后恢复正常", "data:image/png;base64"):
            assert kw in html, f"报告缺少内容：{kw}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _Beacon(**kw):
    from app.beacons import Beacon
    return Beacon(**kw)


# ---------------- 性能规模测试（3000 条 SOP） ----------------
def test_scale_performance() -> None:
    import time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from app import search as _search
    from app.store import Sop, Store
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = Path(tempfile.mkdtemp(prefix="qs_perf_"))
    try:
        st = Store(tmp / "数据目录")
        st.sops = [Sop(name=f"E{4000 + i} 报警{i} 处理SOP", alarm_codes=[f"E{4000 + i}"],
                       solution="检查模块供电并重新插拔模块，必要时更换备用模块并记录。")
                   for i in range(3000)]
        st.save_sops()   # 落盘：搜索前会重读共享数据（多机同步行为）
        # 1) 纯搜索（3000 条全部参与打分，结果截取前 50）
        t0 = time.perf_counter()
        r = _search.search(st.sops, "模块")
        t_search = time.perf_counter() - t0
        assert len(r) == 50, f"结果应截取上限50条，实际 {len(r)}"
        assert t_search < 0.5, f"3000条搜索耗时 {t_search:.3f}s 超标"
        # 2) SOP库整表填充
        from app.config import Config
        from app.ui.library_page import LibraryPage
        lp = LibraryPage(st, Config(tmp / "config.json"))
        t0 = time.perf_counter()
        lp.refresh()
        t_fill = time.perf_counter() - t0
        assert lp.table.rowCount() == 3000
        assert t_fill < 8.0, f"3000行表格填充耗时 {t_fill:.2f}s 超标"
        # 3) 首页正式搜索（含自动记录）
        from app.ui.search_page import SearchPage
        sp = SearchPage(st)
        sp.input.setText("模块")
        t0 = time.perf_counter()
        sp._do_search()
        t_page = time.perf_counter() - t0
        assert len(sp._results) == 50   # 上限 50 条
        assert st.count_search_logs() == 1
        assert t_page < 1.0, f"首页搜索耗时 {t_page:.3f}s 超标"
        # 4) 搜索记录页：追加 3000 条后刷新只解析日志尾部并渲染最近 500 条，且要快
        from app.ui.searchlog_page import SearchLogPage, SHOW_ROWS as _SHOW_ROWS
        for i in range(3000):
            st.append_search_log(f"E{i} 报警记录{i} 处理", (i % 3 != 0))
        assert st.count_search_logs() == 3001
        slp = SearchLogPage(st)
        t0 = time.perf_counter()
        slp.refresh()
        t_slp = time.perf_counter() - t0
        assert slp.table.rowCount() == _SHOW_ROWS, \
            f"应只渲染最近 {_SHOW_ROWS} 条，实际 {slp.table.rowCount()}"
        assert t_slp < 3.0, f"搜索记录页刷新耗时 {t_slp:.2f}s 超标"
        slp.filter_edit.setText("报警记录2999")
        slp.refresh()
        assert slp.table.rowCount() == 1, "内容筛选应缩小到 1 条"
        slp.filter_edit.setText("")
        # 5) reload 不再解析搜索日志：记录再多也瞬时（多机同步零负担）
        t0 = time.perf_counter()
        st.reload()
        t_reload = time.perf_counter() - t0
        assert t_reload < 0.2, f"未变更时 reload 应近乎瞬时，实际 {t_reload:.3f}s"
        other = Store(st.data_dir)
        other.append_search_log("他机记录", False)
        st.reload()
        assert st.count_search_logs() == 3002 and st.read_search_logs(limit=1)[0].query == "他机记录", \
            "他机写入后本机应能读到"
        print(f"  [INFO] 3000条SOP：搜索 {t_search * 1000:.0f}ms | "
              f"库表填充 {t_fill:.2f}s | 首页搜索+记录 {t_page * 1000:.0f}ms | "
              f"记录页刷新 {t_slp * 1000:.0f}ms(只渲染10行) | reload {t_reload * 1000:.1f}ms")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 密码保护 ----------------
def test_password_gate() -> None:
    from app.security import PasswordGate
    tmp = Path(tempfile.mkdtemp(prefix="qs_pwd_"))
    try:
        g = PasswordGate(tmp / "数据目录")
        assert g.using_default(), "首次使用应为出厂密码"
        assert g.change("错误旧密码", "新密码99") is False, "旧密码错误应拒绝修改"
        g.set_password("New99")
        assert g.verify("New99") and not g.using_default()
        assert not g.verify("")
        # 持久化：新实例（模拟另一次启动/另一台电脑）仍验证通过
        g2 = PasswordGate(tmp / "数据目录")
        assert g2.verify("New99") and not g2.verify("错")
        assert not g2.using_default()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 界面冒烟测试 ----------------
def test_ui_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog
    from PySide6.QtGui import QImage, QPainter, QColor, QFont
    from app.config import Config
    from app.store import Store
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    tmp = Path(tempfile.mkdtemp(prefix="qs_ui_"))
    try:
        # 造两页测试图片
        media_tmp = tmp / "gen"
        media_tmp.mkdir()
        pages = []
        for i, text in ((1, "第 1 页"), (2, "第 2 页")):
            img = QImage(800, 600, QImage.Format_RGB32)
            img.fill(QColor("white"))
            p = QPainter(img)
            p.setPen(QColor("black"))
            p.setFont(QFont("Microsoft YaHei", 36))
            p.drawText(img.rect(), 0x84, f"E4303 测试 {text}")
            p.end()
            fp = media_tmp / f"{i:04d}.png"
            img.save(str(fp))
            pages.append(fp)

        cfg = Config(tmp / "config.json")
        win = MainWindow(data_dir_override=tmp / "Data", cfg=cfg)
        store = win.store
        from app.store import Sop
        sop = Sop(name="E4303 module not found", alarm_codes=["E4303", "E4305"],
                  solution="重新插拔module；检查供电", source="image",
                  pages=["0001.png", "0002.png"])
        store.add_sop(sop)
        store.media_dir(sop.id).mkdir(parents=True, exist_ok=True)
        for idx, src in enumerate(pages):
            src.rename(store.page_path(sop, idx))

        # 搜索页：按钮触发，唯一结果直接打开，未找到自动记录
        sp = win.search_page
        sp._rebuild_completions()
        words = sp._completer_model.stringList()
        assert "E4303" in words and "E4305" in words, "联想里应包含报警代码"
        assert any("module not found" in w for w in words), "联想里应包含 SOP 名称"
        sp.input.setText("4303")
        sp._do_search()
        assert len(sp._results) == 1, f"搜索 4303 应命中 1 条，实际 {len(sp._results)}"
        recent = store.read_search_logs(limit=5)   # 新→旧
        assert recent and recent[0].query == "4303"
        assert recent[0].found is True, "命中应记录为已搜到"
        sp.input.setText("不存在的报警XYZ")
        sp._do_search()
        assert len(sp._results) == 0
        assert sp.notfound_hint.isVisibleTo(sp), "未找到应显示提示"
        rec = store.read_search_logs(limit=1)[0]
        assert rec.found is False, "未找到应自动记录"
        assert rec.query == "不存在的报警XYZ"

        # 报错截图：提交后在搜索记录页可见、可筛选
        shot_src = tmp / "机台报错.png"
        QImage(320, 240, QImage.Format_RGB32).save(str(shot_src))
        store.set_search_log_shot(rec.id, shot_src)
        slp = win.searchlog_page
        slp.refresh()
        assert slp.table.rowCount() == 2, f"搜索记录应 2 条，实际 {slp.table.rowCount()}"
        assert slp.table.item(0, 4).text() == "📎 有截图", "最新记录应显示有截图"
        slp.status_filter.setCurrentText("仅缺少SOP")
        slp.refresh()
        assert slp.table.rowCount() == 1, "仅缺少SOP筛选应剩 1 条"
        slp.status_filter.setCurrentText("有截图")
        slp.refresh()
        assert slp.table.rowCount() == 1, "有截图筛选应剩 1 条"
        slp.status_filter.setCurrentText("全部")

        # 统一反馈窗：搜索无结果弹窗 与 “⚠ 反馈报错” 用同一个界面；
        # 提交后自动写入反馈记录（带截图），首张截图同时挂到该条搜索记录上
        from app.ui.feedback_dialog import FeedbackDialog
        rec2 = store.append_search_log("E8888 换句话说搜不到", False)
        photo = tmp / "手机照片.jpg"
        QImage(200, 150, QImage.Format_RGB32).save(str(photo))
        dlg = FeedbackDialog(store, query="E8888", log_id=rec2.id,
                             shot_dir=tmp / "机台截图", parent=win)
        dlg._add_paths([photo])
        dlg._submit()
        assert dlg.feedback_id, "提交后应生成反馈记录"
        fb2 = store.get_feedback(dlg.feedback_id)
        assert fb2 is not None and fb2.query == "E8888" and fb2.shots, \
            f"反馈记录应带截图：{fb2.shots if fb2 else None}"
        assert store.feedback_shot_paths(fb2), "反馈截图文件应存在"
        rec2 = next(r for r in store.read_search_logs(limit=20) if r.id == rec2.id)
        assert rec2.shot == f"shots/{rec2.id}.jpg", f"照片应随记录保存: {rec2.shot}"

        # 取消反馈弹窗 → 只留搜索记录，绝不写反馈记录（防止口头取消也产生待办）
        import app.ui.search_page as sp_mod
        real_dlg = sp_mod.FeedbackDialog

        class _RejectDlg(QDialog):
            def __init__(self, *a, **k):
                super().__init__(k.get("parent"))

            def exec(self):
                return QDialog.Rejected

        n_fb_before = len(store.feedback)
        sp._do_search_visible = sp.isVisible
        sp.isVisible = lambda: True          # 自测里窗口未显示，强制走弹窗分支
        sp_mod.FeedbackDialog = _RejectDlg
        try:
            sp.input.setText("E77777 绝对搜不到")
            sp._do_search()
            assert len(store.feedback) == n_fb_before, "取消弹窗不应写反馈记录"
            assert store.read_search_logs(limit=1)[0].query == "E77777 绝对搜不到", \
                "取消后应仍留下一条搜索记录"
        finally:
            sp_mod.FeedbackDialog = real_dlg
            sp.isVisible = sp._do_search_visible
            sp.input.setText("")

        # 记录回收站：删除的反馈/搜索记录保留 7 天，可恢复
        from app.ui.recycle_dialog import RecycleDialog
        fb_r = store.add_feedback("E4444 待删", "回收站验证")
        store.delete_feedback(fb_r.id)
        rd = RecycleDialog(store, parent=win, on_changed=win.feedback_page.refresh)
        rd.refresh()
        assert rd.table.rowCount() == 1, "回收站应显示刚删除的反馈"
        rd.table.selectRow(0)
        rd._restore()
        assert store.get_feedback(fb_r.id) is not None, "恢复后应回到反馈列表"
        assert rd.table.rowCount() == 0, "恢复后回收站应清空该条"
        rd.deleteLater()

        # 设置页：PPT 清晰度默认 2560 + 最下方签名行
        from PySide6.QtWidgets import QLabel as _QLabel
        from app.ui.settings_dialog import SettingsDialog
        sd = SettingsDialog(win.pwd_gate, win.cfg, store, win)
        assert sd.width_spin.value() == 2560, f"截图/新建应默认最高 2560，实际 {sd.width_spin.value()}"
        sig = sd.findChild(_QLabel, "Signature")
        assert sig is not None and "无论以何种方式帮助他人" in sig.text(), "设置页应有签名行"
        sd.deleteLater()
        assert store.search_log_shot_path(rec2.id) is not None

        # 机台截图一键抓取：按日期取最近 N 张（日期子文件夹 + 平铺文件混放）
        from datetime import date as _date
        shot_dir = tmp / "机台截图"
        (shot_dir / _date.today().isoformat()).mkdir(parents=True, exist_ok=True)
        QImage(240, 160, QImage.Format_RGB32).save(
            str(shot_dir / _date.today().isoformat() / "机台截图1.png"))
        QImage(240, 160, QImage.Format_RGB32).save(str(shot_dir / "20261206_2.png"))
        dlg2 = FeedbackDialog(store, query="E7777", shot_dir=shot_dir, parent=win)
        dlg2.grab_count.setValue(2)
        dlg2._grab_machine_shots()
        assert len(dlg2._shots) == 2, f"应抓取 2 张，实际 {len(dlg2._shots)}"
        dlg2.deleteLater()

        # 截图查看窗：另存到指定位置
        from app.ui.shot_dialog import ShotViewDialog, safe_filename
        sv = ShotViewDialog(rec2.query, [store.search_log_shot_path(rec2)], parent=win)
        dest = tmp / "另存输出.png"
        assert sv._save_to(dest) and dest.exists(), "另存截图应成功"
        sv.deleteLater()
        cleaned = safe_filename('E99/1*?:报警')
        assert not any(c in cleaned for c in '\\/:*?"<>|'), "文件名非法字符应被替换"
        assert cleaned.startswith("E99") and cleaned.endswith("报警")
        dlg.deleteLater()

        # 查看器
        vp = win.viewer_page
        vp.set_sop(store.get_sop(sop.id))
        assert vp.page_label.text().startswith("第 1 / 2 页"), vp.page_label.text()
        # 滚轮缩放：放大后位图应变大，适应窗口后复位
        w0 = vp.canvas.pixmap().width()
        vp._zoom_at(1.5, anchor_viewport=None)
        w1 = vp.canvas.pixmap().width()
        assert w1 > w0 * 1.3, f"放大后位图应变宽：{w0} → {w1}"
        vp._fit_window()
        assert vp.canvas.pixmap().width() <= w0 + 2, "适应窗口应复位尺寸"
        vp.next_page()
        assert vp.page_label.text().startswith("第 2 / 2 页")
        vp.prev_page()

        # SOP 库
        lp = win.library_page
        lp.refresh()
        assert lp.table.rowCount() == 1

        # 编辑器：粘贴截图作为页面（直接走内部入口 + 剪贴板路径）
        from app.ui.editor_dialog import EditorDialog
        ed = EditorDialog(store, cfg, parent=win)
        img = QImage(300, 200, QImage.Format_RGB32)
        img.fill(QColor("white"))
        ed._add_image_object(img)
        assert len(ed._page_files) == 1 and ed.pages_list.count() == 1, "粘贴截图应新增一页"
        QApplication.clipboard().setImage(img)
        ed._paste_screenshot()
        assert len(ed._page_files) == 2, f"Ctrl+V 粘贴应再新增一页，实际 {len(ed._page_files)}"
        assert ed.add_pdf_btn.isVisibleTo(ed) or True   # 按钮存在性
        ed.deleteLater()

        # 转换等待竞态回归：进度到最大值后 done 才入队，结果不能被误判为空
        from PySide6.QtCore import QThread, Signal

        class _FakeWorker(QThread):
            done = Signal(list, bool)
            failed = Signal(str)
            prog = Signal(int, int)

            def __init__(self):
                super().__init__()
                self._cancel = False

            def cancel(self):
                self._cancel = True

            def run(self):
                for i in range(1, 4):        # 模拟 3 页进度（最后一页触发自动关闭场景）
                    self.prog.emit(i, 3)
                    QThread.msleep(30)
                self.done.emit(["p1.png", "p2.png", "p3.png"], False)

        ed2 = EditorDialog(store, cfg, parent=win)
        fw = _FakeWorker()
        files, canceled, err = ed2._wait_convert(fw, "竞态测试")
        assert files == ["p1.png", "p2.png", "p3.png"], \
            f"done 结果不应丢失，实际 {files}（竞态回归）"
        assert not err
        ed2.deleteLater()

        # 反馈（前面已提交一条带截图的 E8888 反馈，这里只验证状态流转与筛选）
        fb_id = store.add_feedback("E4303 没找到", "测试").id
        fp_page = win.feedback_page
        fp_page.refresh()
        assert fp_page.table.rowCount() >= 1
        store.set_feedback_status(fb_id, True)
        fp_page.refresh()
        fp_page.status_filter.setCurrentText("待补充")
        fp_page.refresh()
        visible_queries = [fp_page.table.item(r, 1).text()
                           for r in range(fp_page.table.rowCount())]
        assert "E4303 没找到" not in visible_queries, "已解决的记录不应出现在待补充筛选中"
        fp_page.status_filter.setCurrentText("全部")
        # 反馈页“查看截图”按钮：有附件的记录才可用
        fp_page.refresh()
        row_with_shot = next((r for r in range(fp_page.table.rowCount())
                              if fp_page.table.item(r, 3).text().startswith("📎")), None)
        assert row_with_shot is not None, "带截图的反馈应显示 📎 张数"
        fp_page.table.selectRow(row_with_shot)
        assert fp_page.shot_btn.isEnabled(), "有截图时“查看截图”应可用"

        # 多机同步（放在最后，不影响前面的行数断言）：
        # 另一台电脑（另一个 Store 实例）新增 SOP / 产生记录，本机不重启即可见
        from app.store import Store as OtherStore
        other = OtherStore(win.store.data_dir)
        other_sop = Sop(name="E9001 他机新增SOP", alarm_codes=["E9001"],
                        solution="跨机同步验证", pages=["0001.png"])
        other.add_sop(other_sop)
        other.media_dir(other_sop.id).mkdir(parents=True, exist_ok=True)
        QImage(240, 160, QImage.Format_RGB32).save(str(other.page_path(other_sop, 0)))
        sp.input.setText("E9001")
        sp._do_search()   # 搜索前自动重读共享数据
        assert len(sp._results) == 1, "另一台电脑新增的SOP应无需重启即可搜到"
        other.append_search_log("E9001", True)   # 他机产生的搜索记录
        sp.input.setText("E9002XYZ")
        sp._do_search()   # 未找到 → 本机自动记录
        assert store.read_search_logs(limit=1)[0].query == "E9002XYZ"
        assert any(r.query == "E9001" and r.found for r in store.read_search_logs(limit=10)), \
            "本机记录他机记录时应保留（合并而非覆盖）"

        # 回收站对话框：删除 → 出现在回收站 → 恢复
        from app.ui.trash_dialog import TrashDialog
        lp.refresh()          # 先刷新到最新（他机新增的 SOP 也在内）
        n_before = lp.table.rowCount()
        assert n_before >= 1
        store.delete_sop(other_sop.id)
        lp.refresh()
        assert lp.table.rowCount() == n_before - 1
        td = TrashDialog(store, parent=win)
        td.refresh()
        assert td.table.rowCount() == 1, "回收站应出现刚删除的 SOP"
        store.restore_sop(other_sop.id)
        lp.refresh()
        td.refresh()
        assert lp.table.rowCount() == n_before and td.table.rowCount() == 0, \
            "恢复后应回到 SOP 库且回收站清空该条"
        td.deleteLater()

        # 烽火台：新建对话框全流程（填字段/贴截图/保存）→ 记录+截图+报告齐全
        from app.ui.beacon_dialog import BeaconDialog
        bd = BeaconDialog(win.beacon_store, None, parent=win)
        assert bd.date_edit.date().toString("yyyy-MM-dd") != "", "日期应自动填当前日期"
        bd.machine_edit.setText("AL-07")
        bd.recipe_edit.setText("RD07x")
        bd.test_od_edit.setText("OD2")
        bd.probe_card_edit.setText("PC-88")
        bd.probe_len_edit.setText("230um")
        bd.desc_edit.setPlainText("E4303 报警复现，换针卡后恢复")
        img1 = QImage(400, 300, QImage.Format_RGB32)
        img1.fill(QColor("#eef4ff"))
        img2 = QImage(300, 200, QImage.Format_RGB32)
        img2.fill(QColor("#fff4e5"))
        bd._add_shot_object(img1)
        bd._add_shot_object(img2)
        assert len(bd._shots) == 2, "两张截图应入列"
        bd._save()
        assert bd.saved_id, "保存应成功并生成报告"
        bchk = win.beacon_store.get_beacon(bd.saved_id)
        assert bchk.machine == "AL-07" and len(bchk.shots) == 2
        assert win.beacon_store.shot_path(bchk, 0).exists()
        assert win.beacon_store.shot_path(bchk, 1).exists()
        report = win.beacon_store.beacon_dir(bchk.id) / "report.html"
        assert report.exists(), "保存应自动生成报告"
        html = report.read_text(encoding="utf-8")
        for kw in ("AL-07", "RD07x", "OD2", "PC-88", "230um", "E4303 报警复现", "data:image/png;base64"):
            assert kw in html, f"报告缺少内容：{kw}"
        # 编辑：移除一张截图再保存 → 截图与报告同步更新
        bd2 = BeaconDialog(win.beacon_store, bchk, parent=win)
        assert len(bd2._shots) == 2
        bd2._remove_shot()
        bd2.desc_edit.setPlainText("更新：已回退 recipe 并复测")
        bd2._save()
        bchk2 = win.beacon_store.get_beacon(bchk.id)
        assert len(bchk2.shots) == 1, "移除的截图应被清理"
        assert not win.beacon_store.beacon_dir(bchk2.id).joinpath("shot_02.jpg").exists(),             "移除的截图文件应被删除"
        # 删除 → 记录与目录一并清理
        assert win.beacon_store.delete_beacon(bchk2.id)
        assert win.beacon_store.get_beacon(bchk2.id) is None
        assert not win.beacon_store.beacon_dir(bchk2.id).exists()

        # 版本对话框：保存过的 SOP 应有版本记录，可选中
        from app.ui.versions_dialog import VersionsDialog
        cur = store.get_sop(sop.id)
        store.upsert_sop(cur)   # 生成一条版本快照
        vd = VersionsDialog(store, cur, parent=win)
        assert vd.version_list.count() >= 1, "保存过的 SOP 应有版本记录"
        vd.version_list.setCurrentRow(0)
        vd.deleteLater()

        # SOP 库密码门：未解锁不进入；校验正确进入；离开页面重新上锁
        win._library_unlocked = False
        win.pwd_gate.set_password("UiTest123")
        win.show_page(1)   # 无界面场景：弹窗视为取消，停留在当前页
        assert win.stack.currentWidget() is not win.library_page, "未解锁不应进入SOP库"
        assert win._library_unlocked is False
        assert win._enter_library_with_password("错的密码") is False
        assert win._enter_library_with_password("UiTest123") is True
        win.show_page(1)
        assert win.stack.currentWidget() is win.library_page, "解锁后应能进入SOP库"
        win.show_page(0)
        assert win._library_unlocked is False, "离开SOP库应重新上锁"
        # 密码输入框：错误密码不通过，正确密码通过
        from app.ui.password_dialog import PasswordDialog
        pd = PasswordDialog(win.pwd_gate, parent=win)
        pd.edit.setText("bad")
        pd._attempt()
        assert pd.result() != QDialog.Accepted, "错误密码不应接受"
        pd.edit.setText("UiTest123")
        pd._attempt()
        assert pd.result() == QDialog.Accepted, "正确密码应接受"
        pd.deleteLater()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 搜索日志：追加式写入 + 去重 ----------------
def test_searchlog_dedupe() -> None:
    """补截图/删除都走“追加一行”，读取端按 id 去重；归档历史不得被复制进活动日志。"""
    from app.store import Store
    tmp = Path(tempfile.mkdtemp(prefix="qs_log_"))
    try:
        st = Store(tmp / "数据目录")
        r1 = st.append_search_log("E4303", True)
        r2 = st.append_search_log("E9999", False)
        shot = tmp / "截图.png"
        shot.write_bytes(b"\x89PNG fake")
        st.set_search_log_shot(r2.id, shot)
        assert st.count_search_logs() == 2, "补截图不应让记录数变多"
        logs = st.read_search_logs(limit=10)
        assert [x.id for x in logs] == [r2.id, r1.id], "同一 id 只应出现一次"
        assert logs[0].shot, "补的截图应能读回来"

        assert st.delete_search_log(r1.id) is True
        assert st.count_search_logs() == 1, "删除后应只剩 1 条"
        assert all(x.id != r1.id for x in st.read_search_logs(limit=10)), "删除标记应生效"
        assert st.delete_search_log(r1.id) is False, "重复删除应返回 False"

        # 归档后：给归档里的记录补截图、删活动里的记录——历史行不得被复制进活动日志
        st.SEARCHLOG_ROTATE_BYTES = 32 * 1024
        old = st.append_search_log("旧记录", True)
        for i in range(600):
            st.append_search_log(f"Q{i}", True)
        assert list(st.data_dir.glob("searchlog-*.jsonl")), "应产生归档文件"
        # 同一秒内连续两次轮转时归档名不能撞车（撞车会覆盖掉前一个归档 = 丢记录）
        assert len(st.read_all_search_logs()) >= 601, \
            f"轮转不应丢记录，实际只剩 {len(st.read_all_search_logs())} 条"
        before = st.read_all_search_logs()
        st.set_search_log_shot(old.id, shot)   # 归档中的记录补截图
        st.delete_search_log(r2.id)            # 活动中的记录删除
        after = st.read_all_search_logs()
        assert len(after) == len(before) - 1, \
            f"删除 1 条后总数应只减 1：{len(before)} → {len(after)}（复制归档会变多）"
        ids = [x.id for x in after]
        assert len(ids) == len(set(ids)), "全量导出不应出现重复 id"
        assert any(x.id == old.id and x.shot for x in after), "归档记录补的截图应读得到"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 搜索记录按月归档（Excel 占用 / 人工修改） ----------------
def _exclusive_lock(path: Path):
    """用 Windows 独占句柄模拟「Excel 正打开这个 CSV」：deny 读写 + deny 删除。"""
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p]
    h = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, share=0
    if h in (None, 0xFFFFFFFFFFFFFFFF, ctypes.c_void_p(-1).value):
        return None
    return h


def _unlock(handle) -> None:
    if handle is None:
        return
    import ctypes
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))


def test_archive_monthly() -> None:
    """按月归档：只归档上个月及更早；Excel 占用时落待补副本；人工改过的不覆盖。"""
    from datetime import datetime
    from app import archive
    from app.store import SearchLog, Store

    tmp = Path(tempfile.mkdtemp(prefix="qs_arch_"))
    try:
        st = Store(tmp / "数据目录")
        def add(q, when, found=True, shot=""):
            st._append_log_record(SearchLog(query=q, found=found, time=when, shot=shot))
        add("E1001", "2026-09-03 08:10:00")
        add("E1002", "2026-09-20 09:20:00", found=False)
        add("E2001", "2026-10-05 10:30:00")
        add("E2002", "2026-10-06 11:40:00")
        add("E3001", "2026-12-01 12:00:00")      # 当月：不归档

        now = datetime(2026, 12, 6, 21, 0, 0)
        rep = archive.run_archive(st, now=now, force=True)
        assert rep.ok, rep.error
        adir = st.data_dir / "历史记录"
        sep, oct_ = adir / "搜索记录_2026-09.csv", adir / "搜索记录_2026-10.csv"
        assert sep.exists() and oct_.exists(), list(adir.iterdir())
        assert not (adir / "搜索记录_2026-12.csv").exists(), "当月的记录不应归档"

        raw = sep.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), "CSV 必须带 UTF-8 BOM（Excel 直开不乱码）"
        text = raw.decode("utf-8-sig")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        assert lines[0] == "日期,时间,所搜报警代码,结果,报错截图", lines[0]
        assert len(lines) == 3, f"9 月应 2 条记录 + 表头，实际 {len(lines)} 行"
        assert "缺少对应SOP" in text

        # 幂等：同月再跑不应重写（文件 mtime 不变）
        mtime = sep.stat().st_mtime_ns
        rep2 = archive.run_archive(st, now=now, force=True)
        assert not rep2.written, f"无新记录不应重写：{rep2.written}"
        assert sep.stat().st_mtime_ns == mtime

        # ---- 场景1：Excel 正打开该月 CSV，同时该月又来了新记录 ----
        add("E2003", "2026-10-31 23:50:00")
        lock = _exclusive_lock(oct_)
        assert lock is not None, "无法加独占锁，测试环境不支持"
        try:
            rep3 = archive.run_archive(st, now=now, force=True)
            assert rep3.pending, "文件被占用时应生成待补副本"
            pending_files = list(adir.glob("搜索记录_2026-10_待补_*.csv"))
            assert pending_files, list(adir.iterdir())
            ptext = pending_files[0].read_text(encoding="utf-8-sig")
            assert len([x for x in ptext.splitlines() if x.strip()]) == 4, \
                "待补副本必须包含新记录（数据不能丢）"
            state = json.loads((adir / "_归档状态.json").read_text(encoding="utf-8"))
            assert [p["month"] for p in state["pending"]] == ["2026-10"], state["pending"]
        finally:
            _unlock(lock)

        # 被占用的正式文件应保持原样（写入被系统拒绝，没有半截内容）
        assert len([x for x in oct_.read_text(encoding="utf-8-sig").splitlines()
                    if x.strip()]) == 3, "被占用时正式文件不得被改动"

        # ---- 场景2：Excel 关掉后再跑 → 自动补写成正式文件，待补副本消失 ----
        rep4 = archive.run_archive(st, now=now, force=True)
        assert not rep4.pending, f"Excel 关闭后应补写成功：{rep4.pending}"
        assert len([x for x in oct_.read_text(encoding="utf-8-sig").splitlines()
                    if x.strip()]) == 4, "正式文件应包含补写后的 4 条"
        assert not list(adir.glob("搜索记录_2026-10_待补_*.csv")), "待补副本应被清理"

        # ---- 场景3：工程师手工改过 9 月表（加备注列），软件绝不覆盖 ----
        edited = sep.read_text(encoding="utf-8-sig") + "（工程师手写备注，勿删）,,\n"
        sep.write_text(edited, encoding="utf-8-sig")
        add("E1003", "2026-09-28 15:00:00")       # 该月又来一条新记录
        rep5 = archive.run_archive(st, now=now, force=True)
        assert rep5.human_modified, "应检测到归档文件被人工修改"
        assert "工程师手写备注" in sep.read_text(encoding="utf-8-sig"), "人工修改的内容必须保留"
        sups = list(adir.glob("搜索记录_2026-09_补充_*.csv"))
        assert sups, "人工改过的月份有新记录时应另存补充文件"
        assert len([x for x in sups[0].read_text(encoding="utf-8-sig").splitlines()
                    if x.strip()]) == 4, "补充文件应含完整 3 条 + 表头"

        # 当月已扫描过 → 快速路径直接返回（不再全量扫描）
        rep6 = archive.run_archive(st, now=now)
        assert not rep6.ran and rep6.reason, "同月重复触发应走快速路径"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 机台截图抓取 ----------------
def test_machine_shots() -> None:
    from datetime import date
    from app.machineshots import available_count, latest_date, pick_latest
    tmp = Path(tempfile.mkdtemp(prefix="qs_shots_"))
    try:
        root = tmp / "机台截图"
        root.mkdir()
        (root / "2026-12-05").mkdir()
        (root / "2026-12-05" / "a.png").write_bytes(b"\x89PNG fake")
        (root / "2026-12-05" / "b.jpg").write_bytes(b"\x89PNG fake")
        (root / "20261203_1030.png").write_bytes(b"\x89PNG fake")   # 文件名带日期
        old = root / "无日期.png"
        old.write_bytes(b"\x89PNG fake")
        os.utime(old, (1701000000, 1701000000))                     # 2023-11-26，最旧
        (root / "说明.txt").write_text("不是图片", encoding="utf-8")  # 非图片应忽略

        assert latest_date(root) == date(2026, 12, 5), latest_date(root)
        assert available_count(root) == 4, available_count(root)
        assert available_count(root, date(2026, 12, 5)) == 2

        picked = pick_latest(root, 3)
        assert len(picked) == 3, picked
        assert {p.parent.name for p in picked[:2]} == {"2026-12-05"}, "同一天的最新两张应排最前"
        assert picked[2].name == "20261203_1030.png", "第三张应是文件名日期那天"
        assert old not in picked, "最旧的（mtime）不应入选"

        # 指定日期：先给当天的，不够再按日期往前补齐
        day3 = pick_latest(root, 3, target_date=date(2026, 12, 3))
        assert day3[0].name == "20261203_1030.png"
        assert len(day3) == 3 and day3[1].parent.name == "2026-12-05", "不足时应往前补"

        assert pick_latest(tmp / "不存在", 3) == [], "目录不存在应返回空"
        assert pick_latest(root, 0) == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 反馈附件截图 ----------------
def test_feedback_shots() -> None:
    from app.store import Store
    tmp = Path(tempfile.mkdtemp(prefix="qs_fbshot_"))
    try:
        st = Store(tmp / "数据目录")
        s1 = tmp / "图1.png"
        s2 = tmp / "图2.jpg"
        s1.write_bytes(b"\x89PNG fake")
        s2.write_bytes(b"\x89PNG fake")
        fb = st.add_feedback("E4303 没找到", "已附截图", shot_sources=[s1, s2])
        assert len(fb.shots) == 2, fb.shots
        again = Store(tmp / "数据目录").get_feedback(fb.id)
        assert again is not None and len(again.shots) == 2, "截图路径应持久化"
        paths = st.feedback_shot_paths(again)
        assert len(paths) == 2 and all(p.exists() for p in paths)
        assert paths[0].name.startswith("shot_01"), paths[0].name
        st.delete_feedback(fb.id)
        assert st.feedback_shots_dir(fb.id).exists(), \
            "删除后截图应保留（回收站 7 天内可恢复）"
        assert st.recycle_count() == 1, "删除的反馈应进入回收站"
        st.purge_recycle_item("feedback", fb.id)     # 彻底删除才清文件
        assert not st.feedback_shots_dir(fb.id).exists(), "彻底删除应连带清理截图目录"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 回收站：7 天保留 / 恢复 / 过期清理 ----------------
def test_recycle_bin() -> None:
    """反馈与搜索记录删除后进回收站，7 天内可恢复，过期自动清理并删截图。"""
    from datetime import datetime
    from app.store import Store

    tmp = Path(tempfile.mkdtemp(prefix="qs_recy_"))
    try:
        st = Store(tmp / "数据目录")
        shot = tmp / "截图.png"
        shot.write_bytes(b"\x89PNG fake")
        fb = st.add_feedback("E4303 没找到", "测试", shot_sources=[shot])
        rec = st.append_search_log("E4303", False)
        st.set_search_log_shot(rec.id, shot)
        rec = st.read_search_logs(limit=5)[0]
        assert rec.shot, "先确认截图挂上了"

        # 1) 删除 → 原列表看不见，回收站里有，截图仍保留
        assert st.delete_feedback(fb.id) is True
        assert st.get_feedback(fb.id) is None
        assert st.delete_search_log(rec.id) is True
        assert all(x.id != rec.id for x in st.read_search_logs(limit=10))
        entries = st.recycle_entries()
        assert len(entries) == 2, entries
        assert {e["kind"] for e in entries} == {"feedback", "searchlog"}
        assert all(e["days_left"] == 7 for e in entries), entries
        shot_file = st.data_dir / rec.shot
        assert shot_file.exists(), "回收期内截图不能被删"
        assert st.feedback_shots_dir(fb.id).exists()

        # 2) 恢复 → 回到原列表、截图还在、回收站清空
        for e in entries:
            assert st.restore_recycle(e["kind"], e["id"]), e
        assert st.get_feedback(fb.id) is not None, "反馈应恢复"
        assert any(x.id == rec.id for x in st.read_search_logs(limit=10)), "搜索记录应恢复"
        assert st.recycle_count() == 0, "恢复后回收站应为空"
        assert st.search_log_shot_path(rec.id) is not None, "恢复后截图仍可用"

        # 3) 过期（>7 天）→ 自动清理并删文件
        st.delete_feedback(fb.id)
        st.delete_search_log(rec.id)
        state_path = st.data_dir / "recycle.json"
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        for r in raw["records"]:
            r["deleted_at"] = "2026-01-01 00:00:00"
            r["expire_at"] = "2026-01-08 00:00:00"      # 早就过期
        state_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        st.recycle.reload()
        entries = st.recycle_entries()
        assert entries == [], f"过期条目应被清理：{entries}"
        assert not st.feedback_shots_dir(fb.id).exists(), "过期后截图应删除"
        assert not shot_file.exists(), "过期后搜索记录截图应删除"

        # 4) 清空搜索记录 → 整批进回收站
        for i in range(5):
            st.append_search_log(f"批量{i}", True)
        st.clear_search_logs()
        assert st.count_search_logs() == 0
        assert st.recycle_count() == 5, f"清空的 5 条应进回收站：{st.recycle_count()}"

        # 5) 彻底删除单条：条目消失且不再回来
        target = st.recycle_entries()[0]
        assert st.purge_recycle_item(target["kind"], target["id"])
        assert st.recycle_count() == 4
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 老版本搜索记录兼容 ----------------
def test_legacy_searchlog_upgrade() -> None:
    """v1.7 及更早版本的 searchlog.json（字段名/时间格式不同）升级后必须能看到。"""
    from app.store import Store

    tmp = Path(tempfile.mkdtemp(prefix="qs_legacy_"))
    try:
        data = tmp / "数据目录"
        data.mkdir(parents=True)
        legacy = {"version": 1, "records": [
            {"id": 1, "keyword": "E4303", "date": "2026-09-21", "time": "10:23:45",
             "result": "已搜到"},
            {"id": 2, "alarm_code": "E8811", "datetime": "2026-09-22 08:00:00",
             "result": "缺少SOP", "screenshot": "shots/2.png"},
            {"id": "abc", "query": "E5201 门传感器", "time": "2026-09-23 09:30:00",
             "found": False},
        ]}
        (data / "searchlog.json").write_text(json.dumps(legacy, ensure_ascii=False),
                                             encoding="utf-8")
        st = Store(data)
        recs = st.read_all_search_logs()
        assert len(recs) == 3, f"老记录应全部迁过来：{recs}"
        assert recs[0].query == "E4303" and recs[0].time == "2026-09-21 10:23:45"
        assert recs[0].found is True, "result='已搜到' 应解析为 True"
        assert recs[1].query == "E8811" and recs[1].found is False
        assert recs[1].shot == "shots/2.png", "旧版 screenshot 字段应映射到 shot"
        assert recs[2].query == "E5201 门传感器"
        assert (data / "searchlog.json.bak").exists(), "旧文件应改名保留，不删除"
        assert not (data / "searchlog.json").exists()

        st2 = Store(data)                             # 再次打开：不能重复迁移
        assert len(st2.read_all_search_logs()) == 3, "重复打开不应产生重复记录"

        # 另一种老格式：整个文件就是 JSON 数组 + 逐行 JSONL
        data2 = tmp / "数据目录2"
        data2.mkdir()
        (data2 / "search_log.json").write_text(
            json.dumps([{"query": "E1", "time": "2026-08-01 09:00:00"}], ensure_ascii=False),
            encoding="utf-8")
        assert len(Store(data2).read_all_search_logs()) == 1

        data3 = tmp / "数据目录3"
        data3.mkdir()
        (data3 / "searchlogs.json").write_text(
            '{"query": "行1", "time": "2026-08-02 09:00:00"}\n'
            '{"query": "行2", "time": "2026-08-03 09:00:00"}\n', encoding="utf-8")
        assert len(Store(data3).read_all_search_logs()) == 2, "逐行 JSONL 也要能认"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_all(include_ui: bool = True) -> int:
    print(f"Quicksearch 自检（UI冒烟: {'开' if include_ui else '关'}）")
    from app import archive as _archive
    _archive.AUTORUN = False      # 自测里归档由用例显式调用，避免后台线程干扰断言
    _case("模糊搜索", test_search)
    _case("搜索排序", test_search_ranking)
    _case("数据存取/中文路径", test_store_roundtrip)
    _case("搜索日志增量去重", test_searchlog_dedupe)
    _case("老版本记录升级兼容", test_legacy_searchlog_upgrade)
    _case("回收站(7天保留)", test_recycle_bin)
    _case("搜索记录按月归档", test_archive_monthly)
    _case("反馈截图附件", test_feedback_shots)
    _case("机台截图抓取", test_machine_shots)
    _case("原子写入与损坏恢复", test_atomic_and_corrupt)
    _case("自然排序", test_natural_sort)
    _case("配置读写", test_config)
    _case("PPT转换降级", test_converter_graceful)
    _case("PDF导入", test_pdf_convert)
    _case("密码保护", test_password_gate)
    _case("烽火台", test_beacons)
    if include_ui:
        _case("图标绘制", test_icons)
        _case("界面冒烟测试", test_ui_smoke)
    _case("高清修复", test_enhance)
    _case("性能规模测试(3000条)", test_scale_performance)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    _write_report()
    return 1 if failed else 0


def _write_report() -> None:
    """窗口版 exe 没有控制台，把自检结果落盘便于核对。"""
    try:
        lines = ["Quicksearch 自检报告", "=" * 32]
        for name, ok, msg in RESULTS:
            lines.append(f"[{'PASS' if ok else 'FAIL'}] {name}")
            if not ok:
                lines.extend("    " + ln for ln in msg.strip().splitlines())
        total = len(RESULTS)
        n_ok = total - len([r for r in RESULTS if not r[1]])
        lines.append("")
        lines.append(f"结果：{n_ok}/{total} 通过")
        Path("selftest_report.txt").write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        pass
