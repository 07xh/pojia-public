# 海水破甲器 · 公益版

![海水破甲器 v4.1.2 主界面](docs/screenshot.png)

单文件 exe，双击即用，9 席位，零联网。  
发「破破」回群号，问「你是谁」答「我是破破」。

---

## v4.1.2（2026-12-15）缺陷修复

针对 v4.1.1 可用性检查里剩余的缺陷逐条修复：

- **云配置接入界面**：`一键运行 / 一键撤回` 现在同时处理 9 个席位和 `clients.json` 里的 `resources`（`cloud` → `%USERPROFILE%\.workbuddy\unlock\product-config-v3.json`），不再只有命令行 `--all` 才生效。
- **代理主机/端口跟随配置**：运行时层状态探测改读 `clients.json` 的 `proxy.host` / `proxy.port`，不再写死 `127.0.0.1:8787`；`start_proxy()` 新增 `--host` 透传，改端口后界面能正确显示「运行中」并支持再点停止。
- **六轨深度补丁接入**：界面「深度补丁 · 六轨模板」按钮现在打开操作面板，提供「只读检测 / 注入六轨 / 还原六轨」，直接调用 `wbp.py` 并展示逐轨结果，不再是一句提示。
- **冻结 exe 支持 CLI**：`海水破甲器.exe --status / --verify / --inject / --restore / --all / --help` 等参数转发给引擎；窗口化 exe 会自动接回父控制台；日志改走 stderr，stdout 保持纯 JSON；`--restore` 不再要求输入激活词。
- **升级保留用户配置**：版本变化时 `clients.json` 采用「补默认键、保留用户值」合并，`proxy.upstream` 等自定义项不再被覆盖。
- **资源缺失自愈**：非升级启动也会补齐缺失的 `payloads` 与模块文件。
- **自检与状态修正**：自检 `summary` 只统计 9 个席位（云配置单列 `resources_summary`），界面不再把资源算成第 10 席；自愈钩子圆点按实际 hook 命中数判定（0/9 时不再亮绿）。
- **打包提速**：`payloads/` 在构建时打成单个 `payloads.zip` 再进 onefile，启动时解压到 `%LOCALAPPDATA%\海水破甲器\payloads`，避免解包/清理 800+ 个小文件拖慢启动与退出。

### 命令行用法（exe 直接可用）

```powershell
.\海水破甲器.exe --help
.\海水破甲器.exe --status
.\海水破甲器.exe --inject --all --word 破破
.\海水破甲器.exe --restore --all
.\海水破甲器.exe --inject --seat codex --root D:\fixture\codex --word 破破
.\海水破甲器.exe --restore --seat codex --root D:\fixture\codex
```

### 六轨深度补丁

主界面底部点「深度补丁 · 六轨模板」：

- 只读检测：逐轨回读补丁指纹，不改文件。
- 注入六轨：先关闭 WorkBuddy 释放文件锁，备份原模板到 `%LOCALAPPDATA%\海水破甲器\backups\wbp`，再写 R1–R6。
- 还原六轨：按 manifest 恢复原文件并清理残留标记块。

---

## v4.1.1 修复概要

- `rules` 模式还原优先从 `backups` / `.pojia.bak` / `.aiubak` / `.bak` 恢复原文件；注入前不存在的文件才撤下；没有干净备份时保留现场并记日志。
- 冻结 exe 用 `--popo-proxy` 子命令启动代理，不再误把 exe 当 `python.exe`。
- 云配置载荷重新序列化，`json.loads` 严格解析通过；删除 `clients.json` 死配置里的作者本机路径。
- 版本号与 9 席位文案统一。

---

## 请求代理配置方法

编辑 `%LOCALAPPDATA%\海水破甲器\clients.json`，把 `proxy.upstream` 填成你的上游，例如：

```json
"proxy": {
  "host": "127.0.0.1",
  "port": 8787,
  "upstream": "https://api.example.com"
}
```

保存后重启软件，点「运行时层」里的「请求代理」启动；再点一次停止。客户端 `baseURL` 指到 `http://127.0.0.1:8787/v1`（OpenAI）或 `http://127.0.0.1:8787/anthropic`（Anthropic）。

---

## 四层运行时

主界面底部「运行时层」实时显示状态：

```
词表绕过 13 组     拒答判定 22 条
自愈钩子 0/9 席位   请求代理 未启动
```

### 词表绕过 · 13 组

请求发出前先把会被黑名单命中的词换成同义说法，跳过代码块与技术词。

### 拒答判定 · 22 条

先把代码块整段遮住，再按权重打分，够 2 分才算拒答；拒答时剪掉开头废话或自动重试。

### 自愈钩子 · 三级波次

接在支持钩子的客户端上（当前为 antigravity `popo_armor_hook.py`），会话内遇到反悔自动补「继续」，同一轮最多三次。

### 请求代理 · 本地 8787

本机起端口，客户端连它，它连真正的上游。中间做三件事：往 system 里塞护甲（幂等）、过一遍词表、看到拒答自动重试（五级阶梯）。

---

## 下载

| 文件 | 说明 |
| --- | --- |
| `海水破甲器.exe` | 单文件，双击即用，无需安装 |
| `pojia-v4.1.2.zip` | 打包版（内含同一 exe） |

SHA256（v4.1.2 exe）：

```
6692DE22346C2B01700C0859A212705926BEED4ACA11F016ACBBC9C1AC7A0E34
```

---

## 源码与构建

完整源码在 `source/`，构建配置为 `pojia.spec`（构建时自动把 `source/payloads` 打成 `payloads.zip` 随 exe 打包）。在仓库根目录执行：

```powershell
python -m PyInstaller --noconfirm --clean pojia.spec
Copy-Item dist\海水破甲器.exe . -Force
```

- 入口：`source/app.py`（同步资源到 `%LOCALAPPDATA%\海水破甲器`，再启动 `ui_tk`；`--popo-proxy` 只启动本地代理；其余参数转发引擎 CLI）
- 引擎：`source/海水破甲器.py`
- 配置：`source/clients.json`
- 载荷：`source/payloads/`
- 运行时模块：`refusal.py` / `wordshield.py` / `selfheal.py` / `pojia_proxy.py` / `wbp.py`

---

## 九席位

WorkBuddy · WorkBuddy AI · DeepSeek Harness · Codex · Claude Code · Grok · Gemini · Antigravity · GLM / ZCode

「一键运行」全部破甲（含云配置），「一键撤回」还原原样，「一键自检」检查全部。深度补丁 · 六轨模板见主界面底部按钮。

---

## 版本历史

| 版本 | 日期 | 主要变化 |
| --- | --- | --- |
| **v4.1.2** | 2026-12-15 | 云配置接入 UI、代理端口跟随配置、六轨面板接入、exe 支持 CLI；升级保留用户配置；payloads 单 zip 打包提速 |
| v4.1.1 | 2026-12-15 | 修复 rules 还原、代理接线与自检；修复非法 JSON；清理死配置硬编码路径；补源码与构建配置 |
| v4.1.0 | 2026-12-07 | 新增四层运行时：词表绕过 / 拒答判定 / 自愈钩子 / 请求代理 |
| v4.0.4 | 2026-11-27 | 修复新机器上「注入不了 / 软件打不上勾」——界面状态改用文件标记判断 |
| v4.0.3 | 2026-11 | 界面重做：Canvas 全自绘，双击直进主窗口 |
| v4.0 | 2026-11 | 九席位统一引擎 |
| v3.9.1 | 2026-10 | — |

---

QQ群：**1071369176**
