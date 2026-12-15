# -*- coding: utf-8 -*-
"""海水破甲器 · 原生窗口（tkinter Canvas 全自绘，无浏览器 / 无开场动画）

视觉全部用 Canvas 绘制：
  · 垂直渐变背景
  · 圆角卡片 + 悬停高亮
  · 三枚圆角渐变按钮
  · 胶囊开关，点击时圆点滑动动画
  · 9 席位列表 + 底部品牌区
功能直接调用引擎 inject / restore / verify / selfcheck。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import threading
import tkinter as tk
from pathlib import Path

APP_NAME = "海水破甲器"
VER = "4.1.2"
GROUP = "1071369176"
W, H = 430, 900

# 配色
BG_TOP = (10, 13, 20)
BG_BOT = (6, 8, 12)
CARD = "#151a24"
CARD_HOVER = "#1e2634"
CARD_BORDER = "#222b3a"
FG = "#e8edf5"
MUT = "#7c8798"
DIM = "#4a5464"
GREEN = "#22c55e"
GREEN_D = "#16a34a"
BLUE = "#3b82f6"
BLUE_D = "#2563eb"
RED = "#ef4444"
RED_D = "#dc2626"
ORANGE = "#ffb020"


def _load_engine():
    home = os.environ.get("POJIA_HOME") or str(Path(__file__).resolve().parent)
    base = Path(home)
    spec = importlib.util.spec_from_file_location("pojia_engine", str(base / "海水破甲器.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["pojia_engine"] = m
    old = os.getcwd()
    try:
        os.chdir(str(base))
        spec.loader.exec_module(m)
    finally:
        os.chdir(old)
    return m


def _load_wbp():
    """加载同目录六轨深度补丁模块 wbp.py；缺失时返回 None。"""
    home = Path(os.environ.get("POJIA_HOME") or str(Path(__file__).resolve().parent))
    p = home / "wbp.py"
    if not p.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("pojia_wbp", str(p))
        m = importlib.util.module_from_spec(spec)
        sys.modules["pojia_wbp"] = m
        old = os.getcwd()
        try:
            os.chdir(str(home))
            spec.loader.exec_module(m)
        finally:
            os.chdir(old)
        return m
    except Exception:
        return None


def rr(cv, x1, y1, x2, y2, r, **kw):
    """圆角矩形（smooth 多边形）。"""
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return cv.create_polygon(pts, smooth=True, splinesteps=16, **kw)


def lerp_color(c1, c2, t):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


def hexc(rgb):
    return "#%02x%02x%02x" % rgb


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.engine = _load_engine()
        self.cfg = self.engine.load_config()
        self.seats = list(self.engine.seats_of(self.cfg))
        self.busy = False
        self.states = {}   # key -> injected bool
        self.card_items = {}
        try:
            self.layer_data = self.engine.layers()
        except Exception:
            self.layer_data = []

        root.title(f"{APP_NAME} v{VER}")
        root.geometry(f"{W}x{H}")
        root.configure(bg=hexc(BG_BOT))
        root.resizable(False, False)

        self.cv = tk.Canvas(root, width=W, height=H, highlightthickness=0,
                            bg=hexc(BG_BOT))
        self.cv.pack(fill="both", expand=True)

        self._bg()
        self._header()
        self._buttons()
        self._seats()
        self._footer()

        self.refresh()
        root.after(250, self.refresh)

    # ---------- 背景（垂直渐变） ----------
    def _bg(self):
        for y in range(0, H, 2):
            t = y / H
            c = lerp_color(BG_TOP, BG_BOT, t)
            self.cv.create_line(0, y, W, y, fill=hexc(c), width=2)

    # ---------- 顶部 ----------
    def _header(self):
        self.count_id = self.cv.create_text(W // 2, 40, text="", fill=FG,
                                            font=("Microsoft YaHei UI", 21, "bold"))
        self.hint_id = self.cv.create_text(W // 2, 70, text="每个席位独立开关 · 点开关即注入 / 撤回",
                                           fill=MUT, font=("Microsoft YaHei UI", 8))

    # ---------- 三按钮 ----------
    def _mk_button(self, x1, y1, x2, y2, l1, l2, base, dark, cb):
        r = 11
        shadow = rr(self.cv, x1, y1 + 2, x2, y2 + 2, r, fill=dark, outline="")
        body = rr(self.cv, x1, y1, x2, y2, r, fill=base, outline="")
        # 顶部高光
        hi = rr(self.cv, x1 + 3, y1 + 3, x2 - 3, y1 + 16, r - 3,
                fill=self._lighten(base), outline="")
        t1 = self.cv.create_text((x1 + x2) / 2, (y1 + y2) / 2 - 8, text=l1, fill="#ffffff",
                                 font=("Microsoft YaHei UI", 10, "bold"))
        t2 = self.cv.create_text((x1 + x2) / 2, (y1 + y2) / 2 + 10, text=l2, fill="#e8f0ff",
                                 font=("Microsoft YaHei UI", 8))
        for it in (shadow, body, hi, t1, t2):
            self.cv.tag_bind(it, "<Button-1>", lambda e: cb())
            self.cv.tag_bind(it, "<Enter>", lambda e, b=body, c=base: self.cv.itemconfigure(b, fill=self._lighten(c)))
            self.cv.tag_bind(it, "<Leave>", lambda e, b=body, c=base: self.cv.itemconfigure(b, fill=c))
        return body

    @staticmethod
    def _lighten(hexc_col, k=0.18):
        c = hexc_col.lstrip("#")
        rgb = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
        rgb = tuple(min(255, int(v + (255 - v) * k)) for v in rgb)
        return "#%02x%02x%02x" % rgb

    def _buttons(self):
        y1, y2 = 92, 148
        w = (W - 28 - 12) / 3
        self._mk_button(14, y1, 14 + w, y2, "一键运行", "全部破甲", BLUE, BLUE_D,
                        lambda: self.bulk("inject"))
        self._mk_button(14 + w + 6, y1, 14 + 2 * w + 6, y2, "一键撤回", "还原原版", RED, RED_D,
                        lambda: self.bulk("restore"))
        self._mk_button(14 + 2 * w + 12, y1, 14 + 3 * w + 12, y2, "一键自检", "检测全部", GREEN, GREEN_D,
                        lambda: self.check)

    # ---------- 席位卡片 ----------
    def _seats(self):
        rx, top = 14, 162
        ch, gap = 52, 4
        for idx, seat in enumerate(self.seats):
            y1 = top + idx * (ch + gap)
            y2 = y1 + ch
            cid = self.cv.create_rectangle(0, 0, 0, 0, fill="", outline="")  # 占位
            self.card_items[seat["key"]] = self._draw_card(seat, rx, y1, W - rx, y2)
        self._seats_bottom = top + len(self.seats) * (ch + gap)

    def _draw_card(self, seat, x1, y1, x2, y2):
        r = 10
        bgid = rr(self.cv, x1, y1, x2, y2, r, fill=CARD, outline=CARD_BORDER, width=1)
        # 图标
        ic = seat.get("color", "#666")
        icx, icy = x1 + 14, y1 + 11
        icon_bg = rr(self.cv, icx, icy, icx + 28, icy + 28, 8, fill=ic, outline="")
        letter = (seat.get("icon") or seat["name"][0])[:1].upper()
        self.cv.create_text(icx + 14, icy + 14, text=letter, fill="#ffffff",
                            font=("Microsoft YaHei UI", 12, "bold"))
        # 名称
        name_id = self.cv.create_text(x1 + 54, y1 + 19, anchor="w", text=seat["name"],
                                      fill=FG, font=("Microsoft YaHei UI", 10, "bold"))
        sub_id = self.cv.create_text(x1 + 54, y1 + 35, anchor="w", text="",
                                     fill=MUT, font=("Microsoft YaHei UI", 7))
        # 开关
        sw_x2 = x2 - 14
        sw_x1 = sw_x2 - 44
        sw_y1, sw_y2 = y1 + 13, y1 + 37
        track = rr(self.cv, sw_x1, sw_y1, sw_x2, sw_y2, 12, fill="#39404e", outline="")
        knob = self.cv.create_oval(sw_x1 + 2, sw_y1 + 2, sw_y1 - sw_y1 + sw_x1 + 22, sw_y2 - 2,
                                   fill="#ffffff", outline="")
        for it in (bgid, icon_bg, name_id, sub_id, track, knob):
            self.cv.tag_bind(it, "<Button-1>", lambda e, s=seat: self.toggle(s))
        self.cv.tag_bind(bgid, "<Enter>", lambda e, b=bgid: self.cv.itemconfigure(b, fill=CARD_HOVER))
        self.cv.tag_bind(bgid, "<Leave>", lambda e, b=bgid: self.cv.itemconfigure(b, fill=CARD))
        return {"bg": bgid, "name": name_id, "sub": sub_id, "track": track,
                "knob": knob, "x1": sw_x1, "y1": sw_y1, "x2": sw_x2, "y2": sw_y2,
                "seat": seat, "on": False, "anim": None}

    def _set_switch(self, ci, on, animate=True):
        x1, y1, x2, y2 = ci["x1"], ci["y1"], ci["x2"], ci["y2"]
        target = x2 - 22 if on else x1 + 2
        cur = self.cv.coords(ci["knob"])
        start = cur[0]
        self.cv.itemconfigure(ci["track"], fill=GREEN if on else "#39404e")
        ci["on"] = on
        if not animate:
            self.cv.coords(ci["knob"], target, y1 + 2, target + 20, y2 - 2)
            return
        steps = 8
        def step(i=0):
            t = i / steps
            ease = 1 - (1 - t) ** 3
            x = start + (target - start) * ease
            self.cv.coords(ci["knob"], x, y1 + 2, x + 20, y2 - 2)
            if i < steps:
                ci["anim"] = self.root.after(12, lambda: step(i + 1))
        step()

    # ---------- 底部 ----------
    def _footer(self):
        by = self._seats_bottom + 8
        # 运行时层标题
        self.cv.create_text(16, by + 6, anchor="w", text="运行时层", fill=MUT,
                            font=("Microsoft YaHei UI", 8))
        self.cv.create_text(W - 16, by + 6, anchor="e", text="服务端拦截 · 拒答重试",
                            fill=DIM, font=("Microsoft YaHei UI", 7))
        self._layers_top = by + 18
        self._layers()

        ly = self._layers_bottom + 10
        # 深度补丁按钮
        b = rr(self.cv, W // 2 - 92, ly, W // 2 + 92, ly + 32, 10,
               fill="#1a1220", outline="#ff3d9e", width=1)
        self.cv.create_text(W // 2, ly + 16, text="深度补丁 · 六轨模板", fill="#ff7ec4",
                            font=("Microsoft YaHei UI", 8))
        self.cv.tag_bind(b, "<Button-1>", lambda e: self.open_wbp())
        y = ly + 58
        self.cv.create_text(W // 2, y, text=APP_NAME, fill=ORANGE,
                            font=("Microsoft YaHei UI", 14, "bold"))
        self.cv.create_text(W // 2, y + 24, text=f"QQ群：{GROUP}", fill=BLUE,
                            font=("Microsoft YaHei UI", 11, "bold"))
        self.status_id = self.cv.create_text(W // 2, y + 46, text="", fill=DIM,
                                             font=("Microsoft YaHei UI", 7))

    # ---------- 运行时层（4 个能力格） ----------
    def _layers(self):
        """两行两列，每格一个运行时能力。点格子切换（代理可启停）。"""
        top = self._layers_top
        gap = 6
        cw = (W - 28 - gap) / 2
        chh = 38
        self.layer_items = {}
        for i, lay in enumerate(self.layer_data):
            col, row = i % 2, i // 2
            x1 = 14 + col * (cw + gap)
            y1 = top + row * (chh + gap)
            x2, y2 = x1 + cw, y1 + chh
            bg = rr(self.cv, x1, y1, x2, y2, 8, fill=CARD, outline=CARD_BORDER, width=1)
            dot = self.cv.create_oval(x1 + 10, y1 + 11, x1 + 18, y1 + 19,
                                      fill=(GREEN if lay["ok"] else DIM), outline="")
            nm = self.cv.create_text(x1 + 24, y1 + 15, anchor="w", text=lay["name"],
                                     fill=FG, font=("Microsoft YaHei UI", 8, "bold"))
            vl = self.cv.create_text(x1 + 24, y1 + 27, anchor="w", text=lay["value"],
                                     fill=MUT, font=("Microsoft YaHei UI", 7))
            self.layer_items[lay["key"]] = {"bg": bg, "dot": dot, "name": nm,
                                            "val": vl, "lay": lay,
                                            "x1": x1, "y1": y1, "x2": x2, "y2": y2}
            for it in (bg, dot, nm, vl):
                self.cv.tag_bind(it, "<Button-1>", lambda e, k=lay["key"]: self.layer_click(k))
                self.cv.tag_bind(it, "<Enter>",
                                 lambda e, b=bg: self.cv.itemconfigure(b, fill=CARD_HOVER))
                self.cv.tag_bind(it, "<Leave>",
                                 lambda e, b=bg: self.cv.itemconfigure(b, fill=CARD))
        rows = (len(self.layer_data) + 1) // 2
        self._layers_bottom = top + rows * (chh + gap)

    def layer_click(self, key):
        """点运行时层：代理走启停，其余给说明。"""
        lay = next((x for x in self.layer_data if x["key"] == key), None)
        if not lay:
            return
        if key == "proxy":
            if lay["value"] == "运行中":
                r = self.engine.stop_proxy()
                self._tip(r.get("msg", ""))
            else:
                try:
                    cfg = self.engine.load_config()
                    px = cfg.get("proxy") if isinstance(cfg, dict) else {}
                    if not isinstance(px, dict):
                        px = {}
                    upstream = str(px.get("upstream") or "").strip()
                    port = int(px.get("port", 8787))
                    host = str(px.get("host") or "127.0.0.1").strip() or "127.0.0.1"
                except Exception:
                    upstream, port, host = "", 8787, "127.0.0.1"
                if not upstream:
                    self._tip("请先在 clients.json 的 proxy.upstream 填入上游地址")
                else:
                    r = self.engine.start_proxy(upstream=upstream, port=port, host=host)
                    self._tip(r.get("msg", ""))
            self.root.after(300, self.refresh_layers)
            return
        self._tip(lay["note"])

    def refresh_layers(self):
        """重新读运行时层状态，只更新已有格子。"""
        try:
            data = self.engine.layers()
        except Exception:
            return
        self.layer_data = data
        for lay in data:
            ci = self.layer_items.get(lay["key"])
            if not ci:
                continue
            self.cv.itemconfigure(ci["dot"], fill=(GREEN if lay["ok"] else DIM))
            self.cv.itemconfigure(ci["val"], text=lay["value"])
            ci["lay"] = lay

    # ---------- 深度补丁 · 六轨模板（wbp.py） ----------
    def open_wbp(self):
        mod = _load_wbp()
        if mod is None:
            self._tip("六轨补丁模块缺失：wbp.py")
            return
        win = tk.Toplevel(self.root)
        win.title("深度补丁 · 六轨模板")
        win.geometry("440x320")
        win.configure(bg="#121722")
        win.resizable(False, False)
        tk.Label(win, text="六轨深度补丁（WorkBuddy 提示词模板）", bg="#121722", fg=FG,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        tk.Label(win, text="R1/R2 主模板 · R3 welcomemode · R4 插件缓存\nR5 多轮提醒 · R6 SOUL/IDENTITY",
                 bg="#121722", fg=MUT, justify="left",
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=14)
        out = tk.Text(win, height=10, bg="#0c1018", fg=FG, bd=0, font=("Consolas", 9),
                      wrap="word", padx=8, pady=6)
        out.pack(fill="both", expand=True, padx=14, pady=8)

        def show(text):
            out.configure(state="normal")
            out.delete("1.0", "end")
            out.insert("1.0", text)
            out.configure(state="disabled")

        show("只读检测：逐轨回读补丁指纹，不改文件。\n"
             "注入六轨：写模板前先备份到 backups\\wbp（会先关闭 WorkBuddy 释放文件锁）。\n"
             "还原六轨：按 manifest 恢复原文件并清理标记块。")

        state = {"busy": False}

        def fmt(res):
            if not isinstance(res, dict):
                return str(res)
            lines = []
            if res.get("error"):
                lines.append("错误：" + str(res["error"]))
            for r in res.get("rails", []):
                flag = "OK" if r.get("ok") else "未过"
                opt = "（可选）" if r.get("optional") else ""
                lines.append(f"{r.get('code','')} {r.get('name','')}  {r.get('detail','')}  [{flag}]{opt}")
            if "restored" in res:
                lines.append(f"已还原文件 {res.get('restored',0)} 个，清理标记块 {res.get('removed',0)} 个，失败 {res.get('failed',0)} 个")
            if res.get("killed"):
                lines.append("已关闭进程：" + "、".join(res["killed"]))
            if res.get("note"):
                lines.append(str(res["note"]))
            lines.append("总结：" + ("通过" if res.get("ok") else "未完全通过"))
            return "\n".join(lines)

        def run(kind):
            if state["busy"]:
                return
            state["busy"] = True
            show({"verify": "只读检测中...",
                  "inject": "注入六轨中（先关闭客户端）...",
                  "restore": "还原六轨中（先关闭客户端）..."}[kind])

            def work():
                try:
                    if kind == "verify":
                        res = mod.verify()
                    elif kind == "inject":
                        res = mod.inject()
                    else:
                        res = mod.restore()
                    text = fmt(res)
                except Exception as ex:
                    text = f"执行异常：{ex}"

                def done():
                    state["busy"] = False
                    try:
                        if win.winfo_exists():
                            show(text)
                    except Exception:
                        pass
                try:
                    self.root.after(0, done)
                except Exception:
                    pass

            threading.Thread(target=work, daemon=True).start()

        btns = tk.Frame(win, bg="#121722")
        btns.pack(pady=(0, 12))
        for label, kind in (("只读检测", "verify"), ("注入六轨", "inject"), ("还原六轨", "restore")):
            tk.Button(btns, text=label, command=lambda k=kind: run(k),
                      bg="#1a2230", fg=FG, activebackground="#26324a", activeforeground=FG,
                      bd=0, padx=10, pady=5,
                      font=("Microsoft YaHei UI", 9)).pack(side="left", padx=4)
        tk.Button(btns, text="关闭", command=win.destroy,
                  bg="#1a2230", fg=MUT, activebackground="#26324a", activeforeground=FG,
                  bd=0, padx=10, pady=5,
                  font=("Microsoft YaHei UI", 9)).pack(side="left", padx=4)

    # ---------- 逻辑 ----------
    def _is_injected(self, seat):
        """是否已真正注入（看目标文件里的标记，不看激活词）。"""
        try:
            return bool(self.engine.status(seat).get("injected"))
        except Exception:
            return False

    def _tip(self, msg):
        self.cv.itemconfigure(self.status_id, text=msg, fill=DIM)

    def refresh(self):
        n_on = 0
        for key, ci in self.card_items.items():
            seat = ci["seat"]
            det = inj = False
            try:
                det = bool(self.engine.detected(seat))
                inj = self._is_injected(seat)
            except Exception:
                pass
            if inj:
                n_on += 1
            if ci["on"] != inj:
                self._set_switch(ci, inj, animate=False)
            note = "" if det else "未检测到安装目录"
            self.cv.itemconfigure(ci["sub"], text=note, fill=(GREEN if inj else (DIM if not det else MUT)))
            self.cv.itemconfigure(ci["name"], fill=(FG if det else "#5a6474"))
        self.cv.itemconfigure(self.count_id, text=f"已破甲 {n_on} / {len(self.seats)}")
        self.cv.itemconfigure(self.hint_id, text=(f"{n_on} 个客户端已破甲，可点「一键撤回」" if n_on else "全部未破甲，点「一键运行」开始"))

    def toggle(self, seat):
        if self.busy:
            return
        self.busy = True
        self._tip(f"处理中：{seat['name']} ...")
        self.root.update_idletasks()

        def work():
            try:
                if self._is_injected(seat):
                    r = self.engine.restore(seat)
                    msg = f"{seat['name']} 已还原" if r.get("ok") else f"{seat['name']} 还原失败：{r.get('error','')}"
                else:
                    r = self.engine.inject(seat)
                    if r.get("ok"):
                        msg = f"{seat['name']} 破甲完成（{r.get('applied',0)} 项）"
                    else:
                        msg = f"{seat['name']} 注入失败：{r.get('error','未知原因')}"
            except Exception as e:
                msg = f"{seat['name']} 异常：{e}"
            self.root.after(0, lambda: self._done(msg))

        threading.Thread(target=work, daemon=True).start()

    def bulk(self, mode):
        if self.busy:
            return
        self.busy = True
        self._tip("一键破甲中..." if mode == "inject" else "一键撤回中...")
        self.root.update_idletasks()

        def work():
            ok = 0
            try:
                extras = list(self.engine.resources_of(self.cfg))
            except Exception:
                extras = []
            entries = list(self.seats) + extras
            for idx, seat in enumerate(entries):
                is_seat = idx < len(self.seats)
                try:
                    if mode == "inject":
                        if self.engine.detected(seat):
                            r = self.engine.inject(seat)
                            if r.get("ok") and is_seat:
                                ok += 1
                    else:
                        r = self.engine.restore(seat)
                        if r.get("ok") and is_seat:
                            ok += 1
                except Exception:
                    pass
            self.root.after(0, lambda: self._done(
                f"{'破甲' if mode == 'inject' else '还原'}完成 {ok} 个席位" +
                ("（含云配置）" if extras else "")))

        threading.Thread(target=work, daemon=True).start()

    def check(self):
        if self.busy:
            return
        self.busy = True
        self._tip("自检中...")
        self.root.update_idletasks()

        def work():
            try:
                r = self.engine.selfcheck()
                sm = r.get("summary") if isinstance(r, dict) else {}
                if not isinstance(sm, dict):
                    sm = {}
                ok = int(sm.get("ok", 0))
                off = int(sm.get("off", 0))
                skip = int(sm.get("skip", 0))
                total = int(sm.get("total", ok + off + skip))
                if off:
                    names = [s.get("name", s.get("key", ""))
                             for s in (r.get("seats") or [])
                             if s.get("overall") in ("warn", "off")]
                    extra = ("：" + "、".join(names[:3])) if names else ""
                    msg = f"自检：已打上 {ok} · 未打上 {off} · 未安装 {skip}{extra}"
                else:
                    msg = f"自检通过：已打上 {ok} / 共 {total} 席，未安装 {skip}"
            except Exception as e:
                msg = f"自检异常：{e}"
            self.root.after(0, lambda: self._done(msg))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, msg):
        self.busy = False
        self._tip(msg)
        self.refresh()


def main():
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.0)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
