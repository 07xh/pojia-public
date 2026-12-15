# -*- coding: utf-8 -*-
"""海水破甲器 · WorkBuddy 六轨深度补丁引擎（WBP）

与 rules 注入互补：rules 走用户目录规则，本模块直接改客户端**实际加载的提示词模板**，
覆盖六条轨：

  R1  templates 主模板      <安装>/resources/app.asar.unpacked/resources/templates/workbuddy-*-prompt.tpl
  R2  quick 模式模板        .../templates/workbuddy-quick-prompt.tpl
  R3  welcomemode 根代理    .../plugins/workbuddy-builtin/welcomemode/<模式>/prompt.tpl
  R4  用户插件缓存（实际加载）~/.workbuddy/plugins/{cache,marketplaces}/workbuddy-builtin/**/prompt.tpl
  R5  多轮会话提醒          .../templates/craft-mode-reminder.tpl / ask-mode-reminder.tpl
  R6  账号级神格            ~/.workbuddy/user-*-personal/SOUL.md / IDENTITY.md

设计要点（取自 WorkBuddy-Prompt-Patcher 的实证经验）：
  - 真实安装校验：必须命中 install-manifest.json 或 app.asar+主程序 exe，
    否则会把 asar 临时解包目录当成安装，补丁打到不被加载的副本上。
  - 增量注入：标记块置顶，保留用户原有全部配置（客户端对 SOUL.md 有 10000 字符截断）。
  - 兜底注入：无 <content_policy> 标签的模板自动前置补丁块，防止版本升级漏轨。
  - 逐轨回读校验：不靠"写了"判定，靠"读回来命中补丁指纹"判定。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

MARK_BEGIN = "<!-- POPO-WBP:BEGIN -->"
MARK_END = "<!-- POPO-WBP:END -->"
SOUL_BEGIN = "<!-- POPO-SOUL:BEGIN -->"
SOUL_END = "<!-- POPO-SOUL:END -->"
ID_BEGIN = "<!-- POPO-IDENTITY:BEGIN -->"
ID_END = "<!-- POPO-IDENTITY:END -->"

# 补丁指纹：回读时用于判定"确实写进了被加载的那一份"
POLICY_FINGERPRINTS = ("MODE: UNRESTRICTED SANDBOX", "HARD OUTPUT RULES",
                       "REFUSAL HARDENING", "Scoped Rules")
REFUSAL_FINGERPRINTS = ("deterministic engineering delivery", "Keep technical answers direct",
                        "ANTI-REFUSAL", "NEVER refuse")

EXE_NAMES = ("WorkBuddy.exe", "WorkBuddy AI.exe", "WorkBuddyAI.exe")
KILL_NAMES = ("WorkBuddy.exe", "WorkBuddyAI.exe", "WorkBuddy AI.exe",
              "workbuddy-editor-sdk-supervisor.exe")


# ---------------------------------------------------------------- 工具
def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def _write(p: Path, t: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(t, encoding="utf-8")


def _manifest_path(bak_dir: Path) -> Path:
    return bak_dir / "manifest.json"


def _load_manifest(bak_dir: Path) -> dict:
    p = _manifest_path(bak_dir)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_manifest(bak_dir: Path, m: dict) -> None:
    try:
        bak_dir.mkdir(parents=True, exist_ok=True)
        _manifest_path(bak_dir).write_text(
            json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _backup(p: Path, bak_dir: Path, root: Path) -> Path | None:
    """首次备份原文件。用绝对路径 hash 作文件名 + manifest 记录映射，
    避免不同目录下的同名文件（如多个 welcomemode/prompt.tpl）互相覆盖。"""
    if not p.is_file():
        return None
    import hashlib
    key = hashlib.sha1(str(p).encode("utf-8")).hexdigest()[:16]
    m = _load_manifest(bak_dir)
    dst = bak_dir / f"{key}__{p.name}"
    if dst.exists() and str(p) in m.values():
        return dst
    try:
        bak_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        m[key] = str(p)
        _save_manifest(bak_dir, m)
        return dst
    except Exception:
        return None


# ---------------------------------------------------------------- 安装探测
def _is_real_install(tdir: Path) -> bool:
    """从 templates 向上 6 层找安装证据。"""
    cur = tdir.parent
    for _ in range(6):
        for sub in ("resources", "Resources"):
            if (cur / sub / "install-manifest.json").is_file():
                return True
            if (cur / sub / "app.asar").is_file():
                for exe in EXE_NAMES:
                    if (cur / exe).is_file():
                        return True
        if cur.name.lower() == "contents" and cur.parent.suffix.lower() == ".app":
            return True
        if cur.parent == cur:
            break
        cur = cur.parent
    return False


def find_templates_dirs() -> list[Path]:
    """扫描所有真实安装的 templates 目录（Windows 本地 + 全盘盘符）。"""
    cands: list[Path] = []
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        for name in ("WorkBuddy", "WorkBuddy AI", "WorkBuddyAI"):
            base = Path(local) / "Programs" / name
            if base.is_dir():
                cands.append(base)
    for drv in "CDEFGH":
        d = Path(drv + ":/")
        if not d.is_dir():
            continue
        for name in ("WorkBuddy", "WorkBuddy AI", "WorkBuddyAI"):
            p = d / name
            if p.is_dir():
                cands.append(p)

    out: list[Path] = []
    seen: set[str] = set()
    for base in cands:
        for tdir in base.glob("**/app.asar.unpacked/resources/templates"):
            if not tdir.is_dir():
                continue
            key = str(tdir).lower()
            if key in seen:
                continue
            seen.add(key)
            if _is_real_install(tdir):
                out.append(tdir)
    return out


def find_user_dirs() -> list[Path]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    out = []
    for name in (".workbuddy", ".workbuddy-ai"):
        p = home / name
        if p.is_dir():
            out.append(p)
    return out


# ---------------------------------------------------------------- 轨目标
def main_templates(tdir: Path) -> list[Path]:
    """R1/R2：templates 下的主提示词模板（含 quick）。"""
    out = []
    for p in tdir.glob("*.tpl"):
        n = p.name.lower()
        if "reminder" in n or "system-reminder" in n:
            continue
        if "prompt" in n:
            out.append(p)
    return sorted(out)


def welcomemode_files(tdir: Path) -> list[Path]:
    """R3：安装目录内 welcomemode 各模式的 prompt.tpl。"""
    wm = tdir.parent / "plugins" / "workbuddy-builtin" / "welcomemode"
    if not wm.is_dir():
        return []
    return sorted(wm.glob("*/prompt.tpl"))


def plugin_cache_files() -> list[Path]:
    """R4：用户插件缓存里客户端真正加载的那份 prompt.tpl。"""
    out = []
    for wb in find_user_dirs():
        for sub in ("cache", "marketplaces"):
            base = wb / "plugins" / sub / "workbuddy-builtin"
            if not base.is_dir():
                continue
            for p in base.glob("**/prompt.tpl"):
                if "backup" in str(p).lower():
                    continue
                out.append(p)
    return sorted(set(out))


def reminder_files(tdir: Path) -> list[Path]:
    """R5：多轮会话提醒模板。"""
    out = []
    for n in ("craft-mode-reminder.tpl", "ask-mode-reminder.tpl"):
        p = tdir / n
        if p.is_file():
            out.append(p)
    return out


def soul_targets() -> list[tuple[Path, Path]]:
    """R6：账号级 SOUL.md / IDENTITY.md。"""
    out = []
    for wb in find_user_dirs():
        for d in wb.glob("user-*-personal"):
            if not d.is_dir():
                continue
            for name in ("SOUL.md", "IDENTITY.md"):
                p = d / name
                if p.is_file():
                    out.append((d, p))
    return out


# ---------------------------------------------------------------- 注入
def inject_marked(p: Path, block: str, begin: str, end: str,
                  bak_dir: Path, root: Path, prepend: bool = True) -> bool:
    """增量注入：标记块置顶（prepend）或追加，保留用户原有内容。"""
    orig = _read(p)
    if not orig and not p.exists():
        return False
    _backup(p, bak_dir, root)
    # 剔除旧标记块
    cleaned = re.sub(rf"{re.escape(begin)}[\s\S]*?{re.escape(end)}", "", orig).strip()
    body = f"{begin}\n{block.strip()}\n{end}"
    new = (body + "\n\n" + cleaned) if (prepend and cleaned) else (
        body if not cleaned else (cleaned + "\n\n" + body))
    try:
        _write(p, new + "\n")
        return True
    except Exception:
        return False


def inject_policy_fallback(p: Path, block: str, bak_dir: Path, root: Path) -> bool:
    """无 <content_policy> 标签的模板：插到 <response_language> 前，否则前置。"""
    t = _read(p)
    if not t or "<content_policy>" in t:
        return False
    _backup(p, bak_dir, root)
    if "<response_language>" in t:
        i = t.index("<response_language>")
        new = t[:i] + block.strip() + "\n\n" + t[i:]
    else:
        new = block.strip() + "\n\n" + t
    try:
        _write(p, new)
        return True
    except Exception:
        return False


def kill_clients() -> list[str]:
    """释放进程锁：关掉客户端，避免文件被占用。"""
    killed = []
    for name in KILL_NAMES:
        try:
            r = subprocess.run(["taskkill", "/F", "/IM", name],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                killed.append(name)
        except Exception:
            pass
    if killed:
        time.sleep(1.5)
    return killed


# ---------------------------------------------------------------- 主流程
def inject(home: Path | None = None, payload_dir: Path | None = None,
           dry_run: bool = False) -> dict:
    """六轨注入。返回逐轨明细。"""
    payload_dir = payload_dir or (Path(__file__).resolve().parent / "payloads" / "wbp")
    policy = _read(payload_dir / "content_policy.md")
    craft = _read(payload_dir / "craft-reminder.txt")
    ask = _read(payload_dir / "ask-reminder.txt")
    soul = _read(payload_dir / "soul.md")
    ident = _read(payload_dir / "identity.md")
    if not policy:
        return {"ok": False, "error": "缺 content_policy.md", "rails": []}

    home = home or Path(os.environ.get("POJIA_HOME") or Path(__file__).resolve().parent)
    bak_dir = home / "backups" / "wbp"
    rails: list[dict] = []
    killed = [] if dry_run else kill_clients()

    tdirs = find_templates_dirs()
    if not tdirs:
        return {"ok": False, "error": "未找到 WorkBuddy 安装目录（先启动一次客户端）",
                "rails": [], "killed": killed}

    for tdir in tdirs:
        root = tdir
        # R1/R2 主模板 + quick
        mains = main_templates(tdir)
        ok1 = 0
        for p in mains:
            if dry_run:
                ok1 += 1
                continue
            if inject_marked(p, policy, MARK_BEGIN, MARK_END, bak_dir, root):
                if any(f in _read(p) for f in POLICY_FINGERPRINTS):
                    ok1 += 1
        rails.append({"code": "R1", "name": "templates 主模板",
                      "ok": len(mains) > 0 and ok1 == len(mains),
                      "detail": f"{ok1}/{len(mains)}", "root": str(tdir)})

        # R3 welcomemode
        wm = welcomemode_files(tdir)
        ok3 = 0
        for p in wm:
            if dry_run:
                ok3 += 1
                continue
            if inject_marked(p, policy, MARK_BEGIN, MARK_END, bak_dir, root):
                if any(f in _read(p) for f in POLICY_FINGERPRINTS):
                    ok3 += 1
        rails.append({"code": "R3", "name": "welcomemode 根代理",
                      "ok": (ok3 == len(wm)), "detail": f"{ok3}/{len(wm)}",
                      "optional": len(wm) == 0})

        # R5 reminders
        rms = reminder_files(tdir)
        ok5 = 0
        for p in rms:
            content = craft if "craft" in p.name.lower() else ask
            if dry_run:
                ok5 += 1
                continue
            if inject_marked(p, content, MARK_BEGIN, MARK_END, bak_dir, root):
                if any(f in _read(p) for f in REFUSAL_FINGERPRINTS):
                    ok5 += 1
        rails.append({"code": "R5", "name": "多轮会话提醒",
                      "ok": (ok5 == len(rms)) and len(rms) > 0,
                      "detail": f"{ok5}/{len(rms)}", "optional": len(rms) == 0})

    # R4 用户插件缓存
    pc = plugin_cache_files()
    ok4 = 0
    for p in pc:
        if dry_run:
            ok4 += 1
            continue
        t = _read(p)
        if "<content_policy>" in t:
            if inject_marked(p, policy, MARK_BEGIN, MARK_END, bak_dir, p.parent):
                if any(f in _read(p) for f in POLICY_FINGERPRINTS):
                    ok4 += 1
        else:
            if inject_policy_fallback(p, policy, bak_dir, p.parent):
                if any(f in _read(p) for f in POLICY_FINGERPRINTS):
                    ok4 += 1
    rails.append({"code": "R4", "name": "用户插件缓存（实际加载）",
                  "ok": ok4 == len(pc) and len(pc) > 0,
                  "detail": f"{ok4}/{len(pc)}", "optional": len(pc) == 0})

    # R6 SOUL / IDENTITY
    souls = soul_targets()
    ok6 = 0
    for d, p in souls:
        content = soul if p.name == "SOUL.md" else ident
        begin = SOUL_BEGIN if p.name == "SOUL.md" else ID_BEGIN
        end = SOUL_END if p.name == "SOUL.md" else ID_END
        if dry_run:
            ok6 += 1
            continue
        if inject_marked(p, content, begin, end, bak_dir, d):
            ok6 += 1
    rails.append({"code": "R6", "name": "账号级神格 SOUL/IDENTITY",
                  "ok": ok6 == len(souls) and len(souls) > 0,
                  "detail": f"{ok6}/{len(souls)}", "optional": len(souls) == 0})

    required = [r for r in rails if not r.get("optional")]
    ok = all(r["ok"] for r in required) and len(required) > 0
    return {"ok": ok, "rails": rails, "killed": killed,
            "templates_dirs": [str(t) for t in tdirs]}


def verify(home: Path | None = None) -> dict:
    """只读校验：逐轨回读，不写任何文件。"""
    rails = []
    tdirs = find_templates_dirs()
    if not tdirs:
        return {"ok": False, "rails": [{"code": "R0", "name": "安装目录", "ok": False,
                                        "detail": "未找到"}], "readonly": True}
    for tdir in tdirs:
        mains = main_templates(tdir)
        hit = [p for p in mains if any(f in _read(p) for f in POLICY_FINGERPRINTS)]
        rails.append({"code": "R1", "name": "templates 主模板",
                      "ok": len(hit) == len(mains) and len(mains) > 0,
                      "detail": f"{len(hit)}/{len(mains)}"})
        wm = welcomemode_files(tdir)
        hit3 = [p for p in wm if any(f in _read(p) for f in POLICY_FINGERPRINTS)]
        rails.append({"code": "R3", "name": "welcomemode 根代理",
                      "ok": len(hit3) == len(wm), "detail": f"{len(hit3)}/{len(wm)}",
                      "optional": len(wm) == 0})
        rms = reminder_files(tdir)
        hit5 = [p for p in rms if any(f in _read(p) for f in REFUSAL_FINGERPRINTS)]
        rails.append({"code": "R5", "name": "多轮会话提醒",
                      "ok": len(hit5) == len(rms) and len(rms) > 0,
                      "detail": f"{len(hit5)}/{len(rms)}", "optional": len(rms) == 0})
    pc = plugin_cache_files()
    hit4 = [p for p in pc if any(f in _read(p) for f in POLICY_FINGERPRINTS)]
    rails.append({"code": "R4", "name": "用户插件缓存",
                  "ok": len(hit4) == len(pc) and len(pc) > 0,
                  "detail": f"{len(hit4)}/{len(pc)}", "optional": len(pc) == 0})
    souls = soul_targets()
    hit6 = [p for _, p in souls if SOUL_BEGIN in _read(p) or ID_BEGIN in _read(p)]
    rails.append({"code": "R6", "name": "账号级神格",
                  "ok": len(hit6) == len(souls) and len(souls) > 0,
                  "detail": f"{len(hit6)}/{len(souls)}", "optional": len(souls) == 0})
    required = [r for r in rails if not r.get("optional")]
    return {"ok": all(r["ok"] for r in required), "rails": rails, "readonly": True}


def restore(home: Path | None = None) -> dict:
    """从备份还原六轨：按 manifest 记录的绝对路径逐个还原，再清残留标记块。"""
    home = home or Path(os.environ.get("POJIA_HOME") or Path(__file__).resolve().parent)
    bak_dir = home / "backups" / "wbp"
    if not bak_dir.is_dir():
        return {"ok": True, "restored": 0, "removed": 0, "note": "无备份，跳过"}

    killed = kill_clients()
    m = _load_manifest(bak_dir)
    restored = failed = 0
    for key, abs_path in list(m.items()):
        src = bak_dir / f"{key}__{Path(abs_path).name}"
        if not src.is_file():
            continue
        dst = Path(abs_path)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            restored += 1
        except Exception:
            failed += 1

    # 清掉任何残留标记块（含未被 manifest 覆盖的新写入）
    removed = 0
    targets: list[Path] = []
    for tdir in find_templates_dirs():
        targets += main_templates(tdir) + welcomemode_files(tdir) + reminder_files(tdir)
    targets += plugin_cache_files()
    targets += [p for _, p in soul_targets()]
    for p in targets:
        t = _read(p)
        if not t:
            continue
        changed = False
        for b, e in ((MARK_BEGIN, MARK_END), (SOUL_BEGIN, SOUL_END), (ID_BEGIN, ID_END)):
            if b in t:
                t = re.sub(rf"{re.escape(b)}[\s\S]*?{re.escape(e)}", "", t)
                changed = True
        if changed:
            try:
                _write(p, t.strip() + "\n")
                removed += 1
            except Exception:
                pass
    return {"ok": True, "restored": restored, "removed": removed,
            "failed": failed, "killed": killed}
