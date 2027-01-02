"use strict";
// AutoCiv 刷图器 front end. Plain JS, no build step. All server data is inserted via esc() / textContent.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const yn = b => b == null ? "-" : (b ? "是" : "否");
const dash = v => v == null ? "-" : v;

const OFFLINE_MSG = "连不上刷图器后台：控制台窗口可能被关了，请重新打开 SeedScout.exe";
let BADGE_HTML = null;   // header badge as it was before the connection was lost (null = connected)
function setOffline(off) {
  const b = $("#envbadge");
  if (off && BADGE_HTML === null) { BADGE_HTML = b.innerHTML; b.innerHTML = `<span class="bad" title="${OFFLINE_MSG}">后台已断开</span>`; }
  else if (!off && BADGE_HTML !== null) { b.innerHTML = BADGE_HTML; BADGE_HTML = null; }
}
async function api(path, body) {
  const opt = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
  let r;
  try { r = await fetch(path, opt); }
  catch (e) { setOffline(true); throw new Error(OFFLINE_MSG); }   // the server is gone (browser text: "Failed to fetch")
  setOffline(false);
  let j = null;
  try { j = await r.json(); } catch (e) { throw new Error("服务器返回了非 JSON（" + r.status + "）"); }
  if (!r.ok) throw new Error(j && j.error || ("HTTP " + r.status));
  return j;
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), 2500);
}
function setMsg(el, msg, ok) { el.innerHTML = msg ? `<span class="${ok ? "ok" : "bad"}">${esc(msg)}</span>` : ""; }

// ------------------------------------------------------------------ name search
// Every search box: part of the Chinese or English name, or full pinyin / initials; never the type id. A pinyin match
// starts at a character and is all full syllables (the last may be cut short) or all initials.
let PY = null;            // Map character -> readings, from pinyin.js on first use
function pinyinOf(ch) {
  if (!PY) {
    PY = new Map();
    for (const w of (typeof PINYIN === "string" ? PINYIN : "").split(" ")) {
      const s = (/^[a-z]+/.exec(w) || [""])[0], r = s.includes("v") ? [s, s.replace("v", "u")] : [s];
      for (const c of w.slice(s.length)) PY.set(c, (PY.get(c) || []).concat(r));
    }
  }
  return PY.get(ch);
}
const LATIN = {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "ı": "i", "ß": "ss", "æ": "ae", "œ": "oe", "þ": "th"};
// lower case without diacritics, spaces and punctuation ("_" stays) and without the icon / colour codes of game texts
const searchNorm = s => String(s == null ? "" : s).replace(/\[[A-Z][^\]]*\]/g, "").toLowerCase().replace(/[øłđðıßæœþ]/g, c => LATIN[c])
  .normalize("NFD").replace(/[^\p{L}\p{N}_]|\p{Lm}/gu, "");
function syllablesAt(py, i, q) {
  let at = [0];           // how much of q the characters so far can account for
  for (let k = i; k < py.length && at.length; k++) {
    const next = new Set();
    for (const p of at) for (const s of py[k]) {
      if (s.startsWith(q.slice(p))) return true;
      if (q.startsWith(s, p)) next.add(p + s.length);
    }
    at = [...next];
  }
  return false;
}
const initialsAt = (py, i, q) => i + q.length <= py.length && [...q].every((c, k) => py[i + k].some(s => s[0] === c));
let HAY = new WeakMap();  // entry -> its prepared texts; emptied when META is loaded
// q: the text typed ("" matches everything); e: the entry; names(): its names; also(): other shown text, no pinyin
function searchHit(q, e, names, also) {
  if (!q.trim()) return true;
  const n = searchNorm(q); if (!n) return false;
  let h = HAY.get(e);
  if (!h) {
    h = names().map(searchNorm).map(s => ({s, han: [...s].map(c => !!pinyinOf(c)), py: [...s].map(c => pinyinOf(c) || [c])}))
      .concat((also ? also() : []).map(s => ({s: searchNorm(s), han: []})));
    HAY.set(e, h);
  }
  return h.some(t => t.s.includes(n) || (/^[a-z0-9]+$/.test(n) && t.han.some((x, i) => x && (syllablesAt(t.py, i, n) || initialsAt(t.py, i, n)))));
}
const leaderHit = (q, l) => searchHit(q, l, () => [l.leader_zh, l.civ_zh, l.leader_en, l.civ_en]);
const csHit = (q, c) => searchHit(q, c, () => [c.zh, c.en]);

// ------------------------------------------------------------------ tabs
const SETTABS = ["env", "mods", "val", "about"];      // the "设置" group: one top entry, a second row of sub-tabs
function showTab(name) {
  if (!document.getElementById("tab-" + name)) name = "req";
  const inSet = SETTABS.includes(name);
  $$("#tabs a").forEach(a => a.classList.toggle("active", a.dataset.group === "set" ? inSet : a.dataset.tab === name));
  $("#subtabs").classList.toggle("hidden", !inSet);
  $$("#subtabs a").forEach(a => a.classList.toggle("active", a.dataset.tab === name));
  $$(".tab").forEach(s => s.classList.toggle("hidden", s.id !== "tab-" + name));
  document.body.classList.toggle("wide", name === "runs");   // wider card for the results table (app.css)
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  if (name === "runs") loadRuns();
  if (name === "val") loadCaptures();
  if (name === "fav") loadFavs().then(renderFavs);
}
$$("#tabs a, #subtabs a").forEach(a => a.addEventListener("click", () => showTab(a.dataset.tab)));

// ------------------------------------------------------------------ about / footer
function renderAbout(j) {
  const L = j.links || {}, ext = (u, t) => `<a href="${esc(u)}" target="_blank" rel="noopener">${esc(t || u)}</a>`;
  $("#about-ver").textContent = "v" + j.version;
  const rows = [["作者", esc(L.author || "")]];
  if (L.github) rows.push(["源码与下载（GitHub）", ext(L.github)]);
  if (L.releases) rows.push(["新版本", ext(L.releases)]);
  if (L.workshop) rows.push(["创意工坊页面", ext(L.workshop)]);
  if (L.issues) rows.push(["问题反馈", ext(L.issues)]);
  rows.push(["许可证", esc(L.license || "")]);
  $("#about-links").innerHTML = rows.map(r => `<tr><th>${r[0]}</th><td>${r[1]}</td></tr>`).join("");
  $("#foot").innerHTML = `Civ6 Seed Scout 刷图器 v${esc(j.version)} · 作者 ${esc(L.author || "")}` +
    (L.github ? ` · ${ext(L.github, "GitHub")}` : "") + (L.workshop ? ` · ${ext(L.workshop, "创意工坊")}` : "") +
    ` · <a data-about>关于</a>`;
  $("#foot [data-about]").addEventListener("click", () => showTab("about"));
}

// ------------------------------------------------------------------ environment
let ENV = null;
async function loadEnv(refresh) {
  const j = await api("/api/env" + (refresh ? "?refresh=1" : ""));
  ENV = j;
  $("#ver").textContent = "v" + j.version;
  renderAbout(j);
  $("#cfgpath").textContent = j.config_path;
  renderEnv(j);
  renderMods(j);
  return j;
}
// three states: ok (✔ green), error (✘ red: a real problem), info (○ blue: optional / informational, not a problem)
const chkLevel = c => c.level === "info" ? "info" : (c.level === "error" || (!c.level && !c.ok)) ? "bad" : "ok";
const stateSpan = (lvl, text) => `<span class="st ${lvl}">${esc(text)}</span>`;
// data profile banner (hid / vanilla); vanilla is experimental (never compared plot by plot with the game)
const EXP_NOTE = "试验性";
function profileHtml(i, where) {
  if (!i || !i.profile) return "";
  const exp = i.profile === "vanilla";
  const data = i.profile_data || {};
  const dataTxt = data.ok === false ? `<span class="st bad">没有可用的${esc(i.profile_zh)}数据，现在不能刷图（见下面的提醒）</span>` : "";
  return `<div class="profile${exp ? " exp" : ""}"><b>数据模式：${esc(i.profile_zh)}</b>${exp ? `<span class="exptag">${EXP_NOTE}</span>` : ""}
    <span class="muted">${esc(i.profile_reason || "")}。按游戏模组管理器里当前选中的模组组自动选择${where === "env" ? "（启用和而不同 → 和而不同模式；没有安装或没有启用 → 原版模式）" : ""}。</span>
    ${exp ? `<br>原版模式用游戏自带的风云变幻地图脚本和原版文明、城邦；已和实机逐格对比过 2 局（大陆、小），完全一致；其他地图和尺寸还没有对比过。` : ""} ${dataTxt}</div>`;
}
// game build check (detect.gamecore_build: the GameCore DLL file hashed at the engine's entry points)
function buildState(b) {
  if (!b || b.status === "nogame") return "";
  const want = b.expected || "1.0.12.74";
  return b.status === "ok" ? stateSpan("ok", `刷图器适配的 ${want}（核心文件校验一致）`) :
    b.status === "mismatch" ? stateSpan("bad", `不是刷图器适配的 ${want}：刷图会全部出错（见上面的提醒）`) :
    b.status === "missing" ? stateSpan("bad", "缺少游戏核心文件（见上面的提醒）") : stateSpan("info", "没能确认是否为 " + want);
}
// Harmony in Diversity's map scripts vs the ones compared with real games (mapfp.check; reminders only)
function hidVersionState(c, m) {
  const s = c && c.math_random ? stateSpan("bad", "旧版本（种子复制进游戏开不出同一张图）") :
    !m || m.profile !== "hid" ? "" :
    m.state === "stale" ? stateSpan("bad", "文件比上次开局新") :
    m.state === "verified" ? stateSpan("ok", "已验证") :
    m.state === "unverified" ? stateSpan("info", "未验证") : "";
  return s ? " " + s : "";
}
function mapFpText(m) {
  if (!m) return "-";
  const cls = m.state === "verified" ? "ok" : m.state === "stale" ? "bad" : "info";
  return (m.id ? `<code>${esc(m.id)}</code> ` : "") + `<span class="st ${cls}" style="white-space:normal">${esc(m.text || "")}</span>`;
}
// game modes the game behind the gameplay DB in use had on (detect.game_modes_info)
function gameModesEnvText(i) {
  const g = i.game_modes; if (!g) return "-";
  return esc(g.text || "无") + (g.note ? `<br><span class="st info">${esc(g.note)}</span>` : "") +
    (g.unavailable ? `<br><span class="muted">${esc(g.unavailable)}</span>` : "");
}
function renderEnv(j) {
  const e = j.env, f = e.fields;
  $("#env-profile").innerHTML = profileHtml(e.info, "env");
  $("#env-warn").innerHTML = e.warnings.map(w => `<div class="warn">${esc(w)}</div>`).join("");
  const rows = Object.keys(f).map(k => {
    const x = f[k];
    const checks = x.checks.map(c => `<span class="chk ${chkLevel(c)}">${esc(c.label)}</span>`).join("");
    const manual = x.source === "manual" ? x.value : "";
    return `<tr><th>${esc(x.label)}</th><td>
      <input class="path" data-field="${esc(k)}" value="${esc(manual)}" placeholder="${esc(x.auto ? "自动：" + x.auto : (k === "runs_dir" ? "自动：" + x.value : "未检测到，请手动填写"))}">
      <div>${x.source === "manual" ? '<span class="muted">手动</span> ' : (x.source === "auto" ? '<span class="muted">自动</span> ' : (x.source === "saved" ? `<span class="muted">已保存的${esc(e.info.profile_zh || "和而不同")}数据</span> ` : ""))}${checks}</div></td></tr>`;
  });
  $("#env-fields").innerHTML = rows.join("");
  const i = e.info, db = i.databases || {};
  const dbrow = k => { const d = db[k] || {}; return d.mtime ? `${esc(d.mtime)}（${esc(d.age_hours)} 小时前）` : "-"; };
  $("#env-info").innerHTML = [
    ["平台", i.platform || "未检测到"], ["游戏版本", esc((i.game_version || "-") + (i.steam_buildid ? "（Steam build " + i.steam_buildid + "）" : "")) + " " + buildState(i.game_build), 1],
    ["玩法数据库时间", dbrow("gameplay_db"), 1], ["配置数据库时间", dbrow("config_db"), 1],
    ["Mods.sqlite 时间", i.mods_sqlite_mtime || "-"],
    ["当前模组组", i.enabled_group ? `${i.enabled_group}（启用 ${i.enabled_mod_count} 个）` : "未知"],
    ["数据模式", (i.profile_zh || "-") + (i.profile === "vanilla" ? "，" + EXP_NOTE : "")],
    ["地图指纹", mapFpText(i.map_fp), 1],
    ["上一局的游戏模式", gameModesEnvText(i), 1],
    ["刷图引擎", j.engine.title], ["roll.py", j.engine.roll_status || "-"],
  ].map(r => `<tr><th>${esc(r[0])}</th><td>${r[2] ? r[1] : esc(r[1])}</td></tr>`).join("");
  $("#env-hid").innerHTML = "<tr><th>文件夹</th><th>版本</th><th>启用</th></tr>" + (i.hid || []).map(h =>
    `<tr><td>${esc(h.folder)}${h.main ? "" : ' <span class="muted">（可选子模组）</span>'}</td><td>${esc(h.version || "-")}${h.main ? hidVersionState(i.hid_check, i.map_fp) : ""}</td><td>${
      h.enabled == null ? stateSpan("info", "未知（没有 Mods.sqlite）") : h.enabled ? stateSpan("ok", "已启用") :
      h.main ? stateSpan(i.profile === "vanilla" ? "info" : "bad", i.profile === "vanilla" ? "未启用（按原版模式刷图）" : "未启用") : stateSpan("info", "未启用（可选）")}</td></tr>`).join("") +
    ((i.hid || []).some(h => h.main) ? "" : `<tr><td colspan="3">${stateSpan("info", "本地 Mods 目录和创意工坊目录里都没有找到和而不同（按原版模式刷图）")}</td></tr>`);
  $("#env-builtin").innerHTML = "<tr><th>文件</th><th>变量</th><th>值</th><th>存在</th></tr>" + (i.engine_builtin || []).map(b =>
    `<tr><td>${esc(b.file)}</td><td>${esc(b.name)}</td><td>${esc(b.value)}</td><td>${b.exists ? stateSpan("ok", "存在") : stateSpan("bad", "不存在")}</td></tr>`).join("");
  $("#engine-sel").value = j.engine.choice || "local";
  $("#engine-sel").querySelector("option[value=roll]").disabled = !j.engine.roll_ok;
  $("#engine-status").textContent = "当前：" + j.engine.title + "。roll.py：" + (j.engine.roll_status || "-");
  const bad = ["game_dir", "mods_dir", "gameplay_db", "engine_dir", "python_exe"].filter(k => !f[k].ok);
  // with reminders or problems the summary is a control that opens 设置 → 环境检测 at the reminders
  const link = (cls, text) => `<a class="envlink ${cls}" role="button" tabindex="0" title="点击查看：设置 → 环境检测">${esc(text)}</a>`;
  $("#envbadge").innerHTML = bad.length ? link("bad", `环境未就绪：${bad.length} 项`) :
    (e.warnings.length ? link("warnc", `环境可用，有 ${e.warnings.length} 条提醒`) : '<span class="ok">环境就绪</span>');
}
function showEnvWarnings() {
  showTab("env");
  const w = $("#env-warn");
  const target = w.children.length ? w : ($("#env-fields .chk.bad") || $("#env-profile"));
  const top = target.getBoundingClientRect().top + window.scrollY - $("header.top").offsetHeight - 14;
  window.scrollTo({top: Math.max(0, top), behavior: "smooth"});
  w.classList.remove("flash"); void w.offsetWidth; w.classList.add("flash");
}
$("#envbadge").addEventListener("click", ev => { if (ev.target.closest(".envlink")) showEnvWarnings(); });
$("#envbadge").addEventListener("keydown", ev => {
  if ((ev.key === "Enter" || ev.key === " ") && ev.target.closest(".envlink")) { ev.preventDefault(); showEnvWarnings(); }
});
$("#env-save").addEventListener("click", async () => {
  const p = {};
  $$("#env-fields input[data-field]").forEach(i => p[i.dataset.field] = i.value.trim());
  try { const j = await api("/api/config/paths", {paths: p}); setMsg($("#env-msg"), "已保存", true); await loadEnv(); await reloadMeta(); }
  catch (e) { setMsg($("#env-msg"), e.message, false); }
});
$("#engine-save").addEventListener("click", async () => {
  try { await api("/api/config/engine", {engine: $("#engine-sel").value}); await loadEnv(); setMsg($("#engine-msg"), "已保存", true); }
  catch (e) { setMsg($("#engine-msg"), e.message, false); }
});
$("#env-refresh").addEventListener("click", async () => { await loadEnv(true); await reloadMeta(); setMsg($("#env-msg"), "已重新检测", true); acKick(); });

// ------------------------------------------------------------------ mods
function renderMods(j) {
  const mm = j.mods, list = j.env.info.map_mods || [];
  $$("input[name=modmode]").forEach(r => r.checked = r.value === mm.mode);
  const err = j.env.info.registry_error ? `<div class="warn">${esc(j.env.info.registry_error)}</div>` : "";
  $("#mods-table").innerHTML = "<tr><th>模组</th><th>工坊 ID</th><th>本机有</th><th>游戏里启用</th><th>离线支持</th><th>逐个指定时参与</th><th>说明</th></tr>" +
    list.map(m => `<tr><td>${esc(m.name)}</td><td>${esc(m.workshop_id || "-")}</td>
      <td>${m.present ? stateSpan("ok", "有") : stateSpan("info", "没有")}</td>
      <td>${m.enabled == null ? stateSpan("info", "未知") : (m.enabled ? stateSpan("ok", "启用") : stateSpan("info", "未启用"))}</td>
      <td>${m.supported ? stateSpan("ok", "已实现") : (m.enabled ? stateSpan("bad", "未实现（已启用，结果可能和实机不同）") : stateSpan("info", "未实现"))}</td>
      <td>${m.supported ? `<input type="checkbox" data-mod="${esc(m.key)}" ${mm.custom && mm.custom[m.key] ? "checked" : ""}>` : "-"}</td>
      <td class="muted">${m.supported ? "地图生成后离线运行它改地图的脚本" + (m.note ? "。" + esc(m.note) : "") : esc(m.note || "会改地图，但离线还没实现；启用时结果可能和实机不同")}</td></tr>`).join("") ;
  $("#mods-warn").innerHTML = err;
}
$("#mods-save").addEventListener("click", async () => {
  const mode = ($("input[name=modmode]:checked") || {}).value || "auto";
  const custom = {};
  $$("#mods-table input[data-mod]").forEach(c => custom[c.dataset.mod] = c.checked);
  try { await api("/api/config/mods", {mode, custom}); setMsg($("#mods-msg"), "已保存", true); }
  catch (e) { setMsg($("#mods-msg"), e.message, false); }
});

// ------------------------------------------------------------------ request form
let META = null, LEADER = "", KEYCS = [];
async function loadMeta() {
  META = await api("/api/meta"); HAY = new WeakMap();
  const exp = !!META.experimental;
  $("#req-profile").innerHTML = profileHtml({profile: META.profile, profile_zh: META.profile_zh,
    profile_reason: ENV && ENV.env.info.profile_reason, profile_data: ENV && ENV.env.info.profile_data}, "req");
  // HID profile: two groups (HID's own maps / the game's maps, HID's versions or run with HID's map utilities)
  const scriptOpt = s => `<option value="${esc(s.script)}">${esc(s.zh)}（${esc(s.file)}）</option>`;
  const SGROUP = {hid: "和而不同地图", game: "游戏自带地图（含和而不同改版）"};
  const grouped = META.scripts.some(s => s.group);
  $("#r-script").innerHTML = (grouped
      ? Object.keys(SGROUP).map(g => META.scripts.filter(s => (s.group || "hid") === g))
          .map((l, i) => l.length ? `<optgroup label="${esc(Object.values(SGROUP)[i])}">${l.map(scriptOpt).join("")}</optgroup>` : "").join("")
      : META.scripts.map(scriptOpt).join("")) +
    (META.scripts_unsupported || []).map(s => `<option disabled title="${esc(s.reason)}">${esc(s.zh)}（${esc(s.file)}）— 不支持</option>`).join("");
  $("#r-script-note").textContent = (META.scripts_unsupported || []).map(s => `${s.zh}：${s.reason}`).join("；");
  $("#r-cs-hint").textContent = "默认随尺寸：" + META.sizes.map(s => s.city_states).join("/") + (exp ? "（游戏自带默认）" : "（和而不同默认）");
  $("#r-size").innerHTML = META.sizes.map(s => `<option value="${esc(s.type)}">${esc(s.zh)}</option>`).join("");
  $("#r-cpu").textContent = "本机 " + META.cpu_count + " 个逻辑核心；每张图一个进程";
  renderTemplates();
  renderPresets();
  applyRequest(META.last_request || defaultRequest());
  MODES = null; renderModes();      // game modes start from what the last game had (the gameplay DB in use)
  renderLeaders(); renderCS();
}
// after a path change: the form data (scripts, leaders, city states, lists) may differ, so load it again; the form
// being edited is kept when the profile is the same (META used to be set to null here, which broke every later
// render of the request page until a reload while clicks still changed the state)
async function reloadMeta() {
  const prof = META && META.profile, cur = META ? readRequest() : null;
  await loadMeta();
  if (cur && META.profile === prof) applyRequest(cur);
}
const uniq = a => [...new Set(Array.isArray(a) ? a : [])];
// ---- rule builder (filters.py version-2 rules; catalog = META.rule_ui from app/filterspec.py)
// RULES: [{id, on, or_prev, rule: {sel, region, agg, cmp, value, value2, mode, weight, soft, note}}]
// consecutive rows with or_prev form one "任一" (OR) group.
let RULES = [], CHECK = null, CHECK_T = null, TRIAL = null, PICKER = null;
const listOf = src => ((META && META.lists) || {})[src] || [];
const UI = () => META && META.rule_ui;
const clone = o => JSON.parse(JSON.stringify(o));
function newId() { let n = 1; const used = new Set(RULES.map(r => r.id)); while (used.has("r" + n)) n++; return "r" + n; }
function rowsFromSpec(rules) {
  const out = [];
  (rules || []).forEach(it => {
    if (it.any) it.any.forEach((m, k) => out.push(mkRow(m, k > 0, it.on === false ? false : m.on !== false)));
    else out.push(mkRow(it, false, it.on !== false));
  });
  const seen = new Set();
  out.forEach(r => { if (!r.id || seen.has(r.id) || !/^[A-Za-z0-9_-]{1,12}$/.test(r.id)) r.id = null; else seen.add(r.id); });
  out.forEach(r => { if (!r.id) { r.id = (() => { let n = 1; while (seen.has("r" + n)) n++; return "r" + n; })(); seen.add(r.id); } });
  return out;
}
function mkRow(m, orPrev, on) {
  const r = clone(m); const id = r.id; delete r.id; delete r.on;
  if (r.sel) for (const k of Object.keys(r.sel)) if (Array.isArray(r.sel[k])) r.sel[k] = uniq(r.sel[k]);   // older saves: one pick stored several times
  r.region = Object.assign({r: 0, from: 0, reach: "any"}, r.region || {});
  r.agg = Object.assign({fn: "count"}, r.agg || {});
  r.cmp = r.cmp || ">="; r.mode = r.mode || "hard"; r.soft = r.soft || "pass";
  if (r.value == null) r.value = 0;
  return {id, on, or_prev: !!orPrev, rule: r};
}
function specFromRows() {
  const out = [];
  RULES.forEach((row, i) => {
    const r = Object.assign({id: row.id, on: row.on}, clone(row.rule));
    if (r.mode === "soft" && (row.or_prev || (RULES[i + 1] && RULES[i + 1].or_prev))) r.mode = "hard";
    if (row.or_prev && out.length) {
      const last = out[out.length - 1];
      if (last.any) last.any.push(r);
      else out[out.length - 1] = {id: ("g" + last.id).slice(0, 16), on: true, any: [last, r]};
    } else out.push(r);
  });
  return out;
}
function inGroup(i) { return RULES[i].or_prev || (RULES[i + 1] && RULES[i + 1].or_prev); }
function kindUI(k) { return UI().kinds[k] || {}; }
function facetAvailable(f) { return f.type !== "list" || listOf(f.source).length > 0; }
function opt(v, label, cur) { return `<option value="${esc(v)}" ${String(v) === String(cur) ? "selected" : ""}>${esc(label)}</option>`; }
function nameOf(src, key) { const e = listOf(src).find(x => x.key === key); return e ? e.zh : key; }

function renderRules() {
  const ui = UI();
  if (!ui) return;
  const kinds = Object.entries(ui.kinds);
  const groups = [...new Set(kinds.map(([, k]) => k.group))];
  $("#rules").innerHTML = RULES.length ? RULES.map((row, i) => {
    const r = row.rule, s = r.sel, K = kindUI(s.kind), grp = inGroup(i);
    const kindSel = `<select data-f="sel.kind" title="${esc(K.help || "")}">` + groups.map(g => `<optgroup label="${esc(g)}">` +
      kinds.filter(([, k]) => k.group === g).map(([key, k]) => opt(key, k.label, s.kind)).join("") + "</optgroup>").join("") + "</select>";
    const region = K.domain === "start" ? "" :
      `<span class="rg"><input type="number" class="n2" min="0" max="${K.domain === "entity" ? ui.entity_radius : (r.agg.fn === "nearest" && ["water", "foreign", "river"].includes(s.kind) ? ui.shortcut_radius : ui.plot_radius)}" data-f="region.r" value="${esc(r.region.r)}" title="范围：出生点周围 N 环（0 = 只看出生格）">环内` +
      `<span class="from${r.region.from ? "" : " dim"}" title="从第几环起算（0 = 含出生格；淡水格、山脉格等常用 1）">（从第<input type="number" class="n1" min="0" max="${esc(r.region.r)}" data-f="region.from" value="${esc(r.region.from)}">环起）</span></span>`;
    const facets = Object.entries(K.facets || {}).filter(([, f]) => facetAvailable(f)).map(([fk, f]) => facetHtml(row, fk, f)).join("");
    const reach = K.reach ? `<select data-f="region.reach" title="${esc(ui.reach_help)}">` + Object.entries(ui.reach).map(([k, v]) => opt(k, v, r.region.reach)).join("") + "</select>" : "";
    const aggs = K.aggs || [];
    const agg = (aggs.length > 1 ? `<select data-f="agg.fn" title="${esc(ui.agg_help[r.agg.fn] || "")}">` + aggs.map(a => opt(a, ui.aggs[a], r.agg.fn)).join("") + "</select>" : `<span class="muted">${esc(ui.aggs[aggs[0]] || "")}</span>`) +
      (r.agg.fn === "distinct_min" ? ` M=<input type="number" class="n1" min="1" max="50" data-f="agg.copies" value="${esc(r.agg.copies ?? 2)}" title="同一种至少 M 格才算一种">` : "") +
      (r.agg.fn === "sum" ? `<select data-f="agg.yield">` + Object.entries(ui.yields).map(([k, v]) => opt(k, v, r.agg.yield || "production")).join("") + "</select>" : "");
    const perSoft = r.mode === "soft" && r.soft === "per";
    const cmp = perSoft ? "" : `<select data-f="cmp">` + Object.entries(ui.cmps).map(([k, v]) => opt(k, v, r.cmp)).join("") + `</select>` +
      `<input type="number" class="n2" data-f="value" value="${esc(r.value)}" step="any">` +
      (r.cmp === "between" ? `–<input type="number" class="n2" data-f="value2" value="${esc(r.value2 ?? "")}" step="any">` : "");
    const mode = grp ? `<span class="mode hard" title="“任一”组里的条件都是必须条件">必须</span>` :
      `<select data-f="mode" class="mode ${esc(r.mode)}">` + Object.entries(ui.modes).map(([k, v]) => opt(k, v, r.mode)).join("") + "</select>";
    const soft = r.mode === "soft" && !grp ? ` <select data-f="soft">` + Object.entries(ui.soft).map(([k, v]) => opt(k, v, r.soft)).join("") +
      `</select> 权重<input type="number" class="n2" step="any" data-f="weight" value="${esc(r.weight ?? 0)}">` : "";
    const orLabel = row.or_prev ? `<span class="orlab" title="与上一条组成“任一”组：组内任一条满足即可">或</span>` : "";
    return `<div class="rule${row.on ? "" : " off"}${grp ? " grp" : ""}${row.or_prev ? " orp" : ""}" data-i="${i}">
      <div class="rline">${orLabel}<input type="checkbox" data-f="on" ${row.on ? "checked" : ""} title="启用 / 停用"><span class="rid">#${i + 1}</span>
        ${mode} ${region} ${kindSel} ${reach} ${facets} <span class="agg">${agg}</span> ${cmp}${soft}
        <span class="ract">${i ? `<button data-act="or" class="${row.or_prev ? "on" : ""}" title="与上一条组成“任一”组（或）">或↑</button>` : ""}<button data-act="up" title="上移">↑</button><button data-act="down" title="下移">↓</button><button data-act="dup" title="复制这一条">⧉</button><button data-act="del" title="删除">✕</button></span></div>
      <div class="rhint" data-hint="${esc(row.id)}"></div></div>`;
  }).join("") : `<div class="muted">还没有条件：全部地图都算通过。点“+ 添加条件”或“添加常用条件”。</div>`;
  renderHints();
}
function facetHtml(row, fk, f) {
  const s = row.rule.sel, v = s[fk];
  if (fk === "classes" && s.kind === "resource") {          // resource classes: tri-state chips (只计 ✔ / 排除 ✘)
    return `<span class="fc" title="点一下 = 只计这一类（✔），再点 = 排除（✘），再点 = 不限">类别 ` + f.options.map(o => {
      const on = (s.classes || []).includes(o.key), no = (s.not_classes || []).includes(o.key);
      return `<span class="chip tri${on ? " on" : ""}${no ? " no" : ""}" data-tri="${esc(o.key)}">${on ? "✔" : no ? "✘" : ""}${esc(o.zh)}</span>`;
    }).join("") + "</span>";
  }
  if (fk === "not_classes") return "";
  if (f.widget === "chips") return `<span class="fc">${esc(f.label)} ` + f.options.map(o =>
    `<span class="chip${(v || []).includes(o.key) ? " on" : ""}" data-chip="${esc(fk)}" data-v="${esc(o.key)}">${esc(o.zh)}</span>`).join("") + "</span>";
  if (f.widget === "pick") {
    const items = (v || []).map(k => `<span class="chip on" data-rm="${esc(fk)}" data-v="${esc(k)}" title="点击移除">${esc(nameOf(f.source, k))} ✕</span>`).join("");
    return `<span class="fc">${items || `<span class="muted">${s.kind === "resource" || fk === "usages" ? "" : "（任意）"}</span>`}<button class="mini" data-pick="${esc(fk)}" data-src="${esc(f.source)}">＋${esc(f.label)}</button></span>`;
  }
  if (f.widget === "check") return `<label class="fc" title="${esc(f.help || "")}"><input type="checkbox" data-f="sel.${esc(fk)}" ${(v ?? f.default) ? "checked" : ""}>${esc(f.label)}</label>`;
  if (f.widget === "select") return `<select data-f="sel.${esc(fk)}">` + f.options.map(o => opt(o.key, o.zh, v ?? f.options[0].key)).join("") + "</select>";
  if (f.widget === "yields") return `<span class="fc" title="产出下限（近似值），留空 = 不限">` + Object.entries(UI().yields).map(([k, z]) =>
    `${esc(z)}≥<input type="number" class="n0" data-f="sel.yield_min.${esc(k)}" value="${esc((v || {})[k] ?? "")}">`).join("") + "</span>";
  return "";
}
function setPath(obj, path, val) {
  const ks = path.split("."); let o = obj;
  for (let k = 0; k < ks.length - 1; k++) { if (o[ks[k]] == null || typeof o[ks[k]] !== "object") o[ks[k]] = {}; o = o[ks[k]]; }
  if (val === undefined) delete o[ks[ks.length - 1]]; else o[ks[ks.length - 1]] = val;
}
function onKindChange(row, kind) {
  const K = kindUI(kind), r = row.rule;
  r.sel = {kind};
  if (K.facets.hidden) r.sel.hidden = true;
  if (K.facets.key && KEYCS.length) r.sel.key = true;
  if (!K.aggs.includes(r.agg.fn)) r.agg = {fn: K.aggs[0]};
  const max = K.domain === "entity" ? UI().entity_radius : UI().plot_radius;
  if (r.region.r > max) r.region.r = max;
  if (K.domain === "start") r.region = {r: 0, from: 0, reach: "any"};
  if (!K.reach) r.region.reach = "any";
}
$("#rules").addEventListener("input", e => {
  const el = e.target, box = el.closest(".rule"); if (!box || !el.dataset.f) return;
  if (el.type === "number" && el.tagName === "INPUT") {
    const row = RULES[+box.dataset.i], v = el.value === "" ? undefined : Number(el.value);
    if (el.dataset.f.startsWith("sel.yield_min.")) { setPath(row.rule, el.dataset.f, v); if (row.rule.sel.yield_min && !Object.keys(row.rule.sel.yield_min).length) delete row.rule.sel.yield_min; }
    else setPath(row.rule, el.dataset.f, v === undefined ? (el.dataset.f === "value2" ? null : 0) : v);
    scheduleCheck();
  }
});
$("#rules").addEventListener("change", e => {
  const el = e.target, box = el.closest(".rule"); if (!box || !el.dataset.f) return;
  const row = RULES[+box.dataset.i], f = el.dataset.f;
  if (el.type === "number") return;
  if (f === "on") row.on = el.checked;
  else if (f === "sel.kind") onKindChange(row, el.value);
  else if (el.type === "checkbox") setPath(row.rule, f, el.checked);
  else {
    setPath(row.rule, f, el.value);
    if (f === "agg.fn") { if (el.value === "distinct_min") row.rule.agg.copies = 2; if (el.value === "sum") row.rule.agg.yield = "production"; }
    if (f === "agg.fn" && el.value === "nearest" && row.rule.cmp === ">=") row.rule.cmp = "<=";
    if (f === "cmp" && el.value === "between" && row.rule.value2 == null) row.rule.value2 = row.rule.value;
    if (f === "mode" && el.value === "soft" && !row.rule.weight) row.rule.weight = 10;
  }
  renderRules(); scheduleCheck();
});
$("#rules").addEventListener("click", e => {
  const t = e.target, box = t.closest(".rule"); if (!box) return;
  const i = +box.dataset.i, row = RULES[i], s = row.rule.sel;
  if (t.dataset.act) {
    const a = t.dataset.act;
    if (a === "del") RULES.splice(i, 1);
    if (a === "dup") { const c = clone(row); c.id = newId(); c.or_prev = false; RULES.splice(i + 1, 0, c); }
    if (a === "up" && i > 0) [RULES[i - 1], RULES[i]] = [RULES[i], RULES[i - 1]];
    if (a === "down" && i < RULES.length - 1) [RULES[i + 1], RULES[i]] = [RULES[i], RULES[i + 1]];
    if (a === "or") row.or_prev = !row.or_prev;
    if (RULES.length) RULES[0].or_prev = false;
  } else if (t.dataset.tri) {
    const k = t.dataset.tri, on = (s.classes || []).includes(k), no = (s.not_classes || []).includes(k);
    s.classes = (s.classes || []).filter(x => x !== k); s.not_classes = (s.not_classes || []).filter(x => x !== k);
    if (!on && !no) s.classes.push(k); else if (on) s.not_classes.push(k);
    if (!s.classes.length) delete s.classes; if (!s.not_classes.length) delete s.not_classes;
  } else if (t.dataset.chip) {
    const k = t.dataset.chip, cur = s[k] || [];
    s[k] = cur.includes(t.dataset.v) ? cur.filter(x => x !== t.dataset.v) : cur.concat([t.dataset.v]);
    if (!s[k].length) delete s[k];
  } else if (t.dataset.rm) {
    s[t.dataset.rm] = (s[t.dataset.rm] || []).filter(x => x !== t.dataset.v); if (!s[t.dataset.rm].length) delete s[t.dataset.rm];
  } else if (t.dataset.pick) { openPicker(t, i, t.dataset.pick, t.dataset.src); return; }
  else return;
  renderRules(); scheduleCheck();
});
// ---- searchable picker popover for list facets (resources, features, wonders, city states, usages, terrains)
function openPicker(btn, i, fk, src, slot) {      // slot: leader of another civilization (renderSlotPicker)
  PICKER = {i, fk, src, slot};
  const p = $("#picker"), r = btn.getBoundingClientRect();
  p.style.left = Math.min(window.innerWidth - 380, r.left + window.scrollX) + "px"; p.style.top = (r.bottom + window.scrollY + 2) + "px";
  p.classList.remove("hidden"); $("#picker-q").value = ""; renderPicker(); $("#picker-q").focus();
}
function pickerDesc(src, e) {
  if (src === "resources") return [({bonus: "加成", luxury: "奢侈", strategic: "战略", artifact: "文物"})[e.class] || e.class,
    (e.usages || []).map(u => nameOf("industry_categories", u)).join("/"), e.reveal_zh ? "隐·" + e.reveal_zh : ""].filter(Boolean).join(" · ");
  if (src === "city_states") return e.cat_zh || "";
  if (src === "industry_categories") return (e.resources ? e.resources + " 种资源" : "") + ((e.buildings_zh || []).length ? " · " + e.buildings_zh.slice(0, 4).join("、") : "");
  if (src === "terrains") return ({flat: "平地", hills: "丘陵", mountain: "山脉"})[e.shape] + (e.water ? " · 水域" : "");
  return "";
}
function renderPicker() {
  if (!PICKER) return;
  if (PICKER.slot) return renderSlotPicker();
  const row = RULES[PICKER.i]; if (!row) return;
  const q = $("#picker-q").value, src = PICKER.src, cur = row.rule.sel[PICKER.fk] || [];
  const items = listOf(src).filter(e => !cur.includes(e.key) && searchHit(q, e, () => [e.zh, e.en], () => pickerDesc(src, e).split(/[·\/、]/)));
  $("#picker-list").innerHTML = items.slice(0, 300).map(e => `<div class="pi" data-pv="${esc(e.key)}"><b>${esc(e.zh)}</b> <span class="muted">${esc(pickerDesc(PICKER.src, e))}</span></div>`).join("") ||
    '<div class="muted">没有匹配项</div>';
}
$("#picker-q").addEventListener("input", renderPicker);
$("#picker-list").addEventListener("click", e => {
  const it = e.target.closest("[data-pv]"); if (!it || !PICKER) return;
  if (PICKER.slot) { setSlot(PICKER.slot, it.dataset.pv); $("#picker").classList.add("hidden"); PICKER = null; return; }
  const s = RULES[PICKER.i].rule.sel; s[PICKER.fk] = uniq((s[PICKER.fk] || []).concat([it.dataset.pv]));
  renderRules(); scheduleCheck(); renderPicker();
});
document.addEventListener("mousedown", e => { if (PICKER && !e.target.closest("#picker") && !e.target.dataset.pick) { $("#picker").classList.add("hidden"); PICKER = null; } });
document.addEventListener("keydown", e => { if (e.key === "Escape" && PICKER) { $("#picker").classList.add("hidden"); PICKER = null; } });
// ---- toolbar
function addRules(rules, replace) {
  const rows = rowsFromSpec(rules);
  if (replace) RULES = [];
  rows.forEach(r => { r.id = newId(); RULES.push(r); });
  if (RULES.length) RULES[0].or_prev = false;
  renderRules(); scheduleCheck();
}
$("#rule-add").addEventListener("click", () => addRules([{sel: {kind: "resource", hidden: true}, region: {r: 7, from: 0, reach: "any"}, agg: {fn: "count"}, cmp: ">=", value: 1, mode: "hard"}]));
function templatesAvail() {
  return (META.templates || []).filter(t => (!t.requires || listOf(t.requires).length) &&
    (!t.requires_type || listOf(t.requires_type[0]).some(e => e.key === t.requires_type[1])));
}
function renderTemplates() {
  $("#rule-tpl").innerHTML = `<option value="">添加常用条件…</option>` + templatesAvail().map(t => `<option value="${esc(t.key)}" title="${esc(t.note || "")}">${esc(t.name)}</option>`).join("");
}
$("#rule-tpl").addEventListener("change", () => {
  const t = templatesAvail().find(x => x.key === $("#rule-tpl").value); $("#rule-tpl").value = "";
  if (!t) return;
  addRules(clone(t.rules));
  if (t.note) setMsg($("#rule-msg"), t.name + "：" + t.note, true);
});
$("#rule-clear").addEventListener("click", () => { if (!RULES.length || confirm("清空全部条件？")) { RULES = []; renderRules(); scheduleCheck(); } });
$("#rule-copy").addEventListener("click", async () => {
  try { const j = await api("/api/rules/code", {filter: readFilter()}); await copyText(j.code, "已复制条件码（SR1:…），可以发给别人"); }
  catch (e) { setMsg($("#rule-msg"), e.message, false); }
});
$("#rule-paste").addEventListener("click", () => { $("#rule-paste-box").classList.toggle("hidden"); $("#rule-code").focus(); });
$("#rule-code-import").addEventListener("click", async () => {
  try {
    const j = await api("/api/rules/decode", {code: $("#rule-code").value});
    if (RULES.length && !confirm("用条件码里的条件替换当前全部条件？\n\n" + j.text)) return;
    RULES = rowsFromSpec(j.filter.rules); KEYCS = uniq(j.filter.key_city_states);
    renderRules(); renderCS(); scheduleCheck();
    $("#rule-paste-box").classList.add("hidden"); $("#rule-code").value = "";
    setMsg($("#rule-msg"), "已导入条件：" + j.text, true);
  } catch (e) { setMsg($("#rule-msg"), e.message, false); }
});
function readFilter() { return {version: 2, rules: specFromRows(), key_city_states: KEYCS.slice()}; }
// ---- validation, sentences and feasibility hints (server: /api/rules/check)
function scheduleCheck() {
  clearTimeout(CHECK_T); CHECK_T = setTimeout(runCheck, 350);
  const t = $("#trial-out");   // an earlier 试算 no longer matches the edited rules
  if (TRIAL) TRIAL.stale = true;
  if (TRIAL &&t.firstElementChild && !t.querySelector(".stale")) t.insertAdjacentHTML("afterbegin", '<div class="warn stale">条件已修改，下面是修改前的试算结果；再点一次“试算”更新。</div>');
}
async function runCheck() {
  if (!META) return;
  try { CHECK = await api("/api/rules/check", {request: readRequest()}); } catch (e) { CHECK = {ok: false, error: e.message}; }
  renderHints(); renderKeyEst(); renderPlayersMsg();
}
// key city states: hit rate + estimated extra scan time per map (server: keycs estimate in /api/rules/check)
function renderKeyEst() {
  const el = $("#cs-est"); if (!el) return;
  const k = CHECK && CHECK.ok ? CHECK.key_cs : null;
  if (!KEYCS.length) { el.innerHTML = ""; return; }
  if (!k) { el.innerHTML = '<span class="muted">正在估算命中率…</span>'; return; }
  if (k.problems && k.problems.length) { el.innerHTML = k.problems.map(t => `<div class="bad">⚠ ${esc(t)}</div>`).join(""); return; }
  const p = k.p, per = p > 0 ? 1 / p : null;
  const rate = p >= 0.1 ? Math.round(100 * p) + "%" : p >= 0.001 ? (100 * p).toFixed(1) + "%" : (100 * p).toPrecision(2) + "%";
  const t = k.seconds == null ? "-" : k.seconds < 90 ? Math.round(k.seconds) + " 秒" : Math.round(k.seconds / 60) + " 分钟";
  let h = `每局 ${k.take} 个城邦（共 ${k.pool} 种）：随机种子里同时有这 ${k.k} 个关键城邦的约占 ${rate}` +
    (per && per >= 1.5 ? `，平均每 ${per < 1e4 ? Math.round(per) : (per / 1e4).toFixed(1) + "万"} 个种子有 1 个符合；在后台先筛种子再生成，每张图${k.seconds < 1 ? "多花不到 1 秒" : "约多花 " + t}` : "，几乎不用额外时间") +
    "。自己填的种子缺关键城邦时跳过，结果表里写明缺哪个。";
  if (k.warn) h += `<div class="warn">⚠ ${esc(k.warn)}</div>`;
  el.innerHTML = h;
}
const pct = (a, n) => n ? (100 * a / n < 10 ? (100 * a / n).toFixed(1) : Math.round(100 * a / n)) + "%" : "-";
function renderHints() {
  const c = CHECK;
  $("#rule-err").innerHTML = c && !c.ok ? `<div class="warn">${esc(c.error)}</div>` : "";
  const st = TRIAL && TRIAL.stats && !TRIAL.stale ? TRIAL.stats : null;
  RULES.forEach((row, i) => {
    const el = $(`[data-hint="${row.id}"]`); if (!el) return;
    let h = "";
    if (c && c.ok) {
      const txt = (c.texts || {})[row.id], hi = ((c.hints || {}).rules || {})[row.id];
      if (txt) h += `<span class="sent">${esc(txt)}</span>`;
      if (hi) h += hi.notes.map(([lv, t]) => ` <span class="hn ${esc(lv)}">${lv === "bad" ? "⚠ " : lv === "warn" ? "⚠ " : "ⓘ "}${esc(t)}</span>`).join("");
    }
    const s = st && st.rules[row.id];
    if (s) h += ` <span class="hn trial">试算：通过 ${pct(s.passed, s.n)}（${s.passed}/${s.n}）${s.only ? `，<b>唯一未通过 ${s.only} 张</b>` : ""}</span>`;
    el.innerHTML = h;
  });
  let j = "";
  if (c && c.ok && c.hints) {
    const jt = c.hints.joint, n = +($("#r-count").value || 0);
    if (jt != null) j = `粗略估计综合通过率（假设各条件独立）：${pct(jt, 1)}` + (n ? `，${n} 张约通过 ${(jt * n).toFixed(jt * n < 10 ? 1 : 0)} 张` : "") +
      (c.hints.unknown.length ? `；另有 ${c.hints.unknown.length} 条无法预估（看“试算”或运行后的统计）` : "");
    else if (RULES.some(r => r.on && r.rule.mode === "hard")) j = "必须条件的通过率无法静态预估：用“试算”按以往批次统计";
  }
  $("#rule-joint").textContent = j;
}
// ---- 试算: evaluate the current rules on stored maps of earlier runs
$("#rule-trial").addEventListener("click", async () => {
  const b = $("#rule-trial"); b.disabled = true; $("#trial-out").innerHTML = '<span class="muted">试算中…</span>';
  try { TRIAL = await api("/api/trial", {request: readRequest()}); renderTrial(); renderHints(); }
  catch (e) { $("#trial-out").innerHTML = `<span class="bad">${esc(e.message)}</span>`; }
  finally { b.disabled = false; }
});
function statsTable(st, texts, rules) {
  if (!st || !st.n) return "";
  const rows = [];
  (rules || []).forEach((it, k) => {
    rows.push([it, k + 1, false]);
    (it.any || []).forEach(m => rows.push([m, "", true]));
  });
  return `<table class="stats"><tr><th>#</th><th>条件</th><th>类型</th><th>单项通过率</th><th title="只因这一条没通过的地图数：放宽它就能多通过这么多">瓶颈（唯一未通过）</th><th>测得值 最小 / 中位 / 最大</th></tr>` +
    rows.map(([it, k, mem]) => {
      const s = st.rules[it.id] || {n: 0, passed: 0, only: 0};
      const kind = it.on === false ? "停用" : mem ? "组内" : it.any ? "必须（任一）" : it.mode === "soft" ? "加分" : "必须";
      const rate = s.n ? s.passed / s.n : null;
      const cls = it.mode === "soft" || mem ? "" : rate == null ? "" : rate < 0.05 ? "bad" : rate < 0.3 ? "warnc" : "ok";
      return `<tr class="${s.only && s.only === Math.max(...Object.values(st.rules).map(x => x.only || 0)) ? "key" : ""}"><td class="num">${k}</td><td>${mem ? "　或 " : ""}${esc((texts || {})[it.id] || it.id)}</td><td>${kind}</td>
        <td class="num ${cls}">${s.n ? pct(s.passed, s.n) + `（${s.passed}/${s.n}）` : "-"}</td><td class="num">${it.mode === "soft" || mem ? "-" : (s.only || 0)}</td>
        <td class="num">${s.min == null ? "-" : `${s.min} / ${s.median} / ${s.max}`}</td></tr>`;
    }).join("") + `<tr><th></th><th>全部必须条件同时满足</th><th></th><th class="num">${pct(st.passed, st.n)}（${st.passed}/${st.n}）</th><th></th><th></th></tr></table>`;
}
function renderTrial() {
  const t = TRIAL;
  if (!t) { $("#trial-out").innerHTML = ""; return; }
  let h = `<div class="muted">按以往 ${t.runs.length} 个批次（同脚本、同尺寸）里存了摘要的 ${t.maps} 张图重新判断，不重新生成地图${t.no_probe ? `；${t.no_probe} 张旧结果没有摘要，未计入` : ""}${t.old_river ? `；${t.old_river} 张是旧版本刷的，河流和淡水数据有误，未计入` : ""}${t.limited ? "；只取前 50000 张" : ""}。</div>`;
  if (!t.maps) h += `<p class="muted">没有可用的地图：先用当前脚本和尺寸刷一批（新版本刷出的每张图都会存摘要）。</p>`;
  h += statsTable(t.stats, t.texts, t.rules);
  if (t.top && t.top.length) h += `<details><summary>通过的图（按分数，前 ${t.top.length} 张）</summary><table class="rows"><tr><th>分数</th><th>游戏种子 / 地图种子</th><th>文明</th><th>批次</th></tr>` +
    t.top.map(x => `<tr class="r" data-trun="${esc(x.run)}" data-ttag="${esc(x.tag)}"><td class="num">${x.score}</td><td class="seed">${esc(x.game_seed)} / ${esc(x.map_seed)}</td><td>${esc(x.civ_zh || "")}</td><td class="muted">${esc(x.run)}</td></tr>`).join("") + "</table></details>";
  $("#trial-out").innerHTML = h;
}
$("#trial-out").addEventListener("click", e => { const tr = e.target.closest("[data-trun]"); if (tr) openDetail(tr.dataset.trun, tr.dataset.ttag); });
function defaultRequest() {
  const size = META.sizes.find(s => s.type === "MAPSIZE_HUGE") || META.sizes[0];
  return {script: META.scripts.length ? META.scripts[0].script : "", size: size.type, majors: size.majors, city_states: size.city_states,
          human: "", seeds: {mode: "random", count: 20}, workers: ENV ? ENV.workers : 2,
          filter: {version: 2, rules: clone(META.default_rules || []), key_city_states: []}};
}
$("#r-size").addEventListener("change", () => {
  const s = META.sizes.find(x => x.type === $("#r-size").value);
  if (s) { $("#r-majors").value = s.majors; $("#r-cs").value = s.city_states; }
  renderSlots(); scheduleCheck();
});
// the key city-state estimate depends on the counts of majors and city states
["#r-majors", "#r-cs"].forEach(id => $(id).addEventListener("input", () => { renderSlots(); scheduleCheck(); }));
function leaderLabel(l) { return `${l.leader_zh}（${l.civ_zh}）${l.ocean_start ? "（海上出生：有大洋的地图上出生在海里，按出生点筛选意义不大）" : ""}`; }
const POOL_ZH = {RANDOM_POOL1: "领袖池 1", RANDOM_POOL2: "领袖池 2"};
let POOLX = [[], []];          // leaders taken out of pool 1 and 2, as the game stores them; names this data lacks are kept
function renderLeaders() {
  const q = $("#r-leader-q").value;
  const list = META.leaders.filter(l => leaderHit(q, l));
  $("#r-leader").innerHTML = `<option value="">（随机）</option>` + Object.keys(POOL_ZH).map(p =>
    `<option value="${p}" ${p === LEADER ? "selected" : ""}>${POOL_ZH[p]}（只从池里随机）</option>`).join("") + list.map(l =>
    `<option value="${esc(l.leader)}" ${l.leader === LEADER ? "selected" : ""}>${esc(leaderLabel(l))}</option>`).join("");
  const cur = META.leaders.find(l => l.leader === LEADER);
  $("#r-leader-cur").textContent = "当前：" + (cur ? leaderLabel(cur) : POOL_ZH[LEADER] || "随机");
}
$("#r-leader-q").addEventListener("input", renderLeaders);
$("#r-leader").addEventListener("change", () => { LEADER = $("#r-leader").value; renderLeaders(); renderPools(); scheduleCheck(); });
// ---- excluded city states and leaders of the other civilizations (mapgen/playersetup.py)
// EXCL = [civ]; AILEAD[k] = leader of slot k (the game's list: slot 0 = the player = 1 号位), "" = random. Slots beyond
// the number of civilizations are kept while the form is edited but not sent.
let EXCL = [], AILEAD = [], PLAYERS_DROPPED = [];
function nMajors() {
  const s = META.sizes.find(x => x.type === $("#r-size").value), v = $("#r-majors").value.trim();
  return Math.max(2, Math.min(24, Math.floor(+v) || (s ? s.majors : 2)));
}
const leaderOf = l => META.leaders.find(x => x.leader === l);
const slotsUsed = () => { const a = Array.from({length: nMajors() - 1}, (_, i) => AILEAD[i + 1] || ""); while (a.length && !a[a.length - 1]) a.pop(); return a; };
function renderExcl() {
  if (!META) return;
  const q = $("#ex-q").value.trim(), zh = k => (META.city_states.find(x => x.civ === k) || {zh: k}).zh;
  const avail = META.city_states.filter(c => !EXCL.includes(c.civ) && !KEYCS.includes(c.civ) && csHit(q, c));
  $("#ex-list").innerHTML = avail.slice(0, q ? 200 : 40).map(c => `<span class="chip" data-ex="${esc(c.civ)}">${esc(c.zh)}</span>`).join("") +
    (!q && avail.length > 40 ? `<span class="muted">…共 ${avail.length} 个，输入搜索</span>` : "");
  $("#ex-sel").innerHTML = EXCL.length ? EXCL.map(k => `<span class="chip" data-ex="${esc(k)}" title="点击移除">${esc(zh(k))} ✕</span>`).join("") : '<span class="muted">没有排除</span>';
  $("#ex-sum").textContent = EXCL.length ? `已排除 ${EXCL.length} 个` : "不排除";
}
function setExcl(list) { EXCL = uniq(list); PLAYERS_DROPPED = []; renderExcl(); renderCS(); }
$("#ex-q").addEventListener("input", renderExcl);
$("#ex-list").addEventListener("click", e => { const c = e.target.dataset.ex; if (c) setExcl(EXCL.concat([c])); });
$("#ex-sel").addEventListener("click", e => { const c = e.target.dataset.ex; if (c) setExcl(EXCL.filter(x => x !== c)); });
$("#ex-clear").addEventListener("click", () => setExcl([]));
function renderSlots() {
  if (!META) return;
  const n = nMajors(), extra = AILEAD.filter((l, k) => l && k >= n).length;
  let h = "";
  for (let k = 1; k < n; k++) {
    const l = AILEAD[k] && leaderOf(AILEAD[k]);
    const name = l ? `${l.leader_zh}（${l.civ_zh}）` : POOL_ZH[AILEAD[k]];
    h += `<span class="chip${name ? " on" : ""}" data-pick="1" data-slot="${k}">${k + 1} 号位：${name ? esc(name) + ` <b data-slotclear="${k}" title="改回随机">✕</b>` : "随机"}</span>`;
  }
  $("#ai-slots").innerHTML = h + (extra ? `<div class="warn">现在只有 ${n} 个文明，后面 ${extra} 个位置上选的领袖不算；文明数加回来就恢复。</div>` : "");
  const used = slotsUsed().filter(Boolean).length;
  $("#ai-sum").textContent = used ? `已指定 ${used} 个` : "全部随机";
  renderPools();
}
function renderPools() {
  if (!META) return;
  const q = $("#pool-q").value.trim(), slots = [LEADER].concat(slotsUsed()), sum = [];
  Object.keys(POOL_ZH).forEach((p, i) => {
    const out = new Set(POOLX[i]), n = META.leaders.filter(l => !out.has(l.leader)).length, uses = slots.filter(x => x === p).length;
    const box = $("#pool-" + (i + 1)), old = box.querySelector(".chips"), top = old ? old.scrollTop : 0;
    if (uses) sum.push(`${POOL_ZH[p]}：${n} 位，用于 ${uses} 个位置`);
    box.innerHTML = `<p><b>${POOL_ZH[p]}</b> 已勾选 ${n} / ${META.leaders.length} · ${uses ? `用于 ${uses} 个位置` : "没有位置使用"}
      <button type="button" data-poolall="${i}">全部勾选</button> <button type="button" data-poolnone="${i}">全部去掉</button></p><div class="chips">` +
      (META.leaders.filter(l => leaderHit(q, l)).map(l => `<span class="chip${out.has(l.leader) ? "" : " on"}" data-pool="${i}" data-pl="${esc(l.leader)}">${esc(`${l.leader_zh}（${l.civ_zh}）`)}</span>`).join("") || '<span class="muted">没有匹配项</span>') + "</div>";
    box.querySelector(".chips").scrollTop = top;
  });
  $("#pool-sum").textContent = sum.join("；") || "没有使用";
}
$("#pool-q").addEventListener("input", renderPools);
$("#pool-box").addEventListener("click", e => {
  const d = e.target.dataset, all = META ? META.leaders.map(l => l.leader) : [];
  if (d.poolall != null) POOLX[+d.poolall] = [];
  else if (d.poolnone != null) POOLX[+d.poolnone] = uniq(POOLX[+d.poolnone].concat(all));
  else if (d.pl) { const i = +d.pool; POOLX[i] = POOLX[i].includes(d.pl) ? POOLX[i].filter(x => x !== d.pl) : POOLX[i].concat([d.pl]); }
  else return;
  renderPools(); scheduleCheck();
});
function setSlot(k, l) { AILEAD[k] = l; for (let i = 0; i < k; i++) AILEAD[i] = AILEAD[i] || ""; PLAYERS_DROPPED = []; renderSlots(); scheduleCheck(); }
// a leader (or another persona of it) and a civilization can be used once: those of the other slots are not offered
function renderSlotPicker() {
  const q = $("#picker-q").value.trim();
  const others = [LEADER].concat(slotsUsed().filter((_, i) => i + 1 !== PICKER.slot)).filter(Boolean).map(leaderOf).filter(Boolean);
  const items = META.leaders.filter(l => !others.some(o => o.leader_group === l.leader_group || o.civ_group === l.civ_group) && leaderHit(q, l));
  $("#picker-list").innerHTML = (q ? "" : '<div class="pi" data-pv=""><b>随机</b></div>' + Object.keys(POOL_ZH).map(p => `<div class="pi" data-pv="${p}"><b>${POOL_ZH[p]}</b> <span class="muted">只从池里随机</span></div>`).join("")) +
    (items.map(l => `<div class="pi" data-pv="${esc(l.leader)}"><b>${esc(l.leader_zh)}</b> <span class="muted">${esc(l.civ_zh)}</span></div>`).join("") || '<div class="muted">没有匹配项</div>');
}
$("#ai-slots").addEventListener("click", e => {
  if (e.target.dataset.slotclear) { setSlot(+e.target.dataset.slotclear, ""); return; }
  const b = e.target.closest("[data-slot]"); if (b) openPicker(b, 0, null, null, +b.dataset.slot);
});
$("#ai-clear").addEventListener("click", () => { AILEAD = []; setSlot(0, ""); });
function renderPlayersMsg() {
  const s = (CHECK && CHECK.setup) || {};
  $("#players-msg").innerHTML = (PLAYERS_DROPPED.length ? `<div class="warn">当前的游戏数据里没有，已去掉：${esc(PLAYERS_DROPPED.join("、"))}</div>` : "") +
    (s.problem ? `<div class="bad">⚠ ${esc(s.problem)}</div>` : "") + (s.note ? `<div class="warn">${esc(s.note)}</div>` : "");
}
// stored / imported settings; names this machine's game data does not have are dropped and named
function applyPlayers(r) {
  EXCL = uniq(r.exclude_city_states); AILEAD = [""].concat(Array.isArray(r.ai_leaders) ? r.ai_leaders.map(x => x || "") : []);
  POOLX = [0, 1].map(i => uniq((Array.isArray(r.leader_pools) ? r.leader_pools : [])[i]));
  PLAYERS_DROPPED = [];
  if (META.city_states.length) EXCL = EXCL.filter(c => META.city_states.some(x => x.civ === c) || !PLAYERS_DROPPED.push(c));
  if (META.leaders.length) AILEAD = AILEAD.map((l, k) => !l || POOL_ZH[l] || leaderOf(l) ? l : (PLAYERS_DROPPED.push(`${k + 1} 号位 ${l}`), ""));
  renderExcl(); renderSlots(); renderPlayersMsg();
  $("#ex-box").open = EXCL.length > 0; $("#ai-box").open = slotsUsed().length > 0;
  $("#pool-box").open = [LEADER].concat(slotsUsed()).some(l => POOL_ZH[l]);
}
function renderCS() {
  if (!META) return;
  const q = $("#cs-q").value.trim();
  const avail = META.city_states.filter(c => !KEYCS.includes(c.civ) && !EXCL.includes(c.civ) && csHit(q, c));
  $("#cs-list").innerHTML = avail.slice(0, q ? 200 : 40).map(c => `<span class="chip" data-cs="${esc(c.civ)}">${esc(c.zh)}</span>`).join("") +
    (!q && avail.length > 40 ? `<span class="muted">…共 ${avail.length} 个，输入搜索</span>` : "");
  $("#cs-sel").innerHTML = KEYCS.length ? KEYCS.map(k => { const c = META.city_states.find(x => x.civ === k);
    return `<span class="chip" data-cs="${esc(k)}" title="点击移除">★ ${esc(c ? c.zh : k)} ✕</span>`; }).join("") : '<span class="muted">未选择（不限城邦；“只算关键城邦”的条件需要先选）</span>';
  renderKeyEst();
  if (META && META.rule_ui) scheduleCheck();
}
$("#cs-q").addEventListener("input", renderCS);
$("#cs-list").addEventListener("click", e => { const c = e.target.dataset.cs; if (c) { KEYCS = uniq(KEYCS.concat([c])); renderCS(); renderExcl(); } });
$("#cs-sel").addEventListener("click", e => { const c = e.target.dataset.cs; if (c) { KEYCS = KEYCS.filter(x => x !== c); renderCS(); renderExcl(); } });
$$("input[name=seedmode]").forEach(r => r.addEventListener("change", seedModeUI));
function seedModeUI() {
  const m = ($("input[name=seedmode]:checked") || {}).value;
  $$(".sm").forEach(tr => tr.classList.toggle("hidden", !tr.classList.contains("sm-" + m)));
}
// ---- advanced-setup map options (META.scripts[i].options, from the game's configuration data: mapgen/mapopts.py)
// OPTS = {ConfigurationId: value} of the non-default choices; kept across script changes for ids the new script offers.
let OPTS = {};
const OPT_NOTE = "未与实机对比";      // game modes only; map options are compared with the real GameCore offline
const OPT_TAG = '<span class="opttag">非默认</span>';
const OPTS_HOW = "开局时在游戏的“高级设置”里设成一样，否则同一对种子开出来的不是这张图。";
function scriptOptions() { const s = (META.scripts || []).find(x => x.script === $("#r-script").value); return (s && s.options) || []; }
function optsText(opts, list) {
  return list.filter(o => opts[o.id] !== undefined && opts[o.id] !== o.default).map(o => {
    const v = o.values.find(x => x.value === opts[o.id]); return `${o.zh}：${v ? v.zh : opts[o.id]}`; }).join("；");
}
function renderOpts(openIfChanged) {
  const list = scriptOptions();
  const ids = new Set(list.map(o => o.id));
  for (const k of Object.keys(OPTS)) { const o = list.find(x => x.id === k); if (!ids.has(k) || !o || OPTS[k] === o.default) delete OPTS[k]; }
  $("#r-opts").innerHTML = list.length ? list.map(o => {
    const cur = OPTS[o.id] !== undefined ? OPTS[o.id] : o.default;
    return `<tr class="${cur !== o.default ? "nondef" : ""}"><th>${esc(o.zh)}</th><td><select data-opt="${esc(o.id)}">` +
      o.values.map(v => `<option value="${v.value}" ${v.value === cur ? "selected" : ""}>${esc(v.zh)}${v.value === o.default ? "（默认）" : ""}${v.random ? "（由地图种子决定）" : ""}</option>`).join("") +
      `</select>${o.hint ? ` <span class="muted">${esc(o.hint)}</span>` : ""}</td></tr>`;
  }).join("") : `<tr><td class="muted">这个地图脚本没有可调的高级设置（游戏里也没有）。</td></tr>`;
  const t = optsText(OPTS, list);
  $("#r-opts-sum").innerHTML = t ? `${OPT_TAG} ${esc(t)}` : "全部默认";
  if (openIfChanged !== false) $("#r-opts-box").open = !!t;
}
$("#r-opts").addEventListener("change", e => {
  const id = e.target.dataset.opt; if (!id) return;
  const o = scriptOptions().find(x => x.id === id); const v = +e.target.value;
  if (o && v !== o.default) OPTS[id] = v; else delete OPTS[id];
  renderOpts(false);
});
$("#r-opts-reset").addEventListener("click", () => { OPTS = {}; renderOpts(false); });
$("#r-script").addEventListener("change", () => renderOpts());
// ---- game modes that change the map (META.game_modes, mapgen/gamemodes.py; vanilla profile only)
// MODES = selected keys; null = not chosen yet (use META.game_modes.default: the modes the last game had)
let MODES = null;
function modeList() { return (META && META.game_modes && META.game_modes.offered) || []; }
function curModes() {
  const offered = modeList();
  const keys = MODES === null ? ((META && META.game_modes && META.game_modes.default) || []) : MODES;
  return keys.filter(k => offered.some(m => m.key === k && m.available));
}
function renderModes() {
  const g = (META && META.game_modes) || {}, list = modeList();
  $("#r-modes-box").classList.toggle("hidden", !list.length);
  if (!list.length) return;
  const cur = curModes();
  $("#r-modes").innerHTML = list.map(m => `<div><label title="${esc(m.effect_zh)}"><input type="checkbox" data-mode="${esc(m.key)}"
      ${cur.includes(m.key) ? "checked" : ""} ${m.available ? "" : "disabled"}> ${esc(m.label)}</label>
      ${m.verified ? "" : `<span class="opttag">${OPT_NOTE}</span>`} <span class="muted">${esc(m.effect_zh)}${m.in_db ? "（上一局开了）" : ""}</span>
      ${m.problem ? `<div class="warn">${esc(m.problem)}</div>` : ""}</div>`).join("");
  const others = (g.others || []).map(m => m.zh);
  $("#r-modes-other").textContent = others.length ? `其他模式（${others.join("、")}）不影响地图，开不开都一样，这里不用选。` : "";
  const names = list.filter(m => cur.includes(m.key)).map(m => m.zh);
  $("#r-modes-sum").innerHTML = names.length ? `已选：${esc(names.join("、"))}` : "不开";
}
$("#r-modes").addEventListener("change", e => {
  const k = e.target.dataset.mode; if (!k) return;
  const cur = curModes().filter(x => x !== k);
  if (e.target.checked) cur.push(k);
  MODES = modeList().map(m => m.key).filter(x => cur.includes(x));
  renderModes(); scheduleCheck();
});
function readRequest() {
  const mode = ($("input[name=seedmode]:checked") || {}).value || "random";
  const ai = slotsUsed();
  return {script: $("#r-script").value, size: $("#r-size").value, majors: $("#r-majors").value, city_states: $("#r-cs").value,
          human: LEADER, workers: $("#r-workers").value, map_options: Object.assign({}, OPTS), game_modes: curModes(),
          seeds: {mode, count: $("#r-count").value, map_seed: $("#r-mapseed").value, pairs_text: $("#r-pairs").value, pairs_order: "game_map"},
          ...(EXCL.length ? {exclude_city_states: EXCL.slice()} : {}), ...(ai.length ? {ai_leaders: ai} : {}),
          ...(POOLX.some(p => p.length) ? {leader_pools: POOLX.map(p => p.slice())} : {}),
          filter: readFilter()};
}
// seed list of a saved request, game seed first; requests saved before 0.5.0 had the map seed first
function gameFirst(s) {
  const t = s.pairs_text || "";
  return s.pairs_order === "game_map" ? t : t.replace(/^([ \t]*)(-?\d+)([ \t,，]+)(-?\d+)/gm, "$1$4$3$2");
}
function applyRequest(r) {
  if (!r) return;
  if (r.script) $("#r-script").value = r.script;
  if (r.size) $("#r-size").value = r.size;
  $("#r-majors").value = r.majors ?? ""; $("#r-cs").value = r.city_states ?? "";
  LEADER = r.human || "";
  OPTS = Object.assign({}, r.map_options || {});
  if (META) renderOpts();
  MODES = Array.isArray(r.game_modes) ? r.game_modes.slice() : null;   // older saved requests: the last game's modes
  if (META) renderModes();
  $("#r-workers").value = r.workers || (ENV ? ENV.workers : 2);
  const s = r.seeds || {};
  $$("input[name=seedmode]").forEach(x => x.checked = x.value === (s.mode || "random"));
  $("#r-count").value = s.count || 20; $("#r-mapseed").value = s.map_seed ?? ""; $("#r-pairs").value = gameFirst(s);
  const f = r.filter || {};
  RULES = rowsFromSpec(f.rules || []);
  KEYCS = uniq(f.key_city_states);   // older saves may hold one city state several times
  TRIAL = null; renderTrial();
  seedModeUI(); if (META) { applyPlayers(r); renderLeaders(); renderCS(); renderRules(); scheduleCheck(); }
  if (f.upgrade_error) setMsg($("#rule-msg"), "旧版条件无法转换（" + f.upgrade_error + "），已清空条件", false);
  else if (f.upgraded) setMsg($("#rule-msg"), "旧版筛选条件已自动转换为条件规则（含原评分权重对应的加分条件）", true);
  else setMsg($("#rule-msg"), "", true);
}
const builtinPresets = () => (META.builtin_presets || []).filter(b => !b.requires || listOf(b.requires).length);
function renderPresets() {
  const p = META.presets || {};
  const bi = builtinPresets();
  $("#preset-sel").innerHTML = `<option value="">（选择预设）</option>` +
    (bi.length ? `<optgroup label="内置（替换当前条件）">` + bi.map((b, i) => `<option value="builtin:${i}" title="${esc(b.note || "")}">${esc(b.name)}</option>`).join("") + "</optgroup>" : "") +
    `<optgroup label="我的预设">` + Object.keys(p).sort().map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("") + "</optgroup>";
}
$("#preset-load").addEventListener("click", () => {
  const n = $("#preset-sel").value;
  if (n.startsWith("builtin:")) {
    const bi = builtinPresets()[+n.slice(8)];
    if (bi) {
      if (RULES.length && !confirm("内置预设会替换当前全部条件，继续？")) return;
      RULES = rowsFromSpec(clone(bi.filter.rules)); renderRules(); scheduleCheck();
      setMsg($("#preset-msg"), "已套用内置预设：" + bi.name + "（" + (bi.note || "") + "）", true);
    }
    return;
  }
  if (n && META.presets[n]) { applyRequest(META.presets[n]); $("#preset-name").value = n; setMsg($("#preset-msg"), "已载入", true); }
});
$("#preset-save").addEventListener("click", async () => {
  const name = $("#preset-name").value.trim() || ($("#preset-sel").value.startsWith("builtin:") ? "" : $("#preset-sel").value);
  try { const j = await api("/api/presets", {name, request: readRequest()}); META.presets = j.presets; renderPresets(); $("#preset-sel").value = name; setMsg($("#preset-msg"), "已保存", true); }
  catch (e) { setMsg($("#preset-msg"), e.message, false); }
});
$("#preset-del").addEventListener("click", async () => {
  const name = $("#preset-sel").value; if (!name) return;
  if (name.startsWith("builtin:")) { setMsg($("#preset-msg"), "内置预设不能删除", false); return; }
  if (!confirm("删除预设“" + name + "”？")) return;
  const j = await api("/api/presets", {name, delete: true}); META.presets = j.presets; renderPresets(); setMsg($("#preset-msg"), "已删除", true);
});
// ------------------------------------------------------------------ the game's saved configurations (.Civ6Cfg)
async function loadConfigs() {
  const sel = $("#cfg-sel"), keep = sel.value;
  try {
    const j = await api("/api/gamecfg");
    sel.innerHTML = j.items.map(c => `<option value="${esc(c.id)}" ${c.error ? "disabled" : ""}>${esc([c.name, c.error || [c.map, c.size].filter(Boolean).join(" "),
      c.folder + (c.auto ? "·自动保存" : ""), c.time].join("　"))}</option>`).join("") || `<option value="" disabled>（没有保存过配置）</option>`;
    sel.value = keep;
    setMsg($("#cfg-msg"), !j.found ? "没有找到游戏的 Saves 文件夹，可以用“选择文件”" : j.more ? `只列出最近的 ${j.items.length} 份，还有 ${j.more} 份可以用“选择文件”` : "", j.found);
  } catch (e) { setMsg($("#cfg-msg"), e.message, false); }
}
async function importConfig(body, name) {
  const b = $("#cfg-load"); b.disabled = true;
  try {
    const j = await api("/api/gamecfg", body);
    const r = Object.assign(readRequest(), j.request);      // everything the file does not give stays as it is
    const seeds = $("#cfg-seeds").checked;
    if (seeds && j.seeds) r.seeds = Object.assign({}, r.seeds, {mode: "list", pairs_text: j.seeds.game + " " + j.seeds.map, pairs_order: "game_map"});
    applyRequest(r);
    const li = (t, a) => a.length ? `<div>${t}</div><ul>${a.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
    const left = j.left.concat(seeds && !j.seeds ? ["种子：配置里没有读到"] : []);
    $("#cfg-out").innerHTML = `<div class="cfgout"><div><b>${esc(name)}</b>：${esc(j.summary.concat(seeds && j.seeds ? ["种子一对"] : []).join("、"))}</div>` +
      li("没有带入：", left) + li("模组和现在启用的不同（刷图按现在启用的算）：", j.mods) + "</div>";
    setMsg($("#cfg-msg"), j.lost_leaders ? `已导入，但有 ${j.lost_leaders} 个领袖没有带入，见下方` : "已导入", !j.lost_leaders);
  } catch (e) { $("#cfg-out").innerHTML = ""; setMsg($("#cfg-msg"), e.message, false); }
  finally { b.disabled = false; }
}
$("#cfg-box").addEventListener("toggle", () => { if ($("#cfg-box").open) loadConfigs(); });
$("#cfg-refresh").addEventListener("click", loadConfigs);
$("#cfg-load").addEventListener("click", () => {
  const o = $("#cfg-sel").selectedOptions[0];
  if (!o || !o.value) return setMsg($("#cfg-msg"), "请先在列表里选一份配置", false);
  importConfig({id: o.value}, o.textContent.split("　")[0]);
});
$("#cfg-sel").addEventListener("dblclick", e => { if (e.target.value) $("#cfg-load").click(); });
$("#cfg-pick").addEventListener("click", () => $("#cfg-file").click());
$("#cfg-file").addEventListener("change", () => {
  const f = $("#cfg-file").files[0]; if (!f) return;
  $("#cfg-file").value = "";                                // the same file can be picked again
  if (f.size > 2 * 1024 * 1024) return setMsg($("#cfg-msg"), "文件太大（超过 2 MB），不像是游戏配置", false);
  const rd = new FileReader();
  rd.onload = () => importConfig({data: String(rd.result).split(",")[1] || ""}, f.name.replace(/\.Civ6Cfg$/i, ""));
  rd.onerror = () => setMsg($("#cfg-msg"), "读不了这个文件", false);
  rd.readAsDataURL(f);
});
$("#run-start").addEventListener("click", async () => {
  const b = $("#run-start"); b.disabled = true;
  try {
    const request = readRequest();
    let j = await api("/api/runs", {request});
    if (j.confirm) {        // map files newer than the last game: nothing was started yet
      if (!await askStale(j.confirm)) { $("#run-msg").textContent = "没有开始"; return; }
      j = await api("/api/runs", {request, confirmed: true});
    }
    setMsg($("#run-msg"), "已开始：" + j.id, true); CUR = j.id; showTab("runs"); acLater();
  }
  catch (e) { setMsg($("#run-msg"), e.message, false); }
  finally { b.disabled = false; }
});

function askStale(c) {      // -> Promise: roll anyway? Escape and a click beside the box mean no
  const d = $("#staledlg");
  $("#stale-text").textContent = c.text; $("#stale-why").textContent = c.why; $("details", d).open = false;
  d.classList.remove("hidden"); $("#stale-no").focus();
  return new Promise(done => {
    const end = v => { d.classList.add("hidden"); d.onclick = d.onkeydown = null; done(v); };
    d.onclick = e => { if (e.target === d || e.target.id === "stale-no") end(false); else if (e.target.id === "stale-yes") end(true); };
    d.onkeydown = e => {
      if (e.key === "Escape") end(false);
      if (e.key === "Tab") {        // stays inside the box
        const l = [$("summary", d), $("#stale-no"), $("#stale-yes")], i = l.indexOf(document.activeElement);
        e.preventDefault(); l[(i + (e.shiftKey ? 2 : 1)) % 3].focus();
      }
    };
  });
}

// ------------------------------------------------------------------ 自动抽检 (autocheck.py)
let AC = null, ACT = null, ACSEEN = 0, ACOPEN = false;
function acSet(j) {
  AC = j; $("#ac-on").checked = j.enabled; renderAc();
  clearTimeout(ACT); if (j.busy) ACT = setTimeout(acPoll, 2000);
}
async function acPoll() { try { acSet(await api("/api/autocheck")); } catch (e) { /* server gone: shown in the header */ } }
function acLater() { clearTimeout(ACT); ACT = setTimeout(acPoll, 1000); }       // a batch was started: the server looks by itself
async function acKick(force) { ACSEEN = Date.now(); try { acSet(await api("/api/autocheck", {force: !!force})); } catch (e) { /* as above */ } }
const acUnit = x => x.key === "start" ? "个" : "格";
const acBad = s => (s.layers || []).filter(x => x.n);
function acText(s) {
  const g = s.game, one = g ? `${g.time} 的一局（${g.map}${g.size ? "，" + g.size : ""}）` : "", why = String(s.why || "");
  if (s.state === "running") return `正在比对 ${one}，不影响刷图。`;
  if (s.state === "match") return `一致。${one}和刷图器重新生成的图逐格相同。`;
  if (s.state === "different") return `不一致。${one}：` + acBad(s).map(x => `${x.zh} ${x.n} ${acUnit(x)}`).concat(s.players ? [`领袖或城邦 ${s.players} 个`] : []).join("、") + "不同。";
  if (s.stale) return why;
  if (s.state === "incomparable") return `没有比对 ${one}。` + why.slice(0, why.indexOf("。") + 1);
  if (s.state === "error") return `没有比对成。${one ? one + "：" : ""}${why}`;
  if (s.state === "off") return "已关闭。在“刷图要求”页可以打开。";
  return s.state === "never" ? why : s.busy ? "正在查看最近的存档。" : "";
}
function acBody(s) {
  const out = [], p = t => out.push(`<p>${t}</p>`);
  if (s.state === "incomparable" && !s.stale) p(esc(s.why));
  if (s.causes) out.push("<b>可能的原因</b><ul>" + s.causes.map(c => `<li>${esc(c)}</li>`).join("") + "</ul>");
  if (s.layers) out.push(`<table><tr><th>比对内容</th><th>结果（共 ${s.plots} 格）</th></tr>` + s.layers.map(x =>
    `<tr><td>${esc(x.zh)}</td><td>${x.n ? `<span class="bad">${x.n} ${acUnit(x)}不同</span>` : "相同"}</td></tr>`).join("") +
    (s.players == null ? "" : `<tr><td>领袖和城邦</td><td>${s.players ? `<span class="bad">${s.players} 个不同</span>` : "相同"}</td></tr>`) + "</table>");
  if (s.huts_taken) p(`存档里少了 ${s.huts_taken} 个部落村庄，可能是手动存档之前单位已经走进去了，不算不同。`);
  if (s.state === "match") p("这个结果只说明这一局是一致的。");
  if (s.detail) out.push(`<pre class="out">${esc(s.detail)}</pre>`);
  if (s.game) p(`<span class="muted">游戏种子 ${esc(s.game.game_seed)}，地图种子 ${esc(s.game.map_seed)}，存档 ${esc(s.game.file)}${s.checked ? "，比对时间 " + esc(s.checked) : ""}${s.seconds ? "，用时 " + esc(s.seconds) + " 秒" : ""}</span>`);
  if (s.game && !s.busy) p('<button data-ac="again">重新比对</button> <button data-ac="copy">复制详情</button>');
  return out.join("");
}
function renderAc() {
  const text = AC ? acText(AC) : "", body = AC && text ? acBody(AC) : "";
  $$(".acline").forEach(el => {
    const show = text && !(AC.state === "off" && el.closest("#tab-req"));      // there the box itself says it
    el.className = "acline " + (AC ? AC.state : "");
    el.innerHTML = !show ? "" : `<div class="achead"${body ? ` role="button" tabindex="0" aria-expanded="${ACOPEN}"` : ""}><b>自动抽检</b>：${esc(text)}` +
      (body ? `<span class="acmore">${ACOPEN ? "收起" : "详情"}</span>` : "") + `</div>` + (body && ACOPEN ? `<div class="acbody">${body}</div>` : "");
  });
}
function acCopy() {
  const s = AC, at = x => x.at && x.at.length ? "，例如 " + x.at.map(a => `(${a})`).join(" ") : "";
  return copyText([`Civ6 Seed Scout v${ENV ? ENV.version : ""} 自动抽检`, acText(s), `游戏种子 ${s.game.game_seed}，地图种子 ${s.game.map_seed}，地图指纹 ${s.fp || "-"}`]
    .concat((s.layers || []).map(x => `${x.zh}：${x.n ? x.n + ` ${acUnit(x)}不同` + at(x) : "相同"}`), s.players == null ? [] : [`领袖和城邦：${s.players ? s.players + " 个不同" : "相同"}`],
      s.causes || [], s.state === "incomparable" ? [s.why] : [], s.detail ? [s.detail] : []).join("\n"), "已复制");
}
$$(".acline").forEach(el => {
  const flip = e => { if (e.target.closest(".achead[role]")) { ACOPEN = !ACOPEN; renderAc(); const h = $(".achead", el); if (h) h.focus(); } };
  el.addEventListener("click", e => {
    const b = e.target.closest("[data-ac]");
    if (b) return b.dataset.ac === "copy" ? acCopy() : acKick(true);
    flip(e);
  });
  el.addEventListener("keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target.closest(".achead[role]")) { e.preventDefault(); flip(e); } });
});
$("#ac-on").addEventListener("change", async e => {
  try { acSet(await api("/api/config/autocheck", {on: e.target.checked})); } catch (x) { toast(x.message); }
});
// 自动同步 (datawatch.py): the server took over the data of a new game -> show it, without a click. Waits while the user
// is typing or has unsaved settings on screen, since both pages are filled in again.
let SYNCING = false;
const acEditing = () => (document.hasFocus() && document.activeElement && document.activeElement.matches("input:not([type=checkbox]):not([type=radio]), textarea, select")) ||
  !$("#picker").classList.contains("hidden") || !$("#tab-mods").classList.contains("hidden") || $$("#env-fields input").some(i => i.value !== i.defaultValue);
setInterval(async () => {
  if (SYNCING || !ENV) return;
  SYNCING = true;
  try {
    const j = await api("/api/autocheck");
    if (!AC || j.state !== AC.state || j.busy !== AC.busy || j.checked !== AC.checked) acSet(j);
    if (j.stamp && j.stamp !== ENV.stamp && !acEditing()) { await loadEnv(); await reloadMeta(); acKick(); }
  } catch (e) { /* server gone or data incomplete: next time */ }
  finally { SYNCING = false; }
}, 5000);
// back from the game: there may be a new save
document.addEventListener("visibilitychange", () => { if (!document.hidden && Date.now() - ACSEEN > 20000) acKick(); });
window.addEventListener("focus", () => { if (Date.now() - ACSEEN > 20000) acKick(); });

// ------------------------------------------------------------------ runs & results
let CUR = null, ROWS = [], RUNINFO = null, POLL = null, SORT = {key: "score", asc: false}, RSTATS = null;
const PLAYERS_HOW = "开局时必须在游戏里设成一样：排除同样的城邦，领袖放在同样的位置（你是 1 号位，其他文明从上到下是 2 号位、3 号位……），用到的领袖池勾选同样的领袖，否则同一对种子开出来的不是这张图。";
const STATUS_ZH = {running: "运行中", done: "已完成", stopped: "已停止", interrupted: "已中断（可继续）", failed: "失败", unknown: "未知"};
async function loadRuns() {
  const j = await api("/api/runs");
  const sel = $("#run-sel");
  sel.innerHTML = j.runs.map(r => `<option value="${esc(r.id)}">${esc(r.created)} · ${r.experimental ? "[原版·试验性] " : ""}${r.map_options_text ? "[高级设置] " : ""}${r.game_modes_text ? "[游戏模式] " : ""}${r.players_text ? "[指定城邦/领袖] " : ""}${esc(r.script_zh || r.script)} · ${esc(r.size_zh || r.size)} · ${r.progress.done}/${r.progress.total} · 通过 ${r.progress.passed} · ${esc(STATUS_ZH[r.status] || r.status)}</option>`).join("") ||
    "<option value=''>（还没有批次）</option>";
  if (!CUR && j.runs.length) CUR = j.runs[0].id;
  if (CUR) sel.value = CUR;
  ROWS = []; await pollRun(true);
}
$("#run-sel").addEventListener("change", () => { CUR = $("#run-sel").value; ROWS = []; pollRun(true); });
$("#run-stop").addEventListener("click", async () => { if (CUR) { await api(`/api/runs/${CUR}/stop`, {}); toast("已请求停止"); setTimeout(() => pollRun(), 800); } });
$("#run-resume").addEventListener("click", async () => { if (CUR) { try { await api(`/api/runs/${CUR}/resume`, {}); toast("继续运行"); pollRun(); } catch (e) { toast(e.message); } } });
$("#only-pass").addEventListener("change", renderRows);
// ---- 必须条件视图: judge the listed maps again without some of the run's 必须 conditions. Only this table changes; the
// stored results, the reports, the favourites and the statistics keep all conditions.
const HARDOFF = {};                                   // run id -> Set of the conditions taken out, until the page is closed
const hardItems = () => RSTATS ? RSTATS.rules.map((it, k) => ({it, k})).filter(({it}) => it.on !== false && (it.any || it.mode === "hard")) : [];
const hardOff = () => HARDOFF[CUR] || (HARDOFF[CUR] = new Set());
function viewStatus(r) {
  const off = hardOff();
  if (r.status !== "fail" || !off.size || !r.rules) return r.status;
  return hardItems().every(({it}) => off.has(it.id) || (ruleOf(r, it.id) || [])[1]) ? "pass" : "fail";
}
function failsHtml(r) {                               // one reason per failed 必须 condition, in the order of the conditions
  const fails = r.fails || [], off = hardOff();
  const ids = hardItems().filter(({it}) => !(ruleOf(r, it.id) || [])[1]).map(({it}) => it.id);
  return fails.map((t, i) => off.size && ids.length === fails.length && off.has(ids[i]) ? `<span class="ign">${esc(t)}</span>` : esc(t)).join("；");
}
function renderHardView() {
  const box = $("#hard-view"), items = hardItems(), off = hardOff();
  const t = ROWS.filter(r => r.status === "pass" || r.status === "fail"), n0 = t.filter(r => r.status === "pass").length;
  if (!items.length || !t.length) { box.innerHTML = ""; return; }
  const open = !box.firstElementChild || box.firstElementChild.open;
  const head = off.size ? `视图通过 <b class="ok">${t.filter(r => viewStatus(r) === "pass").length}</b> / ${t.length} 张（全部必须条件时通过 ${n0} 张）`
    : `勾掉暂不想管的必须条件，看哪些“未通过”的图在放宽后能通过（${t.length} 张里现在通过 ${n0} 张）`;
  box.innerHTML = `<details${open ? " open" : ""}><summary><b>必须条件视图</b> <span class="muted">${head}</span></summary>` +
    items.map(({it, k}) => `<label class="${off.has(it.id) ? "off" : ""}"><input type="checkbox" data-hard="${esc(it.id)}"${off.has(it.id) ? "" : " checked"}> <b>#${k + 1}</b> ${esc((RSTATS.texts || {})[it.id] || it.id)}</label>`).join("") +
    (off.size ? '<button class="mini" data-hardall>恢复全部必须条件</button>' : "") +
    `<div class="muted">只改本页列表的展示：报告、收藏和上面的条件统计仍按全部条件算。</div></details>`;
}
$("#hard-view").addEventListener("change", e => {
  const id = e.target.dataset.hard; if (!id) return;
  if (e.target.checked) hardOff().delete(id); else hardOff().add(id);
  renderRows();
  const b = $$("#hard-view [data-hard]").find(x => x.dataset.hard === id); if (b) b.focus();
});
$("#hard-view").addEventListener("click", e => { if (e.target.dataset.hardall !== undefined) { hardOff().clear(); renderRows(); } });
async function pollRun(reset) {
  clearTimeout(POLL);
  if (!CUR) { $("#rows").innerHTML = ""; $("#run-head").innerHTML = ""; renderErrBox(null); return; }
  const id = CUR;
  let j;
  try { j = await api(`/api/runs/${id}?since=${reset ? 0 : ROWS.length}`); } catch (e) { $("#run-prog").textContent = e.message; return; }
  if (id !== CUR) return;
  if (reset) ROWS = [];
  ROWS = ROWS.concat(j.rows);
  RUNINFO = j.run;
  RSTATS = j.rule_stats || null;
  $("#run-rulestats").innerHTML = RSTATS ? `<details open><summary><b>条件统计</b> <span class="muted">每条条件单独的通过率、只因它没通过的地图数（瓶颈），以及全部必须条件同时满足的比例</span></summary>` +
    statsTable(RSTATS.stats, RSTATS.texts, RSTATS.rules) + "</details>" : "";
  const p = j.progress, r = j.run;
  const opt = $("#run-sel").selectedOptions[0];   // keep the picker label in step with the live progress
  if (opt && opt.value === id) opt.textContent = opt.textContent.replace(/ · \d+\/\d+ · 通过 \d+ · [^·]+$/, ` · ${p.done}/${p.total} · 通过 ${p.passed} · ${STATUS_ZH[r.status] || r.status}`);
  $("#run-exp").innerHTML = r.experimental ? `<div class="profile exp"><b>原版模式（风云变幻，没有启用和而不同）</b><span class="exptag">${EXP_NOTE}</span>
    原版模式已和实机逐格对比过 2 局（大陆、小），完全一致；其他地图和尺寸还没有对比过。</div>` : "";
  $("#run-head").innerHTML = `<div class="seeds">${esc(r.script_zh || r.script)} · ${esc(r.size_zh || r.size)} · 我的领袖 ${esc(r.human_zh || "随机")}${r.experimental ? `<span class="exptag">原版·试验性</span>` : ""}${r.map_options_text ? `<span class="opttag">高级设置·非默认</span>` : ""}</div>
    ${r.map_options_text ? `<div class="profile exp"><b>高级设置（非默认）：${esc(r.map_options_text)}</b><br>${OPTS_HOW}</div>` : ""}
    ${r.game_modes_text ? `<div class="profile exp"><b>游戏模式：${esc(r.game_modes_text)}</b>
      开局时在游戏设置里勾选同样的模式。</div>` : ""}
    ${r.players_text ? `<div class="profile exp"><b>${esc(r.players_text)}</b><br>${PLAYERS_HOW}</div>` : ""}
    <div class="muted">条件：${esc(r.filter_text || "-")}</div>`;
  $("#pbar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
  const eta = p.eta_s == null ? "" : ` · 预计剩余 ${p.eta_s >= 3600 ? (p.eta_s / 3600).toFixed(1) + " 小时" : Math.ceil(p.eta_s / 60) + " 分钟"}`;
  $("#run-prog").innerHTML = `<b class="${r.status === "running" ? "warnc" : (r.status === "done" ? "ok" : (r.status === "failed" ? "bad" : ""))}">${esc(STATUS_ZH[r.status] || r.status)}</b> · 完成 ${p.done}/${p.total} · 通过 <span class="ok">${p.passed}</span> · 跳过 ${p.skipped} · 出错 ${p.errors ? `<a class="bad errlink" data-goerr title="查看出错原因">${p.errors}</a>` : 0}` +
    (p.maps_per_min ? ` · ${p.maps_per_min} 张/分钟` : "") + eta + timingText(r, p) + keyScanText(p.key_scan);
  renderErrBox(j);
  $("#run-stop").disabled = r.status !== "running";
  $("#run-resume").disabled = !(r.status === "stopped" || r.status === "interrupted" || r.status === "failed");
  if (j.rows.length || reset) renderRows();
  if (r.status === "running") POLL = setTimeout(() => pollRun(), 2000);
}
// key city states of a run (key_scan.json of the engine): seeds checked / dropped before generation
function keyScanText(k) {
  if (!k) return "";
  let t = `<div>关键城邦：为凑齐关键城邦检查了 ${k.checked} 个种子，跳过 ${k.skipped} 个（缺关键城邦的种子不生成）`;
  if (k.given_skipped) t += `，其中自己填的种子跳过 ${k.given_skipped} 个（结果表里写明缺哪个）`;
  t += "</div>";
  if (k.capped) t += `<div class="warn">⚠ 连续 ${k.cap} 个随机种子都缺关键城邦，已停止寻找：只凑到 ${k.found} 个种子` +
    (k.planned ? `（要 ${k.planned} 个）` : "") + "。请减少关键城邦或增加城邦数。</div>";
  return t;
}
// ---- errors of a run: a box under the progress line with the most common reason (all reasons and the full texts
// expandable and copyable), the failure of the whole run (roll.py died: exit code + roll.log tail) and 复制诊断信息
let ERRBOX = {html: "", texts: []};
const tagText = t => String(t || "").replace(/^m(-?\d+)_g(-?\d+)$/, "$1 / $2");
function renderErrBox(j) {
  const box = $("#run-err");
  const es = j && j.progress.error_summary, f = j && j.run.failure;
  if (!es && !f) { box.className = ""; box.innerHTML = ""; ERRBOX = {html: "", texts: []}; return; }
  const texts = [];
  const pre = t => { texts.push(t); return `<pre class="out">${esc(t)}</pre><button class="mini" data-errcopy="${texts.length - 1}">复制这段</button>`; };
  let h = "";
  if (f && !f.all_errors) h += `<div class="errhead">${esc(f.head)}</div><details><summary>查看完整信息（退出码说明和运行日志末尾）</summary>${pre(f.text)}</details>`;
  if (es) {
    const g = es.groups[0], many = es.kinds > 1;
    h += `<div class="errhead">${f && f.all_errors ? `批次失败：全部 ${es.n} 张都出错` : `出错 ${es.n} 张`}${many ? `（${es.kinds} 种原因）` : ""}，${many ? `最常见的原因（${g.count} 张）` : "原因"}：<span class="errmsg">${esc(g.head)}</span></div>`;
    if (many && es.latest.head !== g.head) h += `<div>最近出错的一张（${esc(tagText(es.latest.tag))}）：${esc(es.latest.head)}</div>`;
    h += `<details><summary>查看完整错误信息${many ? `（按原因分组）` : ""}</summary>` +
      es.groups.map(x => `<div class="errgrp"><b>${x.count} 张</b>：${esc(x.head)} <span class="muted">例如 ${x.tags.map(t => esc(tagText(t))).join("、")}</span>${pre(x.text)}</div>`).join("") +
      (es.kinds > es.groups.length ? `<div class="muted">另有 ${es.kinds - es.groups.length} 种原因没有列出：点结果表里的“出错”查看每一张。</div>` : "") + "</details>";
  }
  h += `<div class="erract"><button id="run-diag" class="primary">复制诊断信息</button><span class="muted">反馈问题时把复制的文字发给作者：包含版本、系统、这一批的设置、环境摘要、错误原文和日志末尾（路径里的 Windows 用户名已换成 %USERPROFILE%）。点结果表里的“出错”可以看每一张的完整信息。</span></div>`;
  if (h === ERRBOX.html) return;                      // unchanged: keep the expanded / collapsed state as it is
  const open = $$("#run-err details").map(d => d.open);
  box.className = "errbox"; box.innerHTML = h; ERRBOX = {html: h, texts};
  $$("#run-err details").forEach((d, i) => { if (open[i]) d.open = true; });
}
async function copyDiag(run) {
  if (!run) return;
  try { const j = await api(`/api/runs/${encodeURIComponent(run)}/diag`); await copyText(j.text, "已复制诊断信息，可以粘贴发给作者"); }
  catch (e) { toast("诊断信息生成失败：" + e.message); }
}
$("#run-err").addEventListener("click", e => {
  const k = e.target.dataset.errcopy;
  if (k !== undefined) { copyText(ERRBOX.texts[+k] || "", "已复制错误信息"); return; }
  if (e.target.id === "run-diag") copyDiag(CUR);
});
$("#run-prog").addEventListener("click", e => {
  if (!e.target.closest("[data-goerr]")) return;
  const b = $("#run-err"); if (!b.firstElementChild) return;
  const top = b.getBoundingClientRect().top + window.scrollY - $("header.top").offsetHeight - 14;
  window.scrollTo({top: Math.max(0, top), behavior: "smooth"});
  const d = b.querySelector("details:last-of-type"); if (d) d.open = true;
});
function showErr(tag) {
  const r = ROWS.find(x => x.tag === tag); if (!r) return;
  $("#errdlg-title").textContent = `出错：游戏种子 ${r.game_seed} / 地图种子 ${r.map_seed}`;
  $("#errdlg-text").textContent = r.error || "（没有错误信息）";
  $("#errdlg").classList.remove("hidden");
}
$("#errdlg-copy").addEventListener("click", () => copyText($("#errdlg-text").textContent, "已复制错误信息"));
$("#errdlg-diag").addEventListener("click", () => copyDiag(CUR));
$("#errdlg-close").addEventListener("click", () => $("#errdlg").classList.add("hidden"));
$("#errdlg").addEventListener("click", e => { if (e.target.id === "errdlg") $("#errdlg").classList.add("hidden"); });
// Average waiting time per generated map and per passing map. Rows written by the roller carry "wall" = wall clock
// since the previous finished row (their sum is the real run time, also across stop / resume). Older rows only have
// their own process time; with N workers side by side the wall time per map is about that divided by N.
function fmtDur(s) { return s >= 3600 ? (s / 3600).toFixed(1) + " 小时" : s >= 90 ? (s / 60).toFixed(1) + " 分钟" : s.toFixed(1) + " 秒"; }
function timingText(r, p) {
  const t = ROWS.filter(x => (x.status === "pass" || x.status === "fail") && x.seconds > 0);
  if (!t.length) return "";
  const sum = t.reduce((a, x) => a + x.seconds, 0), par = Math.max(1, Math.min(+r.workers || 1, t.length));
  const exact = t.every(x => x.wall != null);
  const wall = exact ? ROWS.reduce((a, x) => a + (x.wall || 0), 0) : sum / par;
  const np = t.filter(x => x.status === "pass").length, ab = exact ? "" : "约 ";
  return `<br><span class="muted" title="${exact ? "按实际运行时间计算" : "旧批次没有记录实际运行时间，按每张图的生成用时和并行进程数估算"}">` +
    `总用时 ${ab}${fmtDur(wall)} · 平均每张图 ${ab}<b>${fmtDur(wall / t.length)}</b>（单张生成 ${fmtDur(sum / t.length)}，${par} 进程并行）· ` +
    (np ? `平均每张通过的图 ${ab}<b>${fmtDur(wall / np)}</b>（通过率 ${(100 * np / t.length).toFixed(1)}%）` : "还没有通过的图") + `</span>`;
}
const COLS = [
  ["#", null], ["结果", "status"], ["分数", "score"], ["游戏种子 / 地图种子", "game_seed"], ["文明（领袖）", "civ_zh"],
  ["关键城邦（环）", "key"], ["异大陆", "foreign"], ["海", "sea"], ["深海", "ocean"], ["沿海", "coastal"], ["河", "river"], ["淡水", "fresh_water"],
  ["3环锤", "r3_prod"], ["3环粮", "r3_food"], ["最近文明", "nearest_major"], ["9环奢侈", "lux_types_r9"], ["9环村庄", "goody_r9"],
  ["淡水格", "fresh"], ["山脉格", "mtn"], ["行业（可开种数）", "ind"], ["自然奇观", "nw"], ["战略（格）", "strat"], ["未通过原因", "fails"], ["耗时", "seconds"],
];
const LEGACY_COLS = new Set(["fresh", "mtn", "ind", "nw", "strat"]);
function ruleCols() {   // one column per rule of the run (leaf rules, groups shown through their members)
  if (!RSTATS) return [];
  const out = [];
  RSTATS.rules.forEach((it, k) => {
    if (it.on === false) return;
    if (it.any) it.any.forEach((m, j) => out.push({id: m.id, top: it.id, label: `#${k + 1}${"abcdefghij"[j]}`, rule: m}));
    else out.push({id: it.id, top: it.id, label: `#${k + 1}`, rule: it});
  });
  return out;
}
function ruleOf(r, id) { const e = (r.rules || []).find(x => x[0] === id); return e || null; }
const zhOf = (src, k) => { const e = ((META && META.lists) || {})[src]; const x = e && e.find(y => y.key === k); return x ? x.zh : k; };
function indText(m) {
  const i = m.ind; if (!i) return "-";
  return `${i.q}（` + Object.entries(i.cats).map(([k, q]) => zhOf("industry_categories", k) + q).join(" ") + "）";
}
function stratText(m) {
  const s = m.strat; if (!s) return "-";
  return Object.entries(s.counts).map(([k, n]) => zhOf("strategic_resources", k) + n).join(" ");
}
function val(r, k) {
  const m = r.metrics || {};
  if (k === "status") return {pass: 0, fail: 1, skipped: 2, error: 3}[viewStatus(r)] ?? 4;
  if (k === "score") return r.score ?? -1e9;
  if (k === "game_seed" || k === "civ_zh" || k === "seconds") return r[k];
  if (k === "fails") return (r.fails || []).length;
  if (k.startsWith("rule:")) { const e = ruleOf(r, k.slice(5)); return e ? (e[2] == null ? -1e9 : e[2]) : -2e9; }
  if (k === "key") return m.nearest_key_cs ?? 999;
  if (k === "ind") return m.ind ? m.ind.q : -1;
  if (k === "nw") return m.nw ? m.nw.n : -1;
  if (k === "strat") return m.strat ? Object.values(m.strat.counts).reduce((a, b) => a + b, 0) : -1;
  return m[k] ?? (typeof m[k] === "boolean" ? m[k] : 999);
}
function renderRows() {
  renderHardView();
  const only = $("#only-pass").checked, off = hardOff();
  let rows = ROWS.filter(r => !only || viewStatus(r) === "pass");
  const k = SORT.key;
  rows = rows.slice().sort((a, b) => {
    let x = val(a, k), y = val(b, k);
    if (typeof x === "boolean") x = x ? 1 : 0; if (typeof y === "boolean") y = y ? 1 : 0;
    const c = (x > y) - (x < y);
    return SORT.asc ? c : -c;
  });
  const rc = ruleCols();
  const legacy = ROWS.some(r => r.metrics && (r.metrics.ind || r.metrics.strat)) || !RSTATS;
  const cols = COLS.filter(([, key]) => legacy || !LEGACY_COLS.has(key));
  const thc = ([t, key, tip]) => `<th data-k="${key || ""}" title="${esc(tip || "")}" class="${key === SORT.key ? "sorted" + (SORT.asc ? " asc" : "") : ""}">${esc(t)}</th>`;
  const fi = cols.findIndex(c => c[1] === "fails");
  const th = cols.slice(0, fi).map(thc).join("") + rc.map(c => thc([c.label, "rule:" + c.id, (RSTATS.texts || {})[c.id] || ""])).join("") + cols.slice(fi).map(thc).join("");
  const body = rows.map((r, i) => {
    const m = r.metrics || {};
    const pair = `${r.game_seed} ${r.map_seed}`;
    const st = {pass: '<span class="ok">通过</span>', fail: '<span class="bad">未通过</span>', skipped: '<span class="muted">跳过</span>', error: '<span class="bad errlink" title="点击查看完整错误信息">出错</span>'}[viewStatus(r)] || esc(r.status);
    const inView = viewStatus(r) !== r.status;          // passes only without the conditions taken out
    const keys = (m.key_cs || []).map(x => `${x[0]}${x[1]}${x[2] ? "" : "海"}`).join("，") || "-";
    const reason = r.status === "skipped" ? esc(r.reason || "") : r.status === "error" ? esc(r.error_head || r.error || "") : failsHtml(r);
    const clickable = r.status === "pass" || r.status === "fail";
    return `<tr class="${clickable ? "r" : r.status === "error" ? "e" : ""} ${inView ? "pass viewpass" : r.status}" data-tag="${esc(r.tag)}"${r.status === "error" ? ' title="点击查看完整错误信息"' : ""}>
      <td class="num">${i + 1}</td><td>${st}${inView ? ' <span class="viewtag" title="按全部必须条件是未通过">视图通过</span>' : ""}</td><td class="num">${dash(r.score)}</td>
      <td class="seed">${clickable ? `<button class="star${FAVKEYS.has(CUR + "/" + r.tag) ? " on" : ""}" data-star="${esc(r.tag)}" title="收藏">${FAVKEYS.has(CUR + "/" + r.tag) ? "★" : "☆"}</button> ` : ""}${esc(r.game_seed)} / ${esc(r.map_seed)} <button class="copy" data-copy="${esc(pair)}" title="复制“游戏种子 地图种子”">复制</button></td>
      <td>${esc(r.civ_zh || "-")}${r.leader_zh ? "（" + esc(r.leader_zh) + "）" : ""}</td><td>${esc(keys)}</td>
      <td class="num">${dash(m.foreign)}</td><td class="num">${dash(m.sea)}</td><td class="num">${dash(m.ocean)}</td>
      <td>${yn(m.coastal)}</td><td>${yn(m.river)}</td><td>${yn(m.fresh_water)}</td>
      <td class="num">${dash(m.r3_prod)}</td><td class="num">${dash(m.r3_food)}</td><td class="num">${dash(m.nearest_major)}</td>
      <td class="num">${dash(m.lux_types_r9)}</td><td class="num">${dash(m.goody_r9)}</td>
      ${legacy ? `<td class="num" title="${m.fresh_n ? m.fresh_n + " 环内淡水陆地格" : ""}">${dash(m.fresh)}</td><td class="num" title="${m.mtn_n ? m.mtn_n + " 环内山脉格" : ""}">${dash(m.mtn)}</td>
      <td title="所选类别中、N 环内同种≥M 个的资源种数">${esc(indText(m))}</td><td class="num" title="${esc(m.nw ? (m.nw.list || []).map(x => zhOf("natural_wonders", x[0]) + x[1] + "环").join("、") : "")}">${m.nw ? m.nw.n : "-"}</td><td>${esc(stratText(m))}</td>` : ""}
      ${rc.map(c => { const e = ruleOf(r, c.id); if (!e) return "<td></td>";
        const soft = c.rule.mode === "soft", ign = off.has(c.top), v = e[2] == null ? (c.rule.agg && c.rule.agg.fn === "nearest" ? "无" : "-") : e[2];
        return `<td class="num ${soft ? "" : ign ? "muted" : e[1] ? "ok" : "bad"}" title="${esc((RSTATS.texts || {})[c.id] || "")}">${esc(v)}${soft && e[3] ? `<span class="muted">+${e[3]}</span>` : ""}</td>`; }).join("")}
      <td class="reason">${reason}</td><td class="num">${r.seconds == null ? "-" : dash(r.seconds) + "s"}</td></tr>`;
  }).join("");
  $("#rows").innerHTML = `<tr>${th}</tr>` + (body || `<tr><td colspan="${cols.length + rc.length}" class="muted">还没有结果</td></tr>`);
}
$("#rows").addEventListener("click", async e => {
  const st = e.target.dataset.star;
  if (st) { e.stopPropagation(); await starResult(CUR, st); return; }
  const cp = e.target.dataset.copy;
  if (cp) {
    e.stopPropagation();
    await copyText(cp, "已复制：" + cp);
    return;
  }
  const th = e.target.closest("th");
  if (th && th.dataset.k) { SORT = {key: th.dataset.k, asc: SORT.key === th.dataset.k ? !SORT.asc : false}; renderRows(); return; }
  const tr = e.target.closest("tr.r");
  if (tr) { openDetail(CUR, tr.dataset.tag); return; }
  const te = e.target.closest("tr.e");
  if (te) showErr(te.dataset.tag);
});
let DETAIL = null;
function openDetail(run, tag, title) {
  DETAIL = {run, tag};
  $("#detail-star").classList.remove("hidden"); $("#detail-share").classList.remove("hidden");
  $("#detail-star").textContent = FAVKEYS.has(run + "/" + tag) ? "★ 已收藏" : "☆ 收藏";
  openReport(`/report/${encodeURIComponent(run)}/${encodeURIComponent(tag)}/scout_report.html`, tag, title);
}
function openReport(url, tag, title) {
  const w = window.open(url, "_blank");            // own tab, the dashboard stays as it is
  if (w) { try { w.opener = null; } catch (_) {} return; }
  // pop-up blocked (e.g. after a long regeneration): fall back to the in-page overlay
  $("#detail-title").textContent = (title || "地图详情 ") + tag.replace(/^m(-?\d+)_g(-?\d+)$/, "游戏种子 $2 · 地图种子 $1") + "（首次打开需几秒生成）";
  $("#detail-open").href = url;
  $("#detail-frame").src = url;
  $("#detail").classList.remove("hidden");
}
$("#detail-star").addEventListener("click", async () => { if (DETAIL) { await starResult(DETAIL.run, DETAIL.tag); $("#detail-star").textContent = FAVKEYS.has(DETAIL.run + "/" + DETAIL.tag) ? "★ 已收藏" : "☆ 收藏"; } });
$("#detail-share").addEventListener("click", async () => {
  if (!DETAIL) return;
  try { const j = DETAIL.fav ? {share: DETAIL.fav} : await api("/api/share", {run_id: DETAIL.run, tag: DETAIL.tag}); await copyText(j.share, "已复制分享码"); }
  catch (e) { toast(e.message); }
});
$("#detail-close").addEventListener("click", () => { $("#detail").classList.add("hidden"); $("#detail-frame").src = "about:blank"; });
document.addEventListener("keydown", e => { if (e.key === "Escape") { $("#detail-close").click(); $("#errdlg-close").click(); } });

async function copyText(text, msg) {
  try { await navigator.clipboard.writeText(text); }
  catch (_) { const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select(); document.execCommand("copy"); t.remove(); }
  toast(msg || "已复制");
}

// ------------------------------------------------------------------ favourites
let FAVS = [], FAVKEYS = new Set(), FAVFP = null, FAVSEL = new Set();
async function loadFavs() {
  const j = await api("/api/favorites");
  FAVS = j.items; FAVFP = j.fingerprint;
  FAVKEYS = new Set(FAVS.filter(f => f.origin).map(f => f.origin.run_id + "/" + f.origin.tag));
  $("#fav-path").textContent = j.path;
  $("#fav-count").textContent = FAVS.length ? `（${FAVS.length}）` : "";
  return j;
}
async function starResult(run, tag) {
  try {
    if (FAVKEYS.has(run + "/" + tag)) { toast("已经收藏过了（在“收藏”页管理）"); return; }
    const j = await api("/api/favorites/add", {run_id: run, tag});
    await loadFavs(); renderRows();
    toast(j.added ? "已收藏 ★" : "这对种子已在收藏里");
  } catch (e) { toast(e.message); }
}
const MODS_ZH = p => !p || p === "auto" ? "自动（按游戏里启用的模组）" : p === "none" ? "全部关闭（只跑地图脚本）" :
  p.split(",").map(k => { const m = ((ENV && ENV.env.info.map_mods) || []).find(x => x.key === k); return m ? m.name : k; }).join("、");
function favMetrics(r) {
  const m = r.metrics || {}, out = [];
  if (r.score != null) out.push("分数 " + r.score);
  if (m.foreign != null) out.push("异大陆 " + m.foreign);
  if (m.sea != null) out.push("海 " + m.sea);
  if (m.fresh_water != null) out.push("淡水 " + yn(m.fresh_water));
  if (m.r3_prod != null) out.push("3环锤 " + m.r3_prod);
  if (m.fresh != null) out.push(`${m.fresh_n}环淡水格 ${m.fresh}`);
  if (m.mtn != null) out.push(`${m.mtn_n}环山 ${m.mtn}`);
  if (m.ind) out.push("行业 " + indText(m));
  if (m.nw) out.push(`${m.nw.within}环奇观 ${m.nw.n}`);
  if (m.strat) out.push("战略 " + stratText(m));
  return out.join(" · ");
}
// note, tags, seeds and the names shown, plus the English of those this machine's game data has
function favTexts(f) {
  const s = f.setup, r = f.result || {}, M = META || {}, find = (l, k, v) => (M[l] || []).find(x => x[k] === v) || {};
  const ld = [s.human].concat(s.ai_leaders || []).filter(Boolean).map(k => find("leaders", "leader", k))
    .concat((M.leaders || []).find(l => l.civ_zh === r.civ_zh && l.leader_zh === r.leader_zh) || []);
  return [f.note, `${s.game_seed} ${s.map_seed}`, s.script_zh, s.size_zh, r.civ_zh, r.leader_zh].concat(f.tags || [],
    [s.human_zh, f.players_text, f.map_options_text, f.game_modes_text].filter(Boolean).join("、").split(/[（）、；：]/),
    find("scripts", "script", s.script).en, find("sizes", "type", s.size).en, ld.flatMap(l => [l.leader_en, l.civ_en]),
    (s.exclude_city_states || []).concat(s.key_city_states || []).map(k => find("city_states", "civ", k).en));
}
function renderFavs() {
  const q = $("#fav-q").value;
  const list = FAVS.filter(f => searchHit(q, f, () => favTexts(f)));
  $("#fav-list").innerHTML = list.length ? `<tr><th><input type="checkbox" id="fav-all"></th><th>游戏种子 / 地图种子</th><th>地图</th><th>领袖 / 文明</th><th>模组适配</th><th>主要指标</th><th>备注 / 标签</th><th>收藏时间</th><th></th></tr>` + list.map(f => {
    const s = f.setup, r = f.result || {}, pair = `${s.game_seed} ${s.map_seed}`;
    const fp = f.map_fp_match === false ? `<div class="bad" title="收藏时的地图指纹 ${esc(f.map_fp)}，本机 ${esc(f.map_fp_local)}">⚠ ${esc(f.map_fp_text)}</div>` :
      f.map_fp_match == null && f.fp_match === false ? `<div class="bad" title="收藏时的模组组合 / 游戏版本指纹 ${esc(f.fingerprint)} ≠ 本机 ${esc(FAVFP)}">⚠ 模组组合不同，重新生成可能不一样</div>` : "";
    return `<tr data-fid="${esc(f.id)}"><td><input type="checkbox" data-fsel="${esc(f.id)}" ${FAVSEL.has(f.id) ? "checked" : ""}></td>
      <td class="seed">${esc(s.game_seed)} / ${esc(s.map_seed)} <button class="copy" data-copy="${esc(pair)}">复制</button><br>
        <button class="sharebtn" data-share="${esc(f.share)}" title="${esc(f.share)}">复制分享码</button></td>
      <td>${esc(s.script_zh || s.script)} · ${esc(s.size_zh || s.size)}<br><span class="muted">${esc(s.majors)} 文明 · ${esc(s.city_states)} 城邦</span>${f.map_options_text ? `<br><span title="${OPTS_HOW}">高级设置：${esc(f.map_options_text)}</span> ${OPT_TAG}` : ""}${f.game_modes_text ? `<br>游戏模式：${esc(f.game_modes_text)}` : ""}${f.players_text ? `<br><span title="${PLAYERS_HOW}">${esc(f.players_text)}</span>` : ""}</td>
      <td>${esc(s.human_zh || (s.human ? s.human : "随机"))}${r.civ_zh ? `<br><span class="muted">${esc(r.civ_zh)}${r.leader_zh ? "（" + esc(r.leader_zh) + "）" : ""}</span>` : ""}</td>
      <td>${esc(MODS_ZH(s.post_mods))}</td>
      <td class="fm">${esc(favMetrics(r)) || '<span class="muted">（分享码导入，打开报告后可见）</span>'}${fp}${f.filter_text ? `<details><summary class="muted">当时的条件</summary>${esc(f.filter_text)}</details>` : ""}</td>
      <td><textarea class="fnote" data-fnote="${esc(f.id)}" rows="2" maxlength="2000" placeholder="备注">${esc(f.note)}</textarea>
        <input class="ftags" data-ftags="${esc(f.id)}" value="${esc((f.tags || []).join(", "))}" placeholder="标签，逗号分隔"></td>
      <td class="muted">${esc(f.created)}</td>
      <td><button data-fopen="${esc(f.id)}">打开报告</button><br><button data-fdel="${esc(f.id)}">删除</button></td></tr>`;
  }).join("") : `<tr><td class="muted">还没有收藏。在“运行与结果”里点 ☆，或在下面粘贴别人的分享码。</td></tr>`;
}
$("#fav-q").addEventListener("input", renderFavs);
$("#fav-list").addEventListener("change", async e => {
  const t = e.target;
  if (t.id === "fav-all") { $$("[data-fsel]").forEach(c => { c.checked = t.checked; t.checked ? FAVSEL.add(c.dataset.fsel) : FAVSEL.delete(c.dataset.fsel); }); return; }
  if (t.dataset.fsel) { t.checked ? FAVSEL.add(t.dataset.fsel) : FAVSEL.delete(t.dataset.fsel); return; }
  const id = t.dataset.fnote || t.dataset.ftags;
  if (!id) return;
  try {
    const j = await api("/api/favorites/update", t.dataset.fnote ? {id, note: t.value} : {id, tags: t.value});
    const i = FAVS.findIndex(f => f.id === id); if (i >= 0) FAVS[i] = j.item;
    if (t.dataset.ftags) t.value = j.item.tags.join(", ");
    toast("已保存");
  } catch (er) { toast(er.message); }
});
$("#fav-list").addEventListener("click", async e => {
  const t = e.target;
  if (t.dataset.copy) return copyText(t.dataset.copy, "已复制：" + t.dataset.copy);
  if (t.dataset.share) return copyText(t.dataset.share, "已复制分享码（对方需要相同的模组组合和游戏版本）");
  if (t.dataset.fdel) {
    if (!confirm("删除这条收藏？（不影响刷图结果）")) return;
    await api("/api/favorites/delete", {ids: [t.dataset.fdel]}); FAVSEL.delete(t.dataset.fdel); await loadFavs(); renderFavs(); return;
  }
  if (t.dataset.fopen) openFav(t.dataset.fopen, t);
});
async function openFav(id, btn) {
  const f = FAVS.find(x => x.id === id);
  try {
    let j = await api("/api/favorites/open", {id, dry: true});
    if (j.need_regen) {
      if (!confirm("原来的地图文件已不在（批次被删或来自分享码）。现在按保存的设置重新生成这张图？（约半分钟到两分钟）")) return;
      j = await api("/api/favorites/open", {id});
    }
    if (j.regen_run) {
      btn.disabled = true; btn.textContent = "生成中…";
      const t0 = Date.now();
      for (;;) {
        await new Promise(r => setTimeout(r, 2000));
        const p = await api(`/api/runs/${j.regen_run}?since=0`);
        btn.textContent = `生成中… ${Math.round((Date.now() - t0) / 1000)} 秒`;
        if (p.run.status !== "running") {
          const row = p.rows.find(r => r.tag === j.tag);
          btn.disabled = false; btn.textContent = "打开报告";
          if (!row || !(row.status === "pass" || row.status === "fail")) { toast("重新生成失败：" + (row ? (row.error_head || row.error || row.reason || row.status) : ((p.run.failure && p.run.failure.head) || p.run.status))); return; }
          break;
        }
      }
      j = await api("/api/favorites/open", {id});
    }
    if (j.url) {
      DETAIL = {fav: f.share};
      $("#detail-star").classList.add("hidden"); $("#detail-share").classList.remove("hidden");
      openReport(j.url, `m${f.setup.map_seed}_g${f.setup.game_seed}`, "收藏 ");
    }
  } catch (e) { btn.disabled = false; btn.textContent = "打开报告"; toast(e.message); }
}
$("#fav-export").addEventListener("click", async () => {
  const ids = Array.from(FAVSEL);
  if (!ids.length && !confirm("没有勾选，导出全部收藏？")) return;
  const doc = await api("/api/favorites/export", {ids});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 1)], {type: "application/json"}));
  a.download = "刷图收藏-" + new Date().toISOString().slice(0, 10) + ".json";
  document.body.appendChild(a); a.click(); a.remove();
  setMsg($("#fav-msg"), `已导出 ${doc.items.length} 条`, true);
});
$("#fav-import-file").addEventListener("change", async e => {
  const file = e.target.files[0]; e.target.value = "";
  if (!file) return;
  if (file.size > 3 * 1024 * 1024) { setMsg($("#fav-msg"), "文件过大", false); return; }
  let data;
  try { data = JSON.parse(await file.text()); } catch (_) { setMsg($("#fav-msg"), "不是有效的 JSON 文件", false); return; }
  favImportResult(api("/api/favorites/import", {data}));
});
$("#fav-code-import").addEventListener("click", () => favImportResult(api("/api/favorites/import_code", {code: $("#fav-code").value})));
async function favImportResult(p) {
  try {
    const j = await p;
    setMsg($("#fav-msg"), `导入 ${j.added} 条，重复跳过 ${j.duplicates} 条`, true);
    $("#fav-warn").innerHTML = (j.warnings || []).map(w => `<div class="warn">${esc(w)}</div>`).join("");
    if (j.added) $("#fav-code").value = "";
    await loadFavs(); renderFavs();
  } catch (e) { setMsg($("#fav-msg"), e.message, false); $("#fav-warn").innerHTML = ""; }
}

// ------------------------------------------------------------------ validation
let VPOLL = null, VSEL = null;
async function loadCaptures() {
  clearTimeout(VPOLL);
  const j = await api("/api/captures");
  const busy = j.captures.some(c => c.result && c.result.state === "running") || (j.collect && j.collect.state === "running");
  $("#val-table").innerHTML = `<tr><th>采集</th><th>脚本 / 尺寸 / 种子</th><th>采集时间</th><th>上次验证</th><th></th></tr>` + (j.captures.map(c => {
    const a = c.args || {}, r = c.result;
    let res = '<span class="muted">未验证</span>';
    if (r) res = r.state === "running" ? `<span class="warnc">进行中：${esc(r.stage || "")}</span>` :
      r.state === "error" ? `<span class="bad">出错</span>` : r.state === "interrupted" ? '<span class="muted">已中断</span>' :
      r.all_equal ? `<span class="ok">全部一致</span> <span class="muted">${esc(r.finished || "")}</span>` : `<span class="bad">第一个不一致：${esc(r.first)}</span> <span class="muted">${esc(r.finished || "")}</span>`;
    return `<tr><td><a href="#val" data-vs="${esc(c.name)}">${esc(c.name)}</a></td>
      <td>${c.args_error ? `<span class="bad">${esc(c.args_error)}</span>` : esc(`${a.script} · ${a.size} · 游戏 ${a["game-seed"]} · 地图 ${a.seed}`)}</td>
      <td>${esc(c.mtime)}</td><td>${res}</td>
      <td><button data-val="${esc(c.name)}" ${c.args_error || (r && r.state === "running") ? "disabled" : ""}>一键验证</button></td></tr>`;
  }).join("") || `<tr><td colspan="5" class="muted">采集目录（${esc(j.captures_dir)}）里还没有采集</td></tr>`);
  const co = j.collect;
  if (co) { const o = $("#val-collect-out"); o.classList.remove("hidden"); o.textContent = (co.state === "running" ? "正在导入…\n" : `导入完成（退出码 ${co.code ?? "-"}）\n`) + (co.output || ""); }
  $("#val-collect").disabled = !!(co && co.state === "running");
  if (VSEL) renderValDetail(j.captures.find(c => c.name === VSEL));
  if (busy && !$("#tab-val").classList.contains("hidden")) VPOLL = setTimeout(loadCaptures, 2000);
}
function renderValDetail(c) {
  if (!c) { $("#val-detail").innerHTML = ""; return; }
  const r = c.result;
  let h = `<h3>${esc(c.name)}</h3>`;
  if (!r) h += '<p class="muted">还没有验证过，点“一键验证”。</p>';
  else if (r.state === "running") h += `<p class="warnc">验证中：${esc(r.stage || "")}（巨大地图约需 1–2 分钟）</p>`;
  if (r) {
    if (r.state === "done") {
      h += r.all_equal ? `<p class="ok" style="font-size: 20.5px">全部一致</p>` : `<p class="bad" style="font-size: 20.5px">第一个不一致的阶段：${esc(r.first)}</p>`;
      h += `<table><tr><th>阶段</th><th>不一致格数</th></tr>` + Object.entries(r.counts || {}).map(([s, n]) =>
        `<tr class="${s === r.first ? "key" : ""}"><td>${esc(s)}</td><td class="num">${n ? `<span class="bad">${n}</span>` : '<span class="ok">0</span>'}</td></tr>`).join("") + "</table>";
      h += `<p class="muted">生成用时 ${esc(r.gen_seconds)} 秒，完成于 ${esc(r.finished)}</p><details><summary>对比器完整输出</summary><pre class="out">${esc(r.compare_output || "")}</pre></details>`;
    } else if (r.state === "error") h += `<p class="bad">${esc(r.error)}</p>`;
    if (r.log) h += `<details><summary>运行日志</summary><pre class="out">${esc(r.log)}</pre></details>`;
  }
  h += `<details><summary>采集摘要（summary.txt）</summary><pre class="out">${esc(c.summary_full || "")}</pre></details>`;
  $("#val-detail").innerHTML = h;
}
$("#val-table").addEventListener("click", async e => {
  const n = e.target.dataset.val, s = e.target.dataset.vs;
  if (s) { e.preventDefault(); VSEL = s; loadCaptures(); }
  if (n) { VSEL = n; try { await api(`/api/captures/${encodeURIComponent(n)}/validate`, {}); toast("开始验证 " + n); } catch (er) { toast(er.message); } loadCaptures(); }
});
$("#val-collect").addEventListener("click", async () => { try { await api("/api/captures/collect", {}); } catch (e) { toast(e.message); } loadCaptures(); });

// ------------------------------------------------------------------ boot
(async () => {
  try { await loadEnv(); } catch (e) { $("#env-warn").innerHTML = `<div class="warn">${esc(e.message)}</div>`; }
  try { await loadMeta(); } catch (e) { setMsg($("#run-msg"), "载入表单数据失败：" + e.message, false); }
  try { await loadFavs(); } catch (e) { /* shown on the favourites page */ }
  const t = (location.hash || "").slice(1);
  showTab(t || "req");
  acKick();
})();
