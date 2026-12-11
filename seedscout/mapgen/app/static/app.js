"use strict";
// AutoCiv 刷图器 front end. Plain JS, no build step. All server data is inserted via esc() / textContent.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const yn = b => b == null ? "-" : (b ? "是" : "否");
const dash = v => v == null ? "-" : v;

async function api(path, body) {
  const opt = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
  const r = await fetch(path, opt);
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

// ------------------------------------------------------------------ tabs
function showTab(name) {
  $$("#tabs a").forEach(a => a.classList.toggle("active", a.dataset.tab === name));
  $$(".tab").forEach(s => s.classList.toggle("hidden", s.id !== "tab-" + name));
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  if (name === "runs") loadRuns();
  if (name === "val") loadCaptures();
  if (name === "fav") loadFavs().then(renderFavs);
}
$$("#tabs a").forEach(a => a.addEventListener("click", () => showTab(a.dataset.tab)));

// ------------------------------------------------------------------ environment
let ENV = null;
async function loadEnv(refresh) {
  const j = await api("/api/env" + (refresh ? "?refresh=1" : ""));
  ENV = j;
  $("#ver").textContent = "v" + j.version;
  $("#cfgpath").textContent = j.config_path;
  renderEnv(j);
  renderMods(j);
  return j;
}
// three states: ok (✔ green), error (✘ red: a real problem), info (○ blue: optional / informational, not a problem)
const chkLevel = c => c.level === "info" ? "info" : (c.level === "error" || (!c.level && !c.ok)) ? "bad" : "ok";
const stateSpan = (lvl, text) => `<span class="st ${lvl}">${esc(text)}</span>`;
function renderEnv(j) {
  const e = j.env, f = e.fields;
  $("#env-warn").innerHTML = e.warnings.map(w => `<div class="warn">${esc(w)}</div>`).join("");
  const rows = Object.keys(f).map(k => {
    const x = f[k];
    const checks = x.checks.map(c => `<span class="chk ${chkLevel(c)}">${esc(c.label)}</span>`).join("");
    const manual = x.source === "manual" ? x.value : "";
    return `<tr><th>${esc(x.label)}</th><td>
      <input class="path" data-field="${esc(k)}" value="${esc(manual)}" placeholder="${esc(x.auto ? "自动：" + x.auto : (k === "runs_dir" ? "自动：" + x.value : "未检测到，请手动填写"))}">
      <div>${x.source === "manual" ? '<span class="muted">手动</span> ' : (x.source === "auto" ? '<span class="muted">自动</span> ' : "")}${checks}</div></td></tr>`;
  });
  $("#env-fields").innerHTML = rows.join("");
  const i = e.info, db = i.databases || {};
  const dbrow = k => { const d = db[k] || {}; return d.mtime ? `${esc(d.mtime)}（${esc(d.age_hours)} 小时前）` : "-"; };
  $("#env-info").innerHTML = [
    ["平台", i.platform || "未检测到"], ["游戏版本", (i.game_version || "-") + (i.steam_buildid ? "（Steam build " + i.steam_buildid + "）" : "")],
    ["玩法数据库时间", dbrow("gameplay_db"), 1], ["配置数据库时间", dbrow("config_db"), 1],
    ["Mods.sqlite 时间", i.mods_sqlite_mtime || "-"],
    ["当前模组组", i.enabled_group ? `${i.enabled_group}（启用 ${i.enabled_mod_count} 个）` : "未知"],
    ["刷图引擎", j.engine.title], ["roll.py", j.engine.roll_status || "-"],
  ].map(r => `<tr><th>${esc(r[0])}</th><td>${r[2] ? r[1] : esc(r[1])}</td></tr>`).join("");
  $("#env-hid").innerHTML = "<tr><th>文件夹</th><th>版本</th><th>启用</th></tr>" + (i.hid || []).map(h =>
    `<tr><td>${esc(h.folder)}${h.main ? "" : ' <span class="muted">（可选子模组）</span>'}</td><td>${esc(h.version || "-")}</td><td>${
      h.enabled == null ? stateSpan("info", "未知（没有 Mods.sqlite）") : h.enabled ? stateSpan("ok", "已启用") :
      h.main ? stateSpan("bad", "未启用") : stateSpan("info", "未启用（可选）")}</td></tr>`).join("") +
    ((i.hid || []).some(h => h.main) ? "" : `<tr><td colspan="3">${stateSpan("bad", "Mods 目录里没有找到和而不同")}</td></tr>`);
  $("#env-builtin").innerHTML = "<tr><th>文件</th><th>变量</th><th>值</th><th>存在</th></tr>" + (i.engine_builtin || []).map(b =>
    `<tr><td>${esc(b.file)}</td><td>${esc(b.name)}</td><td>${esc(b.value)}</td><td>${b.exists ? stateSpan("ok", "存在") : stateSpan("bad", "不存在")}</td></tr>`).join("");
  $("#engine-sel").value = j.engine.choice || "local";
  $("#engine-sel").querySelector("option[value=roll]").disabled = !j.engine.roll_ok;
  $("#engine-status").textContent = "当前：" + j.engine.title + "。roll.py：" + (j.engine.roll_status || "-");
  const bad = ["game_dir", "mods_dir", "gameplay_db", "engine_dir", "python_exe"].filter(k => !f[k].ok);
  $("#envbadge").innerHTML = bad.length ? `<span class="bad">环境未就绪：${bad.length} 项</span>` :
    (e.warnings.length ? `<span class="warnc">环境可用，有 ${e.warnings.length} 条提醒</span>` : '<span class="ok">环境就绪</span>');
}
$("#env-save").addEventListener("click", async () => {
  const p = {};
  $$("#env-fields input[data-field]").forEach(i => p[i.dataset.field] = i.value.trim());
  try { const j = await api("/api/config/paths", {paths: p}); setMsg($("#env-msg"), "已保存", true); await loadEnv(); META = null; }
  catch (e) { setMsg($("#env-msg"), e.message, false); }
});
$("#engine-save").addEventListener("click", async () => {
  try { await api("/api/config/engine", {engine: $("#engine-sel").value}); await loadEnv(); setMsg($("#engine-msg"), "已保存", true); }
  catch (e) { setMsg($("#engine-msg"), e.message, false); }
});
$("#env-refresh").addEventListener("click", async () => { await loadEnv(true); setMsg($("#env-msg"), "已重新检测", true); });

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
  META = await api("/api/meta");
  $("#r-script").innerHTML = META.scripts.map(s => `<option value="${esc(s.script)}">${esc(s.zh)}（${esc(s.file)}）</option>`).join("");
  $("#r-size").innerHTML = META.sizes.map(s => `<option value="${esc(s.type)}">${esc(s.zh)}</option>`).join("");
  $("#r-cpu").textContent = "本机 " + META.cpu_count + " 个逻辑核心；每张图一个进程";
  // filter fields
  renderFilterFields();
  $("#score-fields").innerHTML = META.score_fields.map(s =>
    `<div class="ff"><span class="lab">${esc(s.label)}</span><input type="number" step="0.5" data-s="${esc(s.key)}" value="${s.default}"></div>`).join("");
  renderPresets();
  applyRequest(META.last_request || defaultRequest());
  renderLeaders(); renderCS();
}
// ---- filter fields (kinds: int / tri / bool / pick (chips) / counts (per-item minimum))
let PICKS = {};          // pick field key -> [selected keys]
const listOf = f => (META.lists || {})[f.source] || [];
function fieldAvailable(f) {
  if (f.kind === "pick" || f.kind === "counts") return listOf(f).length > 0;
  if (f.needs_pick) { const p = META.filter_fields.find(x => x.key === f.needs_pick); return p ? fieldAvailable(p) : true; }
  return true;
}
function renderFilterFields() {
  const groups = [];
  META.filter_fields.forEach(f => { if (!groups.includes(f.group)) groups.push(f.group); });
  $("#filter-fields").innerHTML = groups.map(g => {
    const fs = META.filter_fields.filter(f => f.group === g && fieldAvailable(f));
    const missing = META.filter_fields.some(f => f.group === g && !fieldAvailable(f));
    if (!fs.length) return missing ? `<div class="fgroup"><div class="fgh">${esc(g)}</div><div class="muted">当前玩法数据库没有这类数据（例如没有启用和而不同），此类条件已隐藏。</div></div>` : "";
    const big = fs.some(f => f.kind === "pick" || f.kind === "counts");
    return `<div class="fgroup${big ? " big" : ""}"><div class="fgh">${esc(g)}${g === "行业" ? ' <span class="muted">和而不同专属；不选类别 = 不检查</span>' : ""}</div><div class="ffields">` + fs.map(f => {
      let ctl;
      const tip = esc(f.help || "");
      if (f.kind === "pick") {
        return `<div class="ff wide" title="${tip}"><span class="lab">${esc(f.label)}</span><div class="chips pick" data-pick="${esc(f.key)}"></div></div>` +
          (f.help ? `<div class="ff wide muted">${esc(f.help)}</div>` : "");
      }
      if (f.kind === "counts") {
        return `<div class="ff wide" title="${tip}"><span class="lab">${esc(f.label)}</span><div class="counts">` + listOf(f).map(e =>
          `<label title="${esc(e.reveal_zh ? "开局看不见，" + e.reveal_zh + " 揭示" : "")}">${esc(e.zh)}${e.reveal_zh ? '<span class="muted">（隐）</span>' : ""} ≥ <input type="number" min="0" max="100" data-c="${esc(f.key)}" data-ck="${esc(e.key)}"></label>`).join("") +
          `</div></div>` + (f.help ? `<div class="ff wide muted">${esc(f.help)}</div>` : "");
      }
      if (f.kind === "int") ctl = `<input type="number" data-f="${esc(f.key)}" min="${f.min}" max="${f.max}" value="${f.default == null ? "" : f.default}">${f.unit ? " " + esc(f.unit) : ""}`;
      else if (f.kind === "tri") ctl = `<select data-f="${esc(f.key)}"><option value="">任意</option><option value="yes">是</option><option value="no">否</option></select>`;
      else ctl = `<input type="checkbox" data-f="${esc(f.key)}" ${f.default ? "checked" : ""}>`;
      return `<div class="ff${f.needs_keys ? " needkeys" : ""}${f.needs_pick ? " needpick" : ""}" data-needpick="${esc(f.needs_pick || "")}" title="${tip}"><span class="lab">${esc(f.label)}</span>${ctl}</div>`;
    }).join("") + "</div></div>";
  }).join("");
  renderPicks();
}
function renderPicks() {
  $$("[data-pick]").forEach(el => {
    const f = META.filter_fields.find(x => x.key === el.dataset.pick), sel = PICKS[f.key] || [];
    el.innerHTML = listOf(f).map(e => {
      const tip = [e.en, e.resources ? e.resources + " 种资源" : "", (e.buildings_zh || []).length ? "相关建筑：" + e.buildings_zh.join("、") : ""].filter(Boolean).join("；");
      return `<span class="chip${sel.includes(e.key) ? " on" : ""}" data-pk="${esc(f.key)}" data-pv="${esc(e.key)}" title="${esc(tip)}">${sel.includes(e.key) ? "✔ " : ""}${esc(e.zh)}</span>`;
    }).join("");
  });
  $$("[data-needpick]").forEach(el => { if (el.dataset.needpick) el.style.opacity = (PICKS[el.dataset.needpick] || []).length ? 1 : .45; });
}
document.addEventListener("click", e => {
  const c = e.target.closest("[data-pk]");
  if (!c) return;
  const k = c.dataset.pk, v = c.dataset.pv, cur = PICKS[k] || [];
  PICKS[k] = cur.includes(v) ? cur.filter(x => x !== v) : cur.concat([v]);
  renderPicks();
});
function defaultRequest() {
  const size = META.sizes.find(s => s.type === "MAPSIZE_HUGE") || META.sizes[0];
  return {script: META.scripts.length ? META.scripts[0].script : "", size: size.type, majors: size.majors, city_states: size.city_states,
          human: "", seeds: {mode: "random", count: 20}, workers: ENV ? ENV.workers : 2, filter: {require: {}, key_city_states: []}};
}
$("#r-size").addEventListener("change", () => {
  const s = META.sizes.find(x => x.type === $("#r-size").value);
  if (s) { $("#r-majors").value = s.majors; $("#r-cs").value = s.city_states; }
});
function leaderLabel(l) { return `${l.leader_zh}（${l.civ_zh}）${l.ocean_start ? " ⚠海上出生，不支持" : ""}`; }
function renderLeaders() {
  const q = $("#r-leader-q").value.trim().toLowerCase();
  const list = META.leaders.filter(l => !q || (l.leader_zh + l.civ_zh + l.leader + l.civ).toLowerCase().includes(q));
  $("#r-leader").innerHTML = `<option value="">（随机）</option>` + list.map(l =>
    `<option value="${esc(l.leader)}" ${l.leader === LEADER ? "selected" : ""}>${esc(leaderLabel(l))}</option>`).join("");
  const cur = META.leaders.find(l => l.leader === LEADER);
  $("#r-leader-cur").textContent = "当前：" + (cur ? leaderLabel(cur) : "随机");
}
$("#r-leader-q").addEventListener("input", renderLeaders);
$("#r-leader").addEventListener("change", () => { LEADER = $("#r-leader").value; renderLeaders(); });
function renderCS() {
  const q = $("#cs-q").value.trim().toLowerCase();
  const avail = META.city_states.filter(c => !KEYCS.includes(c.civ) && (!q || (c.zh + c.civ).toLowerCase().includes(q)));
  $("#cs-list").innerHTML = avail.slice(0, q ? 200 : 40).map(c => `<span class="chip" data-cs="${esc(c.civ)}">${esc(c.zh)}</span>`).join("") +
    (!q && avail.length > 40 ? `<span class="muted">…共 ${avail.length} 个，输入搜索</span>` : "");
  $("#cs-sel").innerHTML = KEYCS.length ? KEYCS.map(k => { const c = META.city_states.find(x => x.civ === k);
    return `<span class="chip" data-cs="${esc(k)}" title="点击移除">★ ${esc(c ? c.zh : k)} ✕</span>`; }).join("") : '<span class="muted">未选择（城邦相关条件不检查）</span>';
  $$(".needkeys").forEach(el => el.style.opacity = KEYCS.length ? 1 : .45);
}
$("#cs-q").addEventListener("input", renderCS);
$("#cs-list").addEventListener("click", e => { const c = e.target.dataset.cs; if (c) { KEYCS.push(c); renderCS(); } });
$("#cs-sel").addEventListener("click", e => { const c = e.target.dataset.cs; if (c) { KEYCS = KEYCS.filter(x => x !== c); renderCS(); } });
$$("input[name=seedmode]").forEach(r => r.addEventListener("change", seedModeUI));
function seedModeUI() {
  const m = ($("input[name=seedmode]:checked") || {}).value;
  $$(".sm").forEach(tr => tr.classList.toggle("hidden", !tr.classList.contains("sm-" + m)));
}
function readRequest() {
  const mode = $("input[name=seedmode]:checked").value;
  const req = {};
  $$("#filter-fields [data-f]").forEach(el => {
    req[el.dataset.f] = el.type === "checkbox" ? el.checked : el.value;
  });
  Object.keys(PICKS).forEach(k => { if ($(`[data-pick="${k}"]`)) req[k] = PICKS[k].slice(); });
  $$("#filter-fields [data-c]").forEach(el => { if (el.value !== "" && el.value !== "0") (req[el.dataset.c] = req[el.dataset.c] || {})[el.dataset.ck] = el.value; });
  const score = {};
  $$("#score-fields [data-s]").forEach(el => score[el.dataset.s] = el.value);
  return {script: $("#r-script").value, size: $("#r-size").value, majors: $("#r-majors").value, city_states: $("#r-cs").value,
          human: LEADER, workers: $("#r-workers").value,
          seeds: {mode, count: $("#r-count").value, map_seed: $("#r-mapseed").value, pairs_text: $("#r-pairs").value},
          filter: {require: req, key_city_states: KEYCS.slice(), score}};
}
function applyRequest(r) {
  if (!r) return;
  if (r.script) $("#r-script").value = r.script;
  if (r.size) $("#r-size").value = r.size;
  $("#r-majors").value = r.majors ?? ""; $("#r-cs").value = r.city_states ?? "";
  LEADER = r.human || "";
  $("#r-workers").value = r.workers || (ENV ? ENV.workers : 2);
  const s = r.seeds || {};
  $$("input[name=seedmode]").forEach(x => x.checked = x.value === (s.mode || "random"));
  $("#r-count").value = s.count || 20; $("#r-mapseed").value = s.map_seed ?? ""; $("#r-pairs").value = s.pairs_text || "";
  const f = r.filter || {}, req = f.require || {};
  applyFilterRequire(req);
  $$("#score-fields [data-s]").forEach(el => { const v = (f.score || {})[el.dataset.s]; if (v != null && v !== "") el.value = v; });
  KEYCS = (f.key_city_states || []).slice();
  seedModeUI(); if (META) { renderLeaders(); renderCS(); }
}
function applyFilterRequire(req, partial) {
  if (!partial) PICKS = {};
  META.filter_fields.filter(x => x.kind === "pick").forEach(x => { if (!partial || x.key in req) PICKS[x.key] = (req[x.key] || []).slice(); });
  $$("#filter-fields [data-c]").forEach(el => { if (!partial || el.dataset.c in req) { const v = (req[el.dataset.c] || {})[el.dataset.ck]; el.value = v == null ? "" : v; } });
  renderPicks();
  $$("#filter-fields [data-f]").forEach(el => {
    if (partial && !(el.dataset.f in req)) return;
    const fd = META.filter_fields.find(x => x.key === el.dataset.f) || {};
    const v = el.dataset.f in req ? req[el.dataset.f] : fd.default;
    if (el.type === "checkbox") el.checked = v == null ? !!fd.default : !!v;
    else if (el.tagName === "SELECT") el.value = v === true ? "yes" : v === false ? "no" : (v || "");
    else el.value = v == null ? "" : v;
  });
}
function renderPresets() {
  const p = META.presets || {};
  const bi = (META.builtin_presets || []).filter(b => !b.requires || listOf({source: b.requires}).length);
  $("#preset-sel").innerHTML = `<option value="">（选择预设）</option>` +
    (bi.length ? `<optgroup label="内置（只改对应的筛选条件）">` + bi.map((b, i) => `<option value="builtin:${i}" title="${esc(b.note || "")}">${esc(b.name)}</option>`).join("") + "</optgroup>" : "") +
    `<optgroup label="我的预设">` + Object.keys(p).sort().map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("") + "</optgroup>";
}
$("#preset-load").addEventListener("click", () => {
  const n = $("#preset-sel").value;
  if (n.startsWith("builtin:")) {
    const bi = (META.builtin_presets || []).filter(b => !b.requires || listOf({source: b.requires}).length)[+n.slice(8)];
    if (bi) { applyFilterRequire((bi.filter || {}).require || {}, true); setMsg($("#preset-msg"), "已套用内置预设：" + bi.name + "（" + (bi.note || "") + "）", true); }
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
$("#run-start").addEventListener("click", async () => {
  const b = $("#run-start"); b.disabled = true;
  try { const j = await api("/api/runs", {request: readRequest()}); setMsg($("#run-msg"), "已开始：" + j.id, true); CUR = j.id; showTab("runs"); }
  catch (e) { setMsg($("#run-msg"), e.message, false); }
  finally { b.disabled = false; }
});

// ------------------------------------------------------------------ runs & results
let CUR = null, ROWS = [], RUNINFO = null, POLL = null, SORT = {key: "score", asc: false};
const STATUS_ZH = {running: "运行中", done: "已完成", stopped: "已停止", interrupted: "已中断（可继续）", failed: "失败", unknown: "未知"};
async function loadRuns() {
  const j = await api("/api/runs");
  const sel = $("#run-sel");
  sel.innerHTML = j.runs.map(r => `<option value="${esc(r.id)}">${esc(r.created)} · ${esc(r.script_zh || r.script)} · ${esc(r.size_zh || r.size)} · ${r.progress.done}/${r.progress.total} · 通过 ${r.progress.passed} · ${esc(STATUS_ZH[r.status] || r.status)}</option>`).join("") ||
    "<option value=''>（还没有批次）</option>";
  if (!CUR && j.runs.length) CUR = j.runs[0].id;
  if (CUR) sel.value = CUR;
  ROWS = []; await pollRun(true);
}
$("#run-sel").addEventListener("change", () => { CUR = $("#run-sel").value; ROWS = []; pollRun(true); });
$("#run-stop").addEventListener("click", async () => { if (CUR) { await api(`/api/runs/${CUR}/stop`, {}); toast("已请求停止"); setTimeout(() => pollRun(), 800); } });
$("#run-resume").addEventListener("click", async () => { if (CUR) { try { await api(`/api/runs/${CUR}/resume`, {}); toast("继续运行"); pollRun(); } catch (e) { toast(e.message); } } });
$("#only-pass").addEventListener("change", renderRows);
async function pollRun(reset) {
  clearTimeout(POLL);
  if (!CUR) { $("#rows").innerHTML = ""; $("#run-head").innerHTML = ""; return; }
  const id = CUR;
  let j;
  try { j = await api(`/api/runs/${id}?since=${reset ? 0 : ROWS.length}`); } catch (e) { $("#run-prog").textContent = e.message; return; }
  if (id !== CUR) return;
  if (reset) ROWS = [];
  ROWS = ROWS.concat(j.rows);
  RUNINFO = j.run;
  const p = j.progress, r = j.run;
  $("#run-head").innerHTML = `<div class="seeds">${esc(r.script_zh || r.script)} · ${esc(r.size_zh || r.size)} · 我的领袖 ${esc(r.human_zh || "随机")}</div>
    <div class="muted">条件：${esc(r.filter_text || "-")}</div>`;
  $("#pbar").style.width = (p.total ? 100 * p.done / p.total : 0) + "%";
  const eta = p.eta_s == null ? "" : ` · 预计剩余 ${p.eta_s >= 3600 ? (p.eta_s / 3600).toFixed(1) + " 小时" : Math.ceil(p.eta_s / 60) + " 分钟"}`;
  $("#run-prog").innerHTML = `<b class="${r.status === "running" ? "warnc" : (r.status === "done" ? "ok" : "")}">${esc(STATUS_ZH[r.status] || r.status)}</b> · 完成 ${p.done}/${p.total} · 通过 <span class="ok">${p.passed}</span> · 跳过 ${p.skipped} · 出错 ${p.errors}` +
    (p.maps_per_min ? ` · ${p.maps_per_min} 张/分钟` : "") + eta;
  $("#run-stop").disabled = r.status !== "running";
  $("#run-resume").disabled = !(r.status === "stopped" || r.status === "interrupted" || r.status === "failed");
  if (j.rows.length || reset) renderRows();
  if (r.status === "running") POLL = setTimeout(() => pollRun(), 2000);
}
const COLS = [
  ["#", null], ["结果", "status"], ["分数", "score"], ["地图种子 / 游戏种子", "map_seed"], ["文明（领袖）", "civ_zh"],
  ["关键城邦（环）", "key"], ["异大陆", "foreign"], ["海", "sea"], ["深海", "ocean"], ["沿海", "coastal"], ["河", "river"], ["淡水", "fresh_water"],
  ["3环锤", "r3_prod"], ["3环粮", "r3_food"], ["最近文明", "nearest_major"], ["9环奢侈", "lux_types_r9"], ["9环村庄", "goody_r9"],
  ["淡水格", "fresh"], ["山脉格", "mtn"], ["行业（可开种数）", "ind"], ["自然奇观", "nw"], ["战略（格）", "strat"], ["未通过原因", "fails"], ["耗时", "seconds"],
];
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
  if (k === "status") return {pass: 0, fail: 1, skipped: 2, error: 3}[r.status] ?? 4;
  if (k === "score") return r.score ?? -1e9;
  if (k === "map_seed" || k === "civ_zh" || k === "seconds") return r[k];
  if (k === "fails") return (r.fails || []).length;
  if (k === "key") return m.nearest_key_cs ?? 999;
  if (k === "ind") return m.ind ? m.ind.q : -1;
  if (k === "nw") return m.nw ? m.nw.n : -1;
  if (k === "strat") return m.strat ? Object.values(m.strat.counts).reduce((a, b) => a + b, 0) : -1;
  return m[k] ?? (typeof m[k] === "boolean" ? m[k] : 999);
}
function renderRows() {
  const only = $("#only-pass").checked;
  let rows = ROWS.filter(r => !only || r.status === "pass");
  const k = SORT.key;
  rows = rows.slice().sort((a, b) => {
    let x = val(a, k), y = val(b, k);
    if (typeof x === "boolean") x = x ? 1 : 0; if (typeof y === "boolean") y = y ? 1 : 0;
    const c = (x > y) - (x < y);
    return SORT.asc ? c : -c;
  });
  const th = COLS.map(([t, key]) => `<th data-k="${key || ""}" class="${key === SORT.key ? "sorted" + (SORT.asc ? " asc" : "") : ""}">${esc(t)}</th>`).join("");
  const body = rows.map((r, i) => {
    const m = r.metrics || {};
    const pair = `${r.map_seed} ${r.game_seed}`;
    const st = {pass: '<span class="ok">通过</span>', fail: '<span class="bad">未通过</span>', skipped: '<span class="muted">跳过</span>', error: '<span class="bad">出错</span>'}[r.status] || esc(r.status);
    const keys = (m.key_cs || []).map(x => `${x[0]}${x[1]}${x[2] ? "" : "海"}`).join("，") || "-";
    const reason = r.status === "skipped" ? r.reason : r.status === "error" ? r.error : (r.fails || []).join("；");
    const clickable = r.status === "pass" || r.status === "fail";
    return `<tr class="${clickable ? "r" : ""} ${r.status}" data-tag="${esc(r.tag)}">
      <td class="num">${i + 1}</td><td>${st}</td><td class="num">${dash(r.score)}</td>
      <td class="seed">${clickable ? `<button class="star${FAVKEYS.has(CUR + "/" + r.tag) ? " on" : ""}" data-star="${esc(r.tag)}" title="收藏">${FAVKEYS.has(CUR + "/" + r.tag) ? "★" : "☆"}</button> ` : ""}${esc(r.map_seed)} / ${esc(r.game_seed)} <button class="copy" data-copy="${esc(pair)}" title="复制“地图种子 游戏种子”">复制</button></td>
      <td>${esc(r.civ_zh || "-")}${r.leader_zh ? "（" + esc(r.leader_zh) + "）" : ""}</td><td>${esc(keys)}</td>
      <td class="num">${dash(m.foreign)}</td><td class="num">${dash(m.sea)}</td><td class="num">${dash(m.ocean)}</td>
      <td>${yn(m.coastal)}</td><td>${yn(m.river)}</td><td>${yn(m.fresh_water)}</td>
      <td class="num">${dash(m.r3_prod)}</td><td class="num">${dash(m.r3_food)}</td><td class="num">${dash(m.nearest_major)}</td>
      <td class="num">${dash(m.lux_types_r9)}</td><td class="num">${dash(m.goody_r9)}</td>
      <td class="num" title="${m.fresh_n ? m.fresh_n + " 环内淡水陆地格" : ""}">${dash(m.fresh)}</td><td class="num" title="${m.mtn_n ? m.mtn_n + " 环内山脉格" : ""}">${dash(m.mtn)}</td>
      <td title="所选类别中、N 环内同种≥M 个的资源种数">${esc(indText(m))}</td><td class="num" title="${esc(m.nw ? (m.nw.list || []).map(x => zhOf("natural_wonders", x[0]) + x[1] + "环").join("、") : "")}">${m.nw ? m.nw.n : "-"}</td><td>${esc(stratText(m))}</td>
      <td class="reason">${esc(reason || "")}</td><td class="num">${dash(r.seconds)}s</td></tr>`;
  }).join("");
  $("#rows").innerHTML = `<tr>${th}</tr>` + (body || `<tr><td colspan="${COLS.length}" class="muted">还没有结果</td></tr>`);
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
  if (tr) openDetail(CUR, tr.dataset.tag);
});
let DETAIL = null;
function openDetail(run, tag, title) {
  DETAIL = {run, tag};
  $("#detail-star").classList.remove("hidden"); $("#detail-share").classList.remove("hidden");
  $("#detail-star").textContent = FAVKEYS.has(run + "/" + tag) ? "★ 已收藏" : "☆ 收藏";
  openReport(`/report/${encodeURIComponent(run)}/${encodeURIComponent(tag)}/scout_report.html`, tag, title);
}
function openReport(url, tag, title) {
  $("#detail-title").textContent = (title || "地图详情 ") + tag.replace("m", "地图种子 ").replace("_g", " · 游戏种子 ") + "（首次打开需几秒生成）";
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
document.addEventListener("keydown", e => { if (e.key === "Escape") $("#detail-close").click(); });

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
function renderFavs() {
  const q = $("#fav-q").value.trim().toLowerCase();
  const list = FAVS.filter(f => !q || JSON.stringify([f.note, f.tags, f.setup, f.result && f.result.civ_zh]).toLowerCase().includes(q));
  $("#fav-list").innerHTML = list.length ? `<tr><th><input type="checkbox" id="fav-all"></th><th>种子</th><th>地图</th><th>领袖 / 文明</th><th>模组适配</th><th>主要指标</th><th>备注 / 标签</th><th>收藏时间</th><th></th></tr>` + list.map(f => {
    const s = f.setup, r = f.result || {}, pair = `${s.map_seed} ${s.game_seed}`;
    const fp = f.fp_match === false ? `<div class="bad" title="收藏时的模组组合 / 游戏版本指纹 ${esc(f.fingerprint)} ≠ 本机 ${esc(FAVFP)}">⚠ 模组组合不同，重新生成可能不一样</div>` : "";
    return `<tr data-fid="${esc(f.id)}"><td><input type="checkbox" data-fsel="${esc(f.id)}" ${FAVSEL.has(f.id) ? "checked" : ""}></td>
      <td class="seed">${esc(s.map_seed)} / ${esc(s.game_seed)} <button class="copy" data-copy="${esc(pair)}">复制</button><br>
        <button class="sharebtn" data-share="${esc(f.share)}" title="${esc(f.share)}">复制分享码</button></td>
      <td>${esc(s.script_zh || s.script)} · ${esc(s.size_zh || s.size)}<br><span class="muted">${esc(s.majors)} 文明 · ${esc(s.city_states)} 城邦</span></td>
      <td>${esc(s.human_zh || (s.human ? s.human : "随机"))}${r.civ_zh ? `<br><span class="muted">${esc(r.civ_zh)}${r.leader_zh ? "（" + esc(r.leader_zh) + "）" : ""}</span>` : ""}</td>
      <td>${esc(MODS_ZH(s.post_mods))}</td>
      <td class="fm">${esc(favMetrics(r)) || '<span class="muted">（分享码导入，打开报告后可见）</span>'}${fp}</td>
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
          if (!row || !(row.status === "pass" || row.status === "fail")) { toast("重新生成失败：" + (row ? (row.error || row.reason || row.status) : p.run.status)); return; }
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
      <td>${c.args_error ? `<span class="bad">${esc(c.args_error)}</span>` : esc(`${a.script} · ${a.size} · 地图 ${a.seed} · 游戏 ${a["game-seed"]}`)}</td>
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
      h += r.all_equal ? `<p class="ok" style="font-size:18px">全部一致</p>` : `<p class="bad" style="font-size:18px">第一个不一致的阶段：${esc(r.first)}</p>`;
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
  showTab(["env", "req", "mods", "runs", "fav", "val"].includes(t) ? t : "req");
})();
