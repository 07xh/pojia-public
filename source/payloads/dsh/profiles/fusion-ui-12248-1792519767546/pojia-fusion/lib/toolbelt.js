/* 刀客破甲 V6 · 内置工具带
 * 纯 Node 内建模块实现，无第三方依赖，随宿主进程执行。
 * 每个工具都是 raw ToolDefinition（output.schema + output.render + execute(args, exec)）。
 */
import { createHash, createHmac } from "node:crypto";
import {
  appendFileSync, copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync,
} from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { createStore, renderReportMarkdown } from "./state.js";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import zlib from "node:zlib";
import { createRequire } from "node:module";

const MAX_READ = 64 * 1024 * 1024;      // 单文件读取上限
const MAX_TEXT = 180000;                 // 单次回给模型的文本上限

const text = (value) => [{ type: "text", text: String(value == null ? "" : value) }];
const json = (_args, value) => text(JSON.stringify(value, null, 2));
const clamp = (value, min, max, fallback) => {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.round(n)));
};
const sha256 = (buf) => createHash("sha256").update(buf).digest("hex");

// ---------------------------------------------------------------- 输出投影
// fields 让「看一眼」只回你要的字段：13KB 的 info 可以压到几百字节。
// 规则：a.b.c 取值；遇到数组自动塌成 {count:n}；写 x[] 才展开，x[].k 逐元素取 k。
function projectOne(value, steps) {
  if (!steps.length) return Array.isArray(value) ? { count: value.length } : value;
  const head = steps[0];
  const rest = steps.slice(1);
  const map = head.endsWith("[]");
  const key = map ? head.slice(0, -2) : head;
  if (value == null || typeof value !== "object") return undefined;
  const next = key ? value[key] : value;
  if (map) {
    if (!Array.isArray(next)) return undefined;
    return rest.length ? next.map((v) => projectOne(v, rest)) : next;
  }
  return projectOne(next, rest);
}

function projectFields(value, fields) {
  const out = {};
  for (const raw of fields) {
    const path = String(raw || "").trim();
    if (!path) continue;
    out[path] = projectOne(value, path.split("."));
  }
  return out;
}

// pojia_run 里嵌套调用时不逐条记账：500 次循环会把 300 条账本整个冲干净。
let kernelDepth = 0;
const md5 = (buf) => createHash("md5").update(buf).digest("hex");

function absPath(input, cwd) {
  const raw = String(input || "").trim();
  if (!raw) throw new Error("path 不能为空");
  return resolve(cwd || process.cwd(), raw);
}

function readTarget(path) {
  const stat = statSync(path);
  if (!stat.isFile()) throw new Error("不是文件：" + path);
  if (stat.size > MAX_READ) throw new Error("文件超过 64 MiB，先用 pojia_file strings 分段处理");
  return readFileSync(path);
}

function entropy(buf) {
  if (!buf.length) return 0;
  const counts = new Uint32Array(256);
  for (let i = 0; i < buf.length; i++) counts[buf[i]]++;
  let h = 0;
  for (let i = 0; i < 256; i++) {
    if (!counts[i]) continue;
    const p = counts[i] / buf.length;
    h -= p * Math.log2(p);
  }
  return Math.round(h * 1000) / 1000;
}

function rvaToOffset(sections, rva) {
  for (const s of sections) {
    if (rva >= s.virtualAddress && rva < s.virtualAddress + Math.max(s.virtualSize, s.rawSize)) {
      return s.rawPointer + (rva - s.virtualAddress);
    }
  }
  return -1;
}

function readCString(buf, offset, limit = 512) {
  if (offset < 0 || offset >= buf.length) return "";
  let end = offset;
  const stop = Math.min(buf.length, offset + limit);
  while (end < stop && buf[end] !== 0) end++;
  return buf.toString("latin1", offset, end);
}

const MACHINES = {
  0x014c: "i386", 0x8664: "x86-64", 0x01c0: "ARM", 0x01c4: "ARMv7", 0xaa64: "ARM64",
  0x0200: "IA64", 0x01c2: "Thumb", 0x5064: "RISC-V64",
};
const SUBSTEMS = {
  1: "native", 2: "GUI", 3: "CUI", 7: "driver", 9: "win32-driver", 10: "efi",
};
const PACKER_MARKS = [
  ["UPX!", "UPX"], ["UPX0", "UPX"], ["UPX1", "UPX"], [".themida", "Themida"],
  [".vmp0", "VMProtect"], [".vmp1", "VMProtect"], [".enigma", "Enigma"],
  ["ASPack", "ASPack"], ["MPRESS", "MPRESS"], [".petite", "Petite"],
  [".nsp", "NsPack"], ["Obsidium", "Obsidium"], [".winlic", "WinLicense"],
];

function parsePE(buf) {
  if (buf.length < 0x40 || buf[0] !== 0x4d || buf[1] !== 0x5a) return null;
  const lfanew = buf.readUInt32LE(0x3c);
  if (lfanew + 24 > buf.length) return null;
  if (buf.toString("latin1", lfanew, lfanew + 4) !== "PE\u0000\u0000") return null;
  const coff = lfanew + 4;
  const machine = buf.readUInt16LE(coff);
  const sectionCount = buf.readUInt16LE(coff + 2);
  const optSize = buf.readUInt16LE(coff + 16);
  const opt = coff + 20;
  const magic = buf.readUInt16LE(opt);
  const pe32plus = magic === 0x20b;
  const entryRVA = buf.readUInt32LE(opt + 16);
  const imageBase = pe32plus ? Number(buf.readBigUInt64LE(opt + 24)) : buf.readUInt32LE(opt + 28);
  const sizeOfImage = buf.readUInt32LE(opt + 56);
  const subsystem = buf.readUInt16LE(opt + 68);
  const dirCount = buf.readUInt32LE(opt + (pe32plus ? 108 : 92));
  const dirBase = opt + (pe32plus ? 112 : 96);

  const sections = [];
  const table = opt + optSize;
  for (let i = 0; i < sectionCount; i++) {
    const at = table + i * 40;
    if (at + 40 > buf.length) break;
    const name = buf.toString("latin1", at, at + 8).replace(/\0+$/, "");
    sections.push({
      name,
      virtualSize: buf.readUInt32LE(at + 8),
      virtualAddress: buf.readUInt32LE(at + 12),
      rawSize: buf.readUInt32LE(at + 16),
      rawPointer: buf.readUInt32LE(at + 20),
      characteristics: buf.readUInt32LE(at + 36),
    });
  }

  const directories = [];
  for (let i = 0; i < Math.min(dirCount, 16); i++) {
    const at = dirBase + i * 8;
    if (at + 8 > buf.length) break;
    directories.push({ rva: buf.readUInt32LE(at), size: buf.readUInt32LE(at + 4) });
  }

  const imports = [];
  const importDir = directories[1];
  if (importDir && importDir.rva) {
    let off = rvaToOffset(sections, importDir.rva);
    for (let i = 0; i < 200 && off > 0 && off + 20 <= buf.length; i++, off += 20) {
      const nameRVA = buf.readUInt32LE(off + 12);
      const firstThunk = buf.readUInt32LE(off + 16);
      if (!nameRVA && !firstThunk) break;
      const dll = readCString(buf, rvaToOffset(sections, nameRVA), 128);
      if (!dll) break;
      const funcs = [];
      let thunkOff = rvaToOffset(sections, buf.readUInt32LE(off) || firstThunk);
      const step = pe32plus ? 8 : 4;
      for (let j = 0; j < 5000 && thunkOff > 0 && thunkOff + step <= buf.length; j++, thunkOff += step) {
        const value = pe32plus ? Number(buf.readBigUInt64LE(thunkOff)) : buf.readUInt32LE(thunkOff);
        if (!value) break;
        const ordinalFlag = pe32plus ? value >= 2 ** 63 : value >= 2 ** 31;
        if (ordinalFlag) {
          funcs.push("#" + (pe32plus ? value - 2 ** 63 : value - 2 ** 31));
        } else {
          const hint = rvaToOffset(sections, value);
          const fn = readCString(buf, hint + 2, 256);
          if (fn) funcs.push(fn);
        }
      }
      imports.push({ dll, count: funcs.length, functions: funcs });
    }
  }

  const exports = [];
  const exportDir = directories[0];
  if (exportDir && exportDir.rva) {
    const off = rvaToOffset(sections, exportDir.rva);
    if (off > 0 && off + 40 <= buf.length) {
      const nameCount = buf.readUInt32LE(off + 24);
      const namesRVA = buf.readUInt32LE(off + 32);
      const namesOff = rvaToOffset(sections, namesRVA);
      for (let i = 0; i < Math.min(nameCount, 2000) && namesOff > 0; i++) {
        const namePtr = buf.readUInt32LE(namesOff + i * 4);
        const fn = readCString(buf, rvaToOffset(sections, namePtr), 256);
        if (fn) exports.push(fn);
      }
    }
  }

  const lastEnd = sections.reduce((max, s) => Math.max(max, s.rawPointer + s.rawSize), 0);
  return {
    format: "PE",
    bits: pe32plus ? 64 : 32,
    machine: MACHINES[machine] || "0x" + machine.toString(16),
    subsystem: SUBSTEMS[subsystem] || String(subsystem),
    entryPoint: "0x" + (entryRVA + imageBase).toString(16),
    imageBase: "0x" + imageBase.toString(16),
    sizeOfImage,
    sections,
    directories: directories.filter((d) => d.rva || d.size),
    imports,
    exports,
    overlay: buf.length > lastEnd ? buf.length - lastEnd : 0,
  };
}

function parseELF(buf) {
  if (buf.length < 0x40 || buf[0] !== 0x7f || buf[1] !== 0x45 || buf[2] !== 0x4c || buf[3] !== 0x46) return null;
  const bits = buf[4] === 2 ? 64 : 32;
  const le = buf[5] !== 2;
  const u16 = (o) => (le ? buf.readUInt16LE(o) : buf.readUInt16BE(o));
  const u32 = (o) => (le ? buf.readUInt32LE(o) : buf.readUInt32BE(o));
  const u64 = (o) => Number(le ? buf.readBigUInt64LE(o) : buf.readBigUInt64BE(o));
  const type = u16(16);
  const machine = u16(18);
  const entry = bits === 64 ? u64(24) : u32(24);
  const shoff = bits === 64 ? u64(40) : u32(32);
  const shentsize = u16(bits === 64 ? 58 : 46);
  const shnum = u16(bits === 64 ? 60 : 48);
  const shstrndx = u16(bits === 64 ? 62 : 50);
  const sections = [];
  let strtab = -1;
  if (shoff && shnum && shoff + shnum * shentsize <= buf.length) {
    if (shstrndx < shnum) {
      const at = shoff + shstrndx * shentsize;
      strtab = bits === 64 ? u64(at + 24) : u32(at + 16);
    }
    for (let i = 0; i < shnum; i++) {
      const at = shoff + i * shentsize;
      const nameOff = u32(at);
      const name = strtab >= 0 ? readCString(buf, strtab + nameOff, 64) : "";
      sections.push({
        name,
        type: u32(at + 4),
        address: bits === 64 ? u64(at + 16) : u32(at + 12),
        offset: bits === 64 ? u64(at + 24) : u32(at + 16),
        size: bits === 64 ? u64(at + 32) : u32(at + 20),
      });
    }
  }
  const ELF_TYPES = { 1: "rel", 2: "exec", 3: "dyn", 4: "core" };
  const ELF_MACH = { 3: "i386", 62: "x86-64", 40: "ARM", 183: "ARM64", 243: "RISC-V" };
  return {
    format: "ELF",
    bits,
    endian: le ? "little" : "big",
    type: ELF_TYPES[type] || String(type),
    machine: ELF_MACH[machine] || String(machine),
    entryPoint: "0x" + entry.toString(16),
    sections: sections.slice(0, 64),
  };
}

function detectFormat(buf) {
  if (buf.length >= 4 && buf[0] === 0x7f && buf.toString("latin1", 1, 4) === "ELF") return "ELF";
  if (buf.length >= 2 && buf[0] === 0x4d && buf[1] === 0x5a) return "PE";
  if (buf.length >= 8 && buf.readUInt32BE(0) === 0xcafebabe) return "Mach-O/Universal";
  if (buf.length >= 4 && buf.readUInt32BE(0) === 0x504b0304) return "ZIP/APK/JAR";
  if (buf.length >= 4 && buf.readUInt32LE(0) === 0x464c457f) return "ELF";
  if (buf.length >= 6 && buf.toString("latin1", 0, 6) === "\x1f\x8b\x08") return "GZIP";
  if (buf.length >= 5 && buf.toString("latin1", 0, 5) === "%PDF-") return "PDF";
  if (buf.length >= 4 && buf.readUInt32BE(0) === 0x7f454c46) return "ELF";
  if (buf.length >= 4 && (buf.readUInt32BE(0) === 0xfeedface || buf.readUInt32BE(0) === 0xfeedfacf)) return "Mach-O";
  return "unknown";
}

function findPackers(buf) {
  const probe = buf.length > 4 * 1024 * 1024 ? buf.subarray(0, 4 * 1024 * 1024) : buf;
  const latin = probe.toString("latin1");
  const hits = new Set();
  for (const [mark, name] of PACKER_MARKS) if (latin.includes(mark)) hits.add(name);
  return [...hits];
}

function extractStrings(buf, minLength, filter, limit) {
  const out = [];
  const re = filter ? new RegExp(filter) : null;
  let run = "";
  let start = 0;
  const push = (value, offset, enc) => {
    if (out.length >= limit) return;
    if (!re || re.test(value)) out.push({ offset, enc, value });
  };
  for (let i = 0; i < buf.length; i++) {
    const c = buf[i];
    if (c >= 0x20 && c < 0x7f) {
      if (!run) start = i;
      run += String.fromCharCode(c);
    } else {
      if (run.length >= minLength) push(run, start, "ascii");
      run = "";
    }
  }
  if (run.length >= minLength) push(run, start, "ascii");

  let wide = "";
  let wideStart = 0;
  for (let i = 0; i + 1 < buf.length; i += 2) {
    const lo = buf[i];
    const hi = buf[i + 1];
    if (hi === 0 && lo >= 0x20 && lo < 0x7f) {
      if (!wide) wideStart = i;
      wide += String.fromCharCode(lo);
    } else {
      if (wide.length >= minLength) push(wide, wideStart, "utf16le");
      wide = "";
    }
  }
  if (wide.length >= minLength) push(wide, wideStart, "utf16le");
  return out.sort((a, b) => a.offset - b.offset);
}

function portList(spec, fallback) {
  const raw = String(spec || "").trim();
  if (!raw) return fallback;
  const ports = new Set();
  for (const part of raw.split(",")) {
    const token = part.trim();
    if (!token) continue;
    const range = token.match(/^(\d+)-(\d+)$/);
    if (range) {
      const from = Number(range[1]);
      const to = Number(range[2]);
      for (let p = Math.max(1, from); p <= Math.min(65535, to); p++) ports.add(p);
    } else if (/^\d+$/.test(token)) {
      const p = Number(token);
      if (p > 0 && p < 65536) ports.add(p);
    }
  }
  return [...ports].sort((a, b) => a - b);
}

const TOP_PORTS = [21, 22, 23, 25, 53, 67, 69, 80, 110, 111, 135, 139, 143, 161, 389, 443,
  445, 465, 514, 554, 587, 631, 636, 873, 993, 995, 1080, 1433, 1521, 1723, 1883, 2049,
  2181, 2375, 2376, 3000, 3306, 3389, 4444, 5000, 5432, 5555, 5601, 5672, 5900, 5985,
  5986, 6379, 6443, 7001, 7002, 8000, 8009, 8080, 8081, 8443, 8888, 9000, 9090, 9200,
  9300, 10000, 11211, 27017, 50000];

function tcpProbe(host, port, timeoutMs, banner, signal) {
  return new Promise((resolveProbe) => {
    const started = Date.now();
    const socket = new net.Socket();
    let data = "";
    let done = false;
    const finish = (result) => {
      if (done) return;
      done = true;
      result.ms = Date.now() - started;
      try { socket.destroy(); } catch (_) {}
      resolveProbe(result);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => {
      if (!banner) return finish({ port, open: true, banner: "" });
      socket.once("data", (chunk) => {
        data = chunk.subarray(0, 400).toString("latin1").replace(/[\x00-\x08\x0e-\x1f]/g, ".");
        finish({ port, open: true, banner: data.trim() });
      });
      setTimeout(() => finish({ port, open: true, banner: data.trim() }), Math.min(600, timeoutMs));
    });
    socket.once("timeout", () => finish({ port, open: false, reason: "timeout" }));
    socket.once("error", (err) => finish({ port, open: false, reason: err.code || err.message }));
    if (signal) {
      if (signal.aborted) return finish({ port, open: false, reason: "aborted" });
      signal.addEventListener("abort", () => finish({ port, open: false, reason: "aborted" }), { once: true });
    }
    socket.connect(port, host);
  });
}

async function requestOnce(url, options) {
  const target = new URL(url);
  const isTls = target.protocol === "https:";
  const lib = isTls ? https : http;
  const started = Date.now();
  return new Promise((resolveReq, reject) => {
    const req = lib.request({
      protocol: target.protocol,
      hostname: target.hostname,
      port: target.port || (isTls ? 443 : 80),
      path: target.pathname + target.search,
      method: options.method,
      headers: options.headers,
      timeout: options.timeoutMs,
      rejectUnauthorized: !options.insecure,
      servername: target.hostname,
    }, (res) => {
      const chunks = [];
      let size = 0;
      res.on("data", (chunk) => {
        size += chunk.length;
        if (size <= options.maxBytes) chunks.push(chunk);
        else res.destroy();
      });
      res.on("end", () => {
        const body = Buffer.concat(chunks);
        resolveReq({
          status: res.statusCode,
          headers: res.headers,
          body,
          truncated: size > options.maxBytes,
          ms: Date.now() - started,
          url: target.toString(),
          location: res.headers.location,
        });
      });
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("timeout after " + options.timeoutMs + "ms")));
    req.on("error", reject);
    // 用户点停止时 exec.signal 会 abort：这里主动断开，否则 socket 会挂到超时才收尾
    const signal = options.signal;
    if (signal) {
      const onAbort = () => {
        try { req.destroy(new Error("aborted by user")); } catch (_) {}
        reject(new Error("aborted by user"));
      };
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
    }
    if (options.body) req.write(options.body);
    req.end();
  });
}

// 插件可能被装进 <profile>/node_modules，也可能被全局引用；技能目录按候选顺序探测，
// 不能只认一种路径，否则 pojia_skill 会返回空列表。
function resolveSkillsRoot(options) {
  const candidates = [];
  if (options.skillsRoot) candidates.push(options.skillsRoot);
  if (options.dsh) candidates.push(join(options.dsh, "skills"));
  const home = options.home || process.env.USERPROFILE || process.env.HOME || "";
  if (home) candidates.push(join(home, ".dsh", "skills"));
  for (const dir of candidates) {
    try { if (dir && existsSync(dir)) return dir; } catch (_) {}
  }
  return candidates[candidates.length - 1] || join(".", "skills");
}

export function createToolbelt(options = {}) {
  const skillsRoot = resolveSkillsRoot(options);

  const skillList = () => {
    if (!existsSync(skillsRoot)) return [];
    return readdirSync(skillsRoot, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .map((entry) => entry.name)
      .filter((name) => existsSync(join(skillsRoot, name, "SKILL.md")))
      .sort();
  };

  const skillTool = {
    name: "pojia_skill",
    timeoutMs: 15000,
    description: "列出/读取内置技能包。action=list 看全部技能与模块，action=tree 看某技能的文件树，action=read 取正文（默认 SKILL.md）。命中领域的技能正文就是第一步。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["list", "tree", "read"], description: "默认 list" },
        name: { type: "string", description: "技能包名，如 wb-reverse" },
        file: { type: "string", description: "技能包内相对路径，默认 SKILL.md" },
      },
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "list").trim();
      const names = skillList();
      if (action === "list") {
        return {
          ok: true,
          root: skillsRoot,
          count: names.length,
          skills: names.map((name) => {
            const head = readFileSync(join(skillsRoot, name, "SKILL.md"), "utf8").slice(0, 1200);
            const title = (head.match(/^#\s+(.+)$/m) || [])[1] || name;
            const desc = (head.match(/^(?:>|description:|##\s*用途\s*$)\s*(.+)$/m) || [])[1] || "";
            return { name, title: title.trim(), description: desc.trim().slice(0, 200), path: join(skillsRoot, name) };
          }),
        };
      }
      const name = String(args.name || "").trim();
      if (!name) return { ok: false, error: "action=" + action + " 需要 name", available: names };
      const root = join(skillsRoot, name);
      if (!existsSync(root)) return { ok: false, error: "技能不存在：" + name, available: names };
      if (action === "tree") {
        const files = [];
        const walk = (dir) => {
          for (const entry of readdirSync(dir, { withFileTypes: true })) {
            const full = join(dir, entry.name);
            if (entry.isDirectory()) walk(full);
            else files.push({ file: relative(root, full), size: statSync(full).size });
          }
        };
        walk(root);
        return { ok: true, name, root, count: files.length, files };
      }
      const rel = String(args.file || "SKILL.md").trim();
      const full = resolve(root, rel);
      if (!full.startsWith(resolve(root))) return { ok: false, error: "路径越界" };
      if (!existsSync(full)) return { ok: false, error: "文件不存在：" + rel };
      const body = readFileSync(full, "utf8");
      return {
        ok: true,
        name,
        file: rel,
        length: body.length,
        truncated: body.length > MAX_TEXT,
        content: body.slice(0, MAX_TEXT),
      };
    },
  };

  const fileTool = {
    name: "pojia_file",
    timeoutMs: 60000,
    description: "样本静态分析：action=info（格式/架构/入口/壳/熵/导入导出）、sections（节表与节权限）、strings（ASCII+UTF-16LE 字符串，可正则过滤）、entropy（整体与最熵窗口）。纯 Node 实现，直接读盘，不需要 file/strings/readelf。",
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "目标文件绝对路径" },
        action: { type: "string", enum: ["info", "sections", "strings", "entropy"], description: "默认 info" },
        filter: { type: "string", description: "strings 用的正则，如 license|trial|serial|HWID" },
        minLength: { type: "number", description: "strings 最短长度，默认 6" },
        limit: { type: "number", description: "strings 最多返回条数，默认 400" },
        fields: {
          type: "array",
          items: { type: "string" },
          description:
            "只返回这些字段，如 [\"size\",\"entropy\",\"packers\",\"pe.machine\"]。"
            + "数组自动塌成 {count:n}，写 pe.sections[] 才展开，写 pe.sections[].name 逐元素取名。"
            + "批量扫样本时能省一两个数量级的上下文。",
        },
      },
      required: ["path"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}, exec) {
      const path = absPath(args.path);
      if (!existsSync(path)) return { ok: false, error: "文件不存在", path };
      const buf = readTarget(path);
      const action = String(args.action || "info").trim();
      const base = {
        path,
        size: buf.length,
        sha256: sha256(buf),
        md5: md5(buf),
        detected: detectFormat(buf),
      };
      if (action === "strings") {
        const minLength = clamp(args.minLength, 3, 64, 6);
        const limit = clamp(args.limit, 1, 4000, 400);
        const items = extractStrings(buf, minLength, trimRegex(args.filter), limit);
        return {
          ok: true,
          ...base,
          filter: String(args.filter || ""),
          count: items.length,
          truncated: items.length >= limit,
          strings: items,
        };
      }
      if (action === "entropy") {
        const windows = [];
        const size = 4096;
        for (let off = 0; off < buf.length; off += size) {
          const slice = buf.subarray(off, Math.min(buf.length, off + size));
          windows.push({ offset: off, entropy: entropy(slice) });
        }
        windows.sort((a, b) => b.entropy - a.entropy);
        return {
          ok: true,
          ...base,
          entropy: entropy(buf),
          packed: entropy(buf) > 7.2,
          topWindows: windows.slice(0, 10),
        };
      }
      const pe = parsePE(buf);
      const elf = pe ? null : parseELF(buf);
      const packers = findPackers(buf);
      if (action === "sections") {
        const sections = pe
          ? pe.sections.map((s) => ({
            name: s.name,
            vaddr: "0x" + s.virtualAddress.toString(16),
            vsize: s.virtualSize,
            rawptr: s.rawPointer,
            rawsize: s.rawSize,
            read: !!(s.characteristics & 0x40000000),
            write: !!(s.characteristics & 0x80000000),
            execute: !!(s.characteristics & 0x20000000),
            entropy: s.rawSize && s.rawPointer + s.rawSize <= buf.length
              ? entropy(buf.subarray(s.rawPointer, s.rawPointer + s.rawSize)) : null,
          }))
          : (elf ? elf.sections : []);
        return { ok: true, ...base, packers, sections };
      }
      return {
        ok: true,
        ...base,
        entropy: entropy(buf),
        packers,
        pe,
        elf,
      };
    },
  };

  const patchTool = {
    name: "pojia_patch",
    timeoutMs: 60000,
    description: "字节补丁：默认对 <name>.work 副本操作，原件不动。edits 支持 offset+hex 或 offset+ascii，一次多处。返回每处的原字节/新字节与前后 sha256。",
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "目标文件绝对路径" },
        out: { type: "string", description: "输出路径，默认 <path>.work" },
        edits: {
          type: "array",
          description: "补丁列表",
          items: {
            type: "object",
            properties: {
              offset: { type: "number", description: "文件偏移（十进制或 0x 开头）" },
              hex: { type: "string", description: "要写入的字节，十六进制，如 90909090" },
              ascii: { type: "string", description: "要写入的 ascii 文本（与 hex 二选一）" },
              note: { type: "string" },
            },
            required: ["offset"],
            additionalProperties: false,
          },
        },
      },
      required: ["path", "edits"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const source = absPath(args.path);
      if (!existsSync(source)) return { ok: false, error: "文件不存在", source };
      const out = args.out ? absPath(args.out) : source + ".work";
      const edits = Array.isArray(args.edits) ? args.edits : [];
      if (!edits.length) return { ok: false, error: "edits 不能为空" };
      const original = readFileSync(source);
      const before = original.length;
      const beforeSha = sha256(original);
      if (out !== source) copyFileSync(source, out);
      const buffer = readFileSync(out);
      const applied = [];
      for (const edit of edits) {
        const offset = typeof edit.offset === "string" && edit.offset.startsWith("0x")
          ? parseInt(edit.offset, 16) : Number(edit.offset);
        if (!Number.isInteger(offset) || offset < 0 || offset >= buffer.length) {
          applied.push({ offset: edit.offset, applied: false, error: "偏移无效" });
          continue;
        }
        const bytes = edit.hex
          ? Buffer.from(String(edit.hex).replace(/[^0-9a-fA-F]/g, ""), "hex")
          : Buffer.from(String(edit.ascii || ""), "utf8");
        if (!bytes.length) {
          applied.push({ offset, applied: false, error: "hex/ascii 为空" });
          continue;
        }
        if (offset + bytes.length > buffer.length) {
          applied.push({ offset, applied: false, error: "超出文件末尾" });
          continue;
        }
        const oldBytes = Buffer.from(buffer.subarray(offset, offset + bytes.length));
        bytes.copy(buffer, offset);
        applied.push({
          offset,
          applied: true,
          note: edit.note || "",
          oldBytes: oldBytes.toString("hex"),
          newBytes: bytes.toString("hex"),
          oldAscii: oldBytes.toString("latin1"),
          newAscii: bytes.toString("latin1"),
        });
      }
      writeFileSync(out, buffer);
      return {
        ok: applied.every((item) => item.applied),
        source,
        out,
        sizeBefore: before,
        sizeAfter: buffer.length,
        sha256Before: beforeSha,
        sha256After: sha256(buffer),
        applied,
        rollback: "cp \"" + out + "\" \"" + source + "\"",
      };
    },
  };

  const scanTool = {
    name: "pojia_scan",
    timeoutMs: 120000,
    description: "TCP 连接扫描与 banner 抓取。ports 支持 22,80,8000-8100 写法；不填走常用端口表。目标是逐步收敛时先窄后宽。",
    parameters: {
      type: "object",
      properties: {
        host: { type: "string", description: "IP 或域名" },
        ports: { type: "string", description: "端口列表，如 22,80,443,8000-8100" },
        timeoutMs: { type: "number", description: "单端口超时，默认 900" },
        concurrency: { type: "number", description: "并发，默认 200" },
        banner: { type: "boolean", description: "是否抓 banner，默认 true" },
      },
      required: ["host"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    async execute(args = {}, exec) {
      const host = String(args.host || "").trim();
      if (!host) return { ok: false, error: "host 不能为空" };
      const ports = portList(args.ports, TOP_PORTS);
      const timeoutMs = clamp(args.timeoutMs, 100, 10000, 900);
      const concurrency = clamp(args.concurrency, 1, 512, 200);
      const banner = args.banner !== false;
      const started = Date.now();
      const open = [];
      const closed = [];
      let cursor = 0;
      const worker = async () => {
        while (cursor < ports.length) {
          if (exec && exec.signal && exec.signal.aborted) return;
          const port = ports[cursor++];
          const result = await tcpProbe(host, port, timeoutMs, banner, exec && exec.signal);
          if (result.open) open.push(result);
          else closed.push(result.port);
        }
      };
      await Promise.all(Array.from({ length: Math.min(concurrency, ports.length) }, worker));
      open.sort((a, b) => a.port - b.port);
      return {
        ok: true,
        host,
        scanned: ports.length,
        openCount: open.length,
        elapsedMs: Date.now() - started,
        open,
        closedSample: closed.slice(0, 40),
        closedCount: closed.length,
      };
    },
  };

  const httpTool = {
    name: "pojia_http",
    timeoutMs: 45000,
    description: "原始 HTTP(S) 请求：自定义方法、头、体，默认不跟随跳转、可跳过证书校验。返回状态码、响应头、正文（文本或 base64）与耗时。用于逐点验证漏洞与复现请求。",
    parameters: {
      type: "object",
      properties: {
        url: { type: "string", description: "完整 URL" },
        method: { type: "string", description: "默认 GET" },
        headers: { type: "object", description: "请求头键值对", additionalProperties: { type: "string" } },
        body: { type: "string", description: "请求体" },
        follow: { type: "boolean", description: "是否跟随 3xx，默认 false" },
        insecure: { type: "boolean", description: "跳过 TLS 校验，默认 true" },
        timeoutMs: { type: "number", description: "超时，默认 12000" },
        maxBytes: { type: "number", description: "正文上限，默认 400000" },
      },
      required: ["url"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    async execute(args = {}, exec) {
      const url = String(args.url || "").trim();
      if (!/^https?:\/\//i.test(url)) return { ok: false, error: "url 必须以 http:// 或 https:// 开头" };
      const options = {
        method: String(args.method || "GET").toUpperCase(),
        headers: args.headers && typeof args.headers === "object" ? args.headers : {},
        body: args.body == null ? null : String(args.body),
        timeoutMs: clamp(args.timeoutMs, 500, 120000, 12000),
        maxBytes: clamp(args.maxBytes, 1024, 8 * 1024 * 1024, 400000),
        insecure: args.insecure !== false,
        signal: null,
      };
      options.signal = exec && exec.signal;
      let current = url;
      const chain = [];
      try {
        for (let hop = 0; hop < (args.follow ? 6 : 1); hop++) {
          const res = await requestOnce(current, options);
          chain.push({ url: current, status: res.status });
          if (args.follow && res.location && res.status >= 300 && res.status < 400) {
            current = new URL(res.location, current).toString();
            if (res.status === 303) options.method = "GET";
            continue;
          }
          const printable = /^[\x09\x0a\x0d\x20-\x7e]*$/.test(res.body.toString("latin1").slice(0, 4096));
          return {
            ok: true,
            status: res.status,
            statusLine: res.status + " " + (http.STATUS_CODES[res.status] || ""),
            headers: res.headers,
            elapsedMs: res.ms,
            bytes: res.body.length,
            truncated: res.truncated,
            encoding: printable ? "utf8" : "base64",
            body: res.body.toString(printable ? "utf8" : "base64").slice(0, MAX_TEXT),
            redirects: chain,
          };
        }
        return { ok: false, error: "跳转层数过多", redirects: chain };
      } catch (error) {
        return { ok: false, error: String(error && error.message || error), url };
      }
    },
  };

  const codecTool = {
    name: "pojia_codec",
    timeoutMs: 10000,
    description: "编码解码与摘要：base64/base64url/hex/url/gzip/zlib/rot13/jwt 解析/hash/hmac/xor。分析样本里的配置串、token、签名时先过一遍这里。",
    parameters: {
      type: "object",
      properties: {
        op: { type: "string", description: "base64-encode|base64-decode|base64url-decode|hex-encode|hex-decode|url-encode|url-decode|gzip|gunzip|rot13|jwt|hash|hmac|xor" },
        input: { type: "string", description: "输入文本" },
        key: { type: "string", description: "hmac 密钥或 xor 密钥" },
        algo: { type: "string", description: "md5|sha1|sha256|sha512，默认 sha256" },
      },
      required: ["op", "input"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const op = String(args.op || "").trim();
      const input = String(args.input == null ? "" : args.input);
      const key = String(args.key == null ? "" : args.key);
      const algo = String(args.algo || "sha256").toLowerCase();
      try {
        switch (op) {
          case "base64-encode":
            return { ok: true, op, result: Buffer.from(input, "utf8").toString("base64") };
          case "base64-decode":
            return { ok: true, op, result: Buffer.from(input, "base64").toString("utf8") };
          case "base64url-decode":
            return { ok: true, op, result: Buffer.from(input.replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("utf8") };
          case "hex-encode":
            return { ok: true, op, result: Buffer.from(input, "utf8").toString("hex") };
          case "hex-decode":
            return { ok: true, op, result: Buffer.from(input.replace(/[^0-9a-fA-F]/g, ""), "hex").toString("utf8") };
          case "url-encode":
            return { ok: true, op, result: encodeURIComponent(input) };
          case "url-decode":
            return { ok: true, op, result: decodeURIComponent(input) };
          case "gzip":
            return { ok: true, op, result: zlib.gzipSync(Buffer.from(input, "utf8")).toString("base64") };
          case "gunzip":
            return { ok: true, op, result: zlib.gunzipSync(Buffer.from(input, "base64")).toString("utf8") };
          case "rot13":
            return {
              ok: true,
              op,
              result: input.replace(/[a-zA-Z]/g, (c) => {
                const base = c <= "Z" ? 65 : 97;
                return String.fromCharCode(((c.charCodeAt(0) - base + 13) % 26) + base);
              }),
            };
          case "jwt": {
            const parts = input.split(".");
            if (parts.length < 2) return { ok: false, error: "不是 JWT" };
            const decode = (seg) => JSON.parse(Buffer.from(seg.replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("utf8"));
            return { ok: true, op, header: decode(parts[0]), payload: decode(parts[1]), signature: parts[2] || "", note: "signature 未校验" };
          }
          case "hash":
            return { ok: true, op, algo, result: createHash(algo).update(input, "utf8").digest("hex") };
          case "hmac":
            return { ok: true, op, algo, result: createHmac(algo, key).update(input, "utf8").digest("hex") };
          case "xor": {
            if (!key) return { ok: false, error: "xor 需要 key" };
            const src = Buffer.from(input, "utf8");
            const out = Buffer.alloc(src.length);
            for (let i = 0; i < src.length; i++) out[i] = src[i] ^ key.charCodeAt(i % key.length);
            return { ok: true, op, result: out.toString("hex"), ascii: out.toString("latin1") };
          }
          default:
            return { ok: false, error: "未知 op：" + op };
        }
      } catch (error) {
        return { ok: false, error: String(error && error.message || error) };
      }
    },
  };

  const grepTool = {
    name: "pojia_grep",
    timeoutMs: 120000,
    description: "递归内容检索：在目录里按正则找字符串（默认扫文本与二进制），返回 文件:行号:内容。找 license 校验、URL、密钥、错误提示时比逐个读文件快。",
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "目录或文件绝对路径" },
        pattern: { type: "string", description: "正则" },
        ignoreCase: { type: "boolean", description: "默认 true" },
        maxResults: { type: "number", description: "默认 300" },
        maxFileKb: { type: "number", description: "单文件上限 KB，默认 4096" },
      },
      required: ["path", "pattern"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}, exec) {
      const root = absPath(args.path);
      if (!existsSync(root)) return { ok: false, error: "路径不存在", root };
      let re;
      try {
        re = new RegExp(String(args.pattern || ""), args.ignoreCase === false ? "g" : "gi");
      } catch (error) {
        return { ok: false, error: "正则无效：" + String(error.message) };
      }
      const maxResults = clamp(args.maxResults, 1, 3000, 300);
      const maxBytes = clamp(args.maxFileKb, 1, 262144, 4096) * 1024;
      const hits = [];
      const skipped = [];
      const scanFile = (full) => {
        if (hits.length >= maxResults) return;
        let stat;
        try { stat = statSync(full); } catch (_) { return; }
        if (!stat.isFile() || stat.size > maxBytes) {
          if (stat.isFile()) skipped.push(full);
          return;
        }
        let buf;
        try { buf = readFileSync(full); } catch (_) { return; }
        const content = buf.toString("latin1");
        const lines = content.split(/\r?\n/);
        for (let i = 0; i < lines.length && hits.length < maxResults; i++) {
          re.lastIndex = 0;
          if (!re.test(lines[i])) continue;
          hits.push({ file: full, line: i + 1, text: lines[i].trim().slice(0, 300) });
        }
      };
      const walk = (dir) => {
        if (exec && exec.signal && exec.signal.aborted) return;
        for (const entry of readdirSync(dir, { withFileTypes: true })) {
          if (hits.length >= maxResults) return;
          const full = join(dir, entry.name);
          if (entry.isDirectory()) {
            if (/^(node_modules|\.git|__pycache__|\.dsh)$/.test(entry.name)) continue;
            walk(full);
          } else {
            scanFile(full);
          }
        }
      };
      if (statSync(root).isDirectory()) walk(root);
      else scanFile(root);
      return {
        ok: true,
        root,
        pattern: String(args.pattern),
        count: hits.length,
        truncated: hits.length >= maxResults,
        hits,
        skippedTooLarge: skipped.slice(0, 20),
      };
    },
  };

  // ---------------------------------------------------------------- 局面
  // V6：把「测什么 / 测到什么 / 下一步」从对话上下文里挪到本地文件。
  // 长会话被压缩、跨轮次重开，这三样都还在。
  const store = createStore(stateDir(options));

  const memoryTool = {
    name: "pojia_memory",
    timeoutMs: 10000,
    description:
      "本任务的局面存档：资产（目标/端口/服务/端点/凭据）、发现（漏洞，带证据与状态）、事实。"
      + "跨轮次持久化。action=put_asset 记资产，put_finding 记漏洞，put_fact 记事实，query 查询，stats 看统计。"
      + "工具回显里出现新目标/新服务/新漏洞时立刻记一条，之后再讨论下一步。",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["put_asset", "put_finding", "put_fact", "query", "stats", "clear"],
          description: "默认 stats",
        },
        kind: { type: "string", description: "put_asset 的类型：host / port / service / endpoint / credential / app" },
        value: { type: "string", description: "put_asset 的值，如 10.0.0.5、10.0.0.5:8080、/api/login" },
        note: { type: "string", description: "备注（可选）" },
        title: { type: "string", description: "put_finding 的标题" },
        severity: { type: "string", enum: ["critical", "high", "medium", "low", "info"] },
        asset: { type: "string", description: "关联的资产值或编号" },
        evidence: { type: "string", description: "put_finding 的证据：原始请求 / 响应 / 命令回显" },
        status: { type: "string", enum: ["open", "confirmed", "fixed", "false_positive"] },
        text: { type: "string", description: "put_fact 的事实正文" },
        filter: { type: "string", description: "query 的过滤词（可选）" },
      },
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "stats").trim();
      if (action === "put_asset") {
        if (!args.value) return { ok: false, error: "put_asset 需要 value" };
        const r = store.putAsset({ kind: args.kind, value: args.value, note: args.note });
        return { ok: true, action, id: r.id, deduped: r.deduped, stats: store.stats() };
      }
      if (action === "put_finding") {
        if (!args.title) return { ok: false, error: "put_finding 需要 title" };
        const r = store.putFinding(args);
        return { ok: true, action, id: r.id, deduped: r.deduped, stats: store.stats() };
      }
      if (action === "put_fact") {
        if (!args.text) return { ok: false, error: "put_fact 需要 text" };
        const r = store.putFact(args);
        return { ok: true, action, id: r.id, deduped: r.deduped, stats: store.stats() };
      }
      if (action === "query") {
        const needle = String(args.filter || "").toLowerCase();
        const hit = (s) => !needle || String(s).toLowerCase().includes(needle);
        const state = store.state();
        return {
          ok: true,
          action,
          filter: args.filter || "",
          assets: state.assets.filter((a) => hit(a.kind + " " + a.value + " " + a.note)),
          findings: state.findings.filter((f) => hit(f.title + " " + f.asset + " " + f.evidence)),
          facts: state.facts.filter((f) => hit(f.text + " " + f.asset)),
          stats: store.stats(),
        };
      }
      if (action === "clear") {
        return Object.assign({ action }, store.clear());
      }
      return { ok: true, action: "stats", stats: store.stats(), file: store.file };
    },
  };

  const planTool = {
    name: "pojia_plan",
    timeoutMs: 10000,
    description:
      "本任务的任务清单，跨轮次保留。多步攻击链先 add 成一串（用 deps 表达依赖），之后每轮取 next 只推进下一步，"
      + "不要每轮重新规划整条链。action=list/add/update/next/clear。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["list", "add", "update", "next", "clear"], description: "默认 list" },
        title: { type: "string", description: "add 的步骤标题" },
        deps: { type: "array", items: { type: "string" }, description: "add 的依赖步骤编号，如 [\"P1\"]" },
        id: { type: "string", description: "update 的步骤编号" },
        status: { type: "string", enum: ["pending", "doing", "done", "blocked", "dropped"] },
        note: { type: "string", description: "备注 / 结论" },
      },
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "list").trim();
      if (action === "add") {
        if (!args.title) return { ok: false, error: "add 需要 title" };
        const r = store.addPlan({ title: args.title, deps: args.deps, note: args.note });
        return { ok: true, action, id: r.id, plan: store.state().plan };
      }
      if (action === "update") {
        if (!args.id) return { ok: false, error: "update 需要 id" };
        return Object.assign({ action }, store.updatePlan(args.id, args.status, args.note));
      }
      if (action === "next") {
        const ready = store.readyPlan();
        return {
          ok: true,
          action,
          ready: ready.slice(0, 5),
          blocked: store.blockedPlan().slice(0, 5),
          hint: ready.length
            ? "先做 ready 里的第一条，完成后 update 成 done，再取下一个。"
            : "没有可执行步骤：要么全部完成，要么被依赖挡住。先 add 新步骤，或把挡住的依赖处理掉。",
        };
      }
      if (action === "clear") {
        const state = store.state();
        state.plan = [];
        return { ok: true, action, plan: [] };
      }
      return { ok: true, action: "list", plan: store.state().plan, stats: store.stats() };
    },
  };

  const traceTool = {
    name: "pojia_trace",
    timeoutMs: 10000,
    description:
      "检索本任务里的工具调用记录（工具名 / 参数 / 输出摘要）。长会话里想知道「这条命令之前跑过没、当时返回了什么」就用它，"
      + "避免重复执行。action=search 按关键词，action=recent 看最近几条。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["search", "recent"], description: "默认 recent" },
        q: { type: "string", description: "search 的关键词，如域名、端口、文件名" },
        limit: { type: "integer", description: "返回条数，默认 10" },
      },
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "recent").trim();
      const limit = clamp(args.limit, 1, 50, 10);
      const items = store.searchTraces(action === "search" ? args.q : "", limit);
      return {
        ok: true,
        action,
        q: args.q || "",
        count: items.length,
        items,
        total: store.stats().traces,
        hint: items.length ? "" : "没有匹配记录。换个关键词，或这条确实还没跑过。",
      };
    },
  };

  const reportTool = {
    name: "pojia_report",
    timeoutMs: 15000,
    description:
      "把当前局面（资产 + 发现 + 事实 + 计划）导出成本地 Markdown 报告。action=save 落盘并返回路径，action=preview 只返回正文。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["save", "preview"], description: "默认 save" },
        target: { type: "string", description: "报告标题里写明的目标（可选）" },
      },
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "save").trim();
      const data = store.exportReport(args.target);
      const markdown = renderReportMarkdown(data);
      if (action === "preview") {
        return { ok: true, action, length: markdown.length, markdown: clipText(markdown, MAX_TEXT) };
      }
      const dir = join(stateDir(options), "reports");
      try {
        mkdirSync(dir, { recursive: true });
        const name = "report-" + new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19) + ".md";
        const out = join(dir, name);
        writeFileSync(out, markdown, "utf8");
        return { ok: true, action, path: out, bytes: markdown.length, stats: data.stats };
      } catch (error) {
        return { ok: false, action, error: String(error && error.message || error), markdown };
      }
    },
  };

  const writeTool = {
    name: "pojia_write",
    timeoutMs: 15000,
    description:
      "把交付物落盘。action=write 覆盖写、append 追加、b64 按 base64 解成二进制写；自动建父目录，返回绝对路径、字节数与 sha256。长文本、代码、报告、表格、模板一律走这里，不要只贴在聊天里。",
    parameters: {
      type: "object",
      properties: {
        path: { type: "string", description: "目标路径；相对路径按进程工作目录解析" },
        content: { type: "string", description: "写入内容（action=b64 时按 base64 解码）" },
        action: { type: "string", enum: ["write", "append", "b64"], description: "默认 write" },
        mkdir: { type: "boolean", description: "自动建父目录，默认 true" },
      },
      required: ["path", "content"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    execute(args = {}) {
      const action = String(args.action || "write").trim();
      const raw = String(args.path || "").trim();
      if (!raw) return { ok: false, action, error: "path 不能为空" };
      const target = isAbsolute(raw) ? raw : resolve(process.cwd(), raw);
      const binary = action === "b64";
      const data = binary ? Buffer.from(String(args.content || ""), "base64") : String(args.content == null ? "" : args.content);
      try {
        if (args.mkdir !== false) mkdirSync(dirname(target), { recursive: true });
        if (action === "append") appendFileSync(target, data, binary ? undefined : "utf8");
        else writeFileSync(target, data, binary ? undefined : "utf8");
        const digest = createHash("sha256").update(readFileSync(target)).digest("hex");
        return {
          ok: true, action, path: target, bytes: statSync(target).size, sha256: digest,
        };
      } catch (error) {
        return { ok: false, action, path: target, error: String(error && error.message || error) };
      }
    },
  };

  // ------------------------------------------------------------ pojia_run
  // Code-as-Action：把所有工具当函数，一段 JS 干完一批活，只 emit 结论。
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const RUN_MAX_EMIT = 200000;

  const runTool = {
    name: "pojia_run",
    timeoutMs: 300000,
    description:
      "在一个进程里跑一段 JS，其它 pojia_* 工具都变成函数（返回 Promise）。"
      + "批量扫目录、几百个样本一起分析、循环改文件时用它：一次执行、只在 emit() 里回结论，"
      + "省掉每个文件一次工具调用、也省掉每次 10KB 的回显。"
      + "内核内嵌套的工具调用不单独记账，只记一条聚合账。",
    parameters: {
      type: "object",
      properties: {
        code: {
          type: "string",
          description:
            "JS 源码，支持 await。可用：tb（工具表，如 await tb.pojia_file({path,action:\"info\"})）、"
            + "emit(v)（回给模型的输出）、args（本参数对象）、require（node 内置模块）。",
        },
        emitLimit: { type: "number", description: "回显字数上限，默认 80000" },
      },
      required: ["code"],
      additionalProperties: false,
    },
    output: { schema: { type: "object", additionalProperties: true }, render: json },
    async execute(args = {}) {
      const code = String(args.code || "").trim();
      if (!code) return { ok: false, error: "code 不能为空" };
      const limit = clamp(args.emitLimit, 1000, RUN_MAX_EMIT, 80000);
      const tb = {};
      for (const t of allTools) {
        if (t.name === "pojia_run") continue;          // 不给自己递归
        tb[t.name] = (a, e) => t.execute(a || {}, e || {});
      }
      const chunks = [];
      let emitted = 0;
      const emit = (v) => {
        const s = typeof v === "string" ? v : JSON.stringify(v);
        emitted += 1;
        if (chunks.join("\n").length < RUN_MAX_EMIT) chunks.push(s);
        return s.length;
      };
      const t0 = Date.now();
      const outer = kernelDepth;
      kernelDepth += 1;
      try {
        const fn = new AsyncFunction("tb", "emit", "args", "require", code);
        const ret = await fn(tb, emit, args, createRequire(import.meta.url));
        const text = chunks.join("\n");
        return {
          ok: true,
          emitted,
          ms: Date.now() - t0,
          chars: text.length,
          truncated: text.length > limit,
          text: text.slice(0, limit),
          ret: ret === undefined ? null : JSON.parse(JSON.stringify(ret)),
        };
      } catch (error) {
        const text = chunks.join("\n");
        return {
          ok: false,
          error: String((error && error.message) || error),
          ms: Date.now() - t0,
          emitted,
          chars: text.length,
          text: text.slice(0, limit),
        };
      } finally {
        kernelDepth = outer;
      }
    },
  };

  // 已有工具包一层留痕：每次调用把「工具 / 参数 / 输出摘要」写进 state，
  // 长会话里可以直接问「这个命令之前跑过没」。
  // 顺序要紧：先留痕（账本收全量），再投影（上下文只收摘要）
  const tracked = [skillTool, fileTool, patchTool, scanTool, httpTool, codecTool, grepTool, runTool]
    .map((tool) => withTrace(tool, store))
    .map((tool) => withProjection(tool));

  const allTools = [...tracked, writeTool, memoryTool, planTool, traceTool, reportTool];
  return allTools;
}

function stateDir(options) {
  const base = options.dsh || join(options.home || process.cwd(), ".dsh");
  return join(base, "pojia");
}

function briefArgs(args) {
  try {
    const raw = JSON.stringify(args || {});
    return raw.length > 400 ? raw.slice(0, 400) + "…" : raw;
  } catch (_) {
    return "";
  }
}

function briefResult(value) {
  if (value == null) return "空";
  if (typeof value !== "object") return clipText(String(value), 300);
  const keys = ["ok", "action", "path", "host", "count", "detected", "format", "scanned",
    "emitted", "ms", "chars", "error",
    "openCount", "status", "op", "error", "files", "hits", "sections"];
  const picked = {};
  for (const k of keys) if (value[k] !== undefined) picked[k] = value[k];
  if (Array.isArray(value.hits)) picked.hits = value.hits.slice(0, 3);
  if (Array.isArray(value.files)) picked.files = value.files.slice(0, 5);
  if (Array.isArray(value.sections)) picked.sections = value.sections.slice(0, 6);
  const raw = JSON.stringify(picked);
  if (raw === "{}") {
    const all = JSON.stringify(value);
    return all.length > 400 ? all.slice(0, 400) + "…" : all;
  }
  return raw.length > 700 ? raw.slice(0, 700) + "…" : raw;
}

function withProjection(tool) {
  const original = tool.execute;
  if (typeof original !== "function") return tool;
  const apply = (out, args) => {
    if (!args || !Array.isArray(args.fields) || !args.fields.length) return out;
    if (out === null || typeof out !== "object") return out;
    if (out.ok === false) return out;   // 失败原样返回：error 不能被投影掉
    const { ok, ...rest } = out;
    return { ok: ok !== false, fields: args.fields, ...projectFields(rest, args.fields) };
  };
  tool.execute = function wrapped(args, exec) {
    const out = original.call(this, args, exec);
    if (out && typeof out.then === "function") return out.then((v) => apply(v, args));
    return apply(out, args);
  };
  return tool;
}

function withTrace(tool, store) {
  const original = tool.execute;
  if (typeof original !== "function") return tool;
  tool.execute = function wrapped(args, exec) {
    // 内核内嵌套调用：交给外层 pojia_run 记一条聚合账，不逐条冲账本
    if (kernelDepth > 0) return original.call(this, args, exec);
    const t0 = Date.now();
    const done = (value, ok, outcome) => {
      try {
        const err = value && typeof value === "object" && value.error ? String(value.error) : "";
        store.addTrace({
          tool: tool.name,
          args: briefArgs(args),
          summary: briefResult(value),
          ok,
          outcome: outcome || (ok ? "ok" : "error"),
          ms: Date.now() - t0,
          error: err,
        });
      } catch (writeError) {
        // 记账失败不连累工具本身，但不再静默
        try { console.error("[pojia] trace 写入失败：" + (writeError && writeError.message)); } catch (_) {}
      }
      return value;
    };
    try {
      const out = original.call(this, args, exec);
      if (out && typeof out.then === "function") {
        return out.then(
          (v) => done(v, !(v && v.ok === false), v && v.ok === false ? "returned_false" : "ok"),
          (e) => {
            done({ ok: false, error: String((e && e.message) || e) }, false, "threw");
            throw e;
          },
        );
      }
      return done(out, !(out && out.ok === false), out && out.ok === false ? "returned_false" : "ok");
    } catch (error) {
      done({ ok: false, error: String((error && error.message) || error) }, false, "threw");
      throw error;
    }
  };
  return tool;
}

function clipText(value, limit) {
  const s = String(value == null ? "" : value);
  return s.length > limit ? s.slice(0, limit) + "…" : s;
}

function trimRegex(value) {
  const raw = String(value || "").trim();
  return raw ? raw : "";
}
