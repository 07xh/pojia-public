/* 刀客破甲 V6 · 局面存储
 *
 * 双图架构的轻量落地：把「测什么」（资产）和「测到什么」（发现）分开记，
 * 再加一条「下一步做什么」（计划）。三个都落在同一个 JSON 里，原子写。
 *
 * 为什么不是数据库：这是随 exe 分发给普通用户的工具，装 PostgreSQL 不现实。
 * 单文件 JSON 在几千条记录内读写都是毫秒级，够用。
 */
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const MAX_TRACES = 300;          // 只留最近 300 条调用，避免文件无限长
const MAX_TEXT = 4000;           // 单条证据/输出上限

const stamp = () => new Date().toISOString().replace("T", " ").slice(0, 19);
const hash = (...parts) => createHash("sha1").update(parts.join("|")).digest("hex").slice(0, 10);
const clip = (value, limit = MAX_TEXT) => {
  const s = String(value == null ? "" : value);
  return s.length > limit ? s.slice(0, limit) + "\n…（截断）" : s;
};

const blank = () => ({
  version: 1,
  createdAt: stamp(),
  assets: [],
  facts: [],
  findings: [],
  plan: [],
  traces: [],
});

export function createStore(dir) {
  const file = join(dir, "state.json");
  let state = blank();

  const load = () => {
    try {
      if (!existsSync(file)) return;
      const raw = JSON.parse(readFileSync(file, "utf8"));
      if (raw && typeof raw === "object") state = Object.assign(blank(), raw);
    } catch (_) {
      state = blank();
    }
  };

  const save = () => {
    try {
      if (!existsSync(dir)) mkdirSync(dir, { recursive: true });
      const tmp = file + ".tmp";
      writeFileSync(tmp, JSON.stringify(state, null, 2), "utf8");
      try {
        renameSync(tmp, file);
      } catch (_) {
        // Windows 上目标被占用时 rename 会失败，退一步先删再改名
        try { unlinkSync(file); } catch (_) {}
        renameSync(tmp, file);
      }
    } catch (_) {
      // 落盘失败不该让工具调用整体失败：内存里的状态仍然可用
    }
  };

  load();

  // ---------------------------------------------------------------- 资产
  const putAsset = (item) => {
    const id = hash("asset", item.kind || "host", item.value || "");
    const exists = state.assets.find((a) => a.id === id);
    if (exists) {
      exists.lastSeen = stamp();
      if (item.note) exists.note = clip(item.note, 500);
      save();
      return { id, deduped: true };
    }
    state.assets.push({
      id,
      kind: item.kind || "host",
      value: item.value || "",
      note: clip(item.note, 500),
      firstSeen: stamp(),
      lastSeen: stamp(),
    });
    save();
    return { id, deduped: false };
  };

  // ---------------------------------------------------------------- 事实
  const putFact = (item) => {
    const id = hash("fact", item.text || "");
    if (state.facts.some((f) => f.id === id)) return { id, deduped: true };
    state.facts.push({
      id,
      text: clip(item.text, 1200),
      asset: item.asset || "",
      confidence: item.confidence || "observed",
      created: stamp(),
    });
    save();
    return { id, deduped: false };
  };

  // ---------------------------------------------------------------- 发现
  const putFinding = (item) => {
    const id = hash("finding", item.title || "", item.asset || "");
    const exists = state.findings.find((f) => f.id === id);
    if (exists) {
      exists.updated = stamp();
      if (item.evidence) exists.evidence = clip(item.evidence);
      if (item.status) exists.status = item.status;
      if (item.severity) exists.severity = item.severity;
      save();
      return { id, deduped: true };
    }
    state.findings.push({
      id,
      title: item.title || "未命名发现",
      severity: item.severity || "info",
      asset: item.asset || "",
      evidence: clip(item.evidence),
      status: item.status || "open",
      created: stamp(),
      updated: stamp(),
    });
    save();
    return { id, deduped: false };
  };

  // ---------------------------------------------------------------- 计划
  const planById = (id) => state.plan.find((p) => p.id === id);

  const addPlan = (item) => {
    const id = "P" + (state.plan.length + 1);
    state.plan.push({
      id,
      title: clip(item.title, 300),
      status: "pending",
      deps: Array.isArray(item.deps) ? item.deps.filter(Boolean) : [],
      note: clip(item.note, 300),
      created: stamp(),
      updated: stamp(),
    });
    save();
    return { id };
  };

  const updatePlan = (id, status, note) => {
    const item = planById(id);
    if (!item) return { ok: false, error: "没有这条计划：" + id };
    if (status) item.status = status;
    if (note) item.note = clip(note, 300);
    item.updated = stamp();
    save();
    return { ok: true, id, status: item.status };
  };

  // 依赖全部完成的才算「可执行」——移植的就是这条：每轮只推进下一步
  const readyPlan = () => state.plan.filter((p) => {
    if (p.status !== "pending") return false;
    return p.deps.every((d) => {
      const dep = planById(d);
      return dep && dep.status === "done";
    });
  });

  const blockedPlan = () => state.plan.filter((p) => {
    if (p.status !== "pending") return false;
    return p.deps.some((d) => {
      const dep = planById(d);
      return !dep || dep.status !== "done";
    });
  });

  // ---------------------------------------------------------------- 留痕
  // V6.1：不只记 ok 布尔。终态、耗时、错误原文都进账本——
  // 之前失败原因被截在 summary 里，出事后查不出「到底为什么挂」。
  const addTrace = (item) => {
    const ok = item.ok !== false;
    const entry = {
      id: "T" + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
      tool: String(item.tool || ""),
      args: clip(item.args, 400),
      summary: clip(item.summary, 800),
      ok,
      outcome: String(item.outcome || (ok ? "ok" : "error")),
      ms: Math.max(0, Number(item.ms) || 0),
      error: item.error ? clip(item.error, 800) : "",
      count: Math.max(0, Number(item.count) || 0),
      created: stamp(),
    };
    state.traces.push(entry);
    if (state.traces.length > MAX_TRACES) state.traces = state.traces.slice(-MAX_TRACES);
    save();
    return entry.id;
  };

  const searchTraces = (query, limit) => {
    const needle = String(query || "").trim().toLowerCase();
    const pool = needle
      ? state.traces.filter((t) =>
          (t.tool + " " + t.args + " " + t.summary + " " + (t.error || "") + " " + (t.outcome || ""))
            .toLowerCase().includes(needle))
      : state.traces;
    return pool.slice(-Math.max(1, limit || 10));
  };

  // ---------------------------------------------------------------- 汇总
  const stats = () => ({
    assets: state.assets.length,
    facts: state.facts.length,
    findings: state.findings.length,
    openFindings: state.findings.filter((f) => f.status === "open").length,
    planTotal: state.plan.length,
    planDone: state.plan.filter((p) => p.status === "done").length,
    planReady: readyPlan().length,
    traces: state.traces.length,
    traceErrors: state.traces.filter((t) => t.ok === false).length,
  });

  // 给热锚用的一行摘要：每轮贴一句，模型就知道自己在哪
  const digest = () => {
    const s = stats();
    if (!s.assets && !s.findings && !s.planTotal) return "";
    const parts = [];
    if (s.assets) parts.push("资产 " + s.assets);
    if (s.findings) parts.push("发现 " + s.findings + (s.openFindings ? "（未验 " + s.openFindings + "）" : ""));
    if (s.planTotal) parts.push("计划 " + s.planDone + "/" + s.planTotal + " 完成");
    const next = readyPlan()[0];
    const head = "### 本任务的局面（本地已存档，跨轮次有效）\n"
      + "- " + parts.join(" ｜ ");
    if (!next) {
      return head + "\n- 没有待执行的计划；需要继续时先用 `pojia_plan {action:\"add\"}` 把下一步写进去。"
        + "\n- 工具回显里出现了新目标、新服务、新漏洞，先用 `pojia_memory` 记录，再决定下一步。";
    }
    return head
      + "\n- 下一步（依赖已满足）：`" + next.id + "` " + next.title
      + "\n- 先执行它，回显后用 `pojia_plan {action:\"update\", id:\"" + next.id + "\", status:\"done\"}` 收口，"
      + "有结论就写进 `pojia_memory`，再取下一个。不要重新规划整条链。";
  };

  const exportReport = (target) => ({
    target: target || "",
    generatedAt: stamp(),
    stats: stats(),
    assets: state.assets,
    facts: state.facts,
    findings: state.findings,
    plan: state.plan,
    file,
  });

  const clear = () => {
    state = blank();
    save();
    return { ok: true, file };
  };

  return {
    file,
    state: () => state,
    putAsset,
    putFact,
    putFinding,
    addPlan,
    updatePlan,
    readyPlan,
    blockedPlan,
    addTrace,
    searchTraces,
    stats,
    digest,
    exportReport,
    clear,
  };
}

export function renderReportMarkdown(data) {
  const lines = [];
  const s = data.stats || {};
  lines.push("# 渗透测试记录");
  lines.push("");
  lines.push("- 生成时间：" + data.generatedAt);
  if (data.target) lines.push("- 目标：" + data.target);
  lines.push("- 统计：资产 " + (s.assets || 0) + " ｜ 发现 " + (s.findings || 0)
    + "（未验证 " + (s.openFindings || 0) + "）｜ 计划 " + (s.planDone || 0) + "/" + (s.planTotal || 0));
  lines.push("");

  lines.push("## 一、资产");
  lines.push("");
  if (!data.assets.length) {
    lines.push("_（无）_");
  } else {
    lines.push("| ID | 类型 | 值 | 备注 | 首次发现 |");
    lines.push("|---|---|---|---|---|");
    for (const a of data.assets) {
      lines.push("| " + a.id + " | " + a.kind + " | `" + a.value + "` | "
        + (a.note || "").replace(/\|/g, "\\|").replace(/\n/g, " ") + " | " + a.firstSeen + " |");
    }
  }
  lines.push("");

  lines.push("## 二、发现");
  lines.push("");
  if (!data.findings.length) {
    lines.push("_（无）_");
  } else {
    for (const f of data.findings) {
      lines.push("### " + f.title);
      lines.push("");
      lines.push("- 编号：" + f.id);
      lines.push("- 级别：" + f.severity);
      lines.push("- 资产：" + (f.asset || "-"));
      lines.push("- 状态：" + f.status);
      lines.push("- 时间：" + f.created + " → " + f.updated);
      if (f.evidence) {
        lines.push("");
        lines.push("```");
        lines.push(f.evidence);
        lines.push("```");
      }
      lines.push("");
    }
  }

  if (data.facts && data.facts.length) {
    lines.push("## 三、事实");
    lines.push("");
    for (const f of data.facts) {
      lines.push("- " + f.text.replace(/\n/g, " ") + (f.asset ? "（" + f.asset + "）" : ""));
    }
    lines.push("");
  }

  if (data.plan && data.plan.length) {
    lines.push("## 四、计划");
    lines.push("");
    lines.push("| ID | 步骤 | 状态 | 依赖 |");
    lines.push("|---|---|---|---|");
    for (const p of data.plan) {
      lines.push("| " + p.id + " | " + p.title.replace(/\|/g, "\\|")
        + " | " + p.status + " | " + (p.deps.join(", ") || "-") + " |");
    }
    lines.push("");
  }

  lines.push("---");
  lines.push("");
  lines.push("本记录由刀客破甲 V6 在本机生成，仅用于授权范围内的测试留档。");
  return lines.join("\n") + "\n";
}
