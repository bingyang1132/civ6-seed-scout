"""AutoCiv 刷图器: local web app (Python standard library HTTP server, binds 127.0.0.1 only).

    python server.py [--port 0] [--open]        port 0 = pick a free port; --open = open the default browser

Security: listens on 127.0.0.1 only; rejects requests whose Host header is not 127.0.0.1/localhost:<port>;
POST bodies must be JSON with a same-origin Origin (when the browser sends one); paths from requests are
validated (config.validate_path_value) and run/report/capture identifiers must match strict patterns; the only
processes started are the fixed engine commands in engine.py / validate.py.
"""
import argparse
import base64
import binascii
import hashlib
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import autocheck  # noqa: E402
import datawatch  # noqa: E402
import config  # noqa: E402
import detect  # noqa: E402
import diag  # noqa: E402
import engine as engine_mod  # noqa: E402
import favorites as fav  # noqa: E402
import filterspec  # noqa: E402
import gamecfg  # noqa: E402
import lastgame  # noqa: E402
import gamedata  # noqa: E402
import hidmeta  # noqa: E402
import paths  # noqa: E402
import mapfp  # noqa: E402
import mapopts  # noqa: E402  (mapgen/mapopts.py; paths put mapgen/ on sys.path)
import gamemodes  # noqa: E402  (mapgen/gamemodes.py)
import playersetup  # noqa: E402  (mapgen/playersetup.py)
import validate  # noqa: E402

VERSION = "0.5.3"
# shown on the 关于 page and in the footer
LINKS = {"author": "bingyang1132",
         "github": "https://github.com/bingyang1132/civ6-seed-scout",
         "releases": "https://github.com/bingyang1132/civ6-seed-scout/releases",
         "issues": "https://github.com/bingyang1132/civ6-seed-scout/issues",
         "workshop": "https://steamcommunity.com/sharedfiles/filedetails/?id=3854550421",
         "license": "MIT"}
MAX_BODY = 4 * 1024 * 1024


def _fmt_secs(x):
    if x < 1:
        return "不到 1 秒"
    if x < 90:
        return "%d 秒" % round(x)
    if x < 5400:
        return "%d 分钟" % round(x / 60)
    return "%.1f 小时" % (x / 3600)


def rint(v, lo, hi, label, default=None):
    if v in (None, ""):
        if default is None:
            raise ValueError("%s 不能为空" % label)
        return default
    try:
        x = int(str(v).strip())
    except ValueError:
        raise ValueError("%s 应为整数" % label)
    if not lo <= x <= hi:
        raise ValueError("%s 应在 %d–%d 之间" % (label, lo, hi))
    return x


def parse_pairs(text, game_first):
    """Seed list text -> [[map seed, game seed]]. game_first: the page's order, as in the game's own setup page;
    requests without pairs_order (saved before 0.5.0, favourites) have the map seed first."""
    I32 = 2 ** 31
    if not isinstance(text, str) or len(text) > 2_000_000:
        raise ValueError("种子列表过长")
    pairs = []
    for ln, line in enumerate(text.replace("，", ",").splitlines(), 1):
        parts = line.split("#")[0].replace(",", " ").replace("/", " ").split()
        if not parts:
            continue
        if len(parts) != 2:
            raise ValueError("第 %d 行应为“游戏种子 地图种子”" % ln)
        g, m = parts if game_first else parts[::-1]
        g = rint(g, -I32, I32 - 1, "第 %d 行游戏种子" % ln)
        m = rint(m, -I32, I32 - 1, "第 %d 行地图种子" % ln)
        # copied from a version before 0.5.0 (map seed first): the game's own pairs are map = game + 1
        if game_first and g == m + 1:
            g, m = m, g
        pairs.append([m, g])
    if not pairs or len(pairs) > 100000:
        raise ValueError("种子列表为空或超过 100000 行")
    return pairs


class App:
    """State shared by all requests: config, detection cache, engine, validator."""

    def __init__(self):
        self.home = paths.home_dir()
        self.cfg = config.load()
        self.lock = threading.RLock()
        self._env = None
        self._env_t = 0
        self._meta = None
        self._meta_key = None
        self._l10n_tried = None
        self.engine = None
        self.engine_key = None
        self.validator = validate.Validator(self.home)
        self.autocheck = autocheck.AutoCheck(self)
        self.datawatch = datawatch.DataWatch(self)      # started by main()

    # ------------------------------------------------------------ environment
    def env(self, refresh=False):
        with self.lock:
            if refresh or self._env is None or time.time() - self._env_t > 30:
                eng_default = self.cfg["paths"].get("engine_dir") or paths.default_engine_dir()
                self._env = detect.detect_all(self.cfg["paths"], eng_default, self.home)
                self._env_t = time.time()
            return self._env

    def stamp(self):
        """Changes when the data in use or its state did; the page then loads both again. Never runs a detection."""
        e = self._env
        if not e:
            return ""
        i, g = e["info"], e["fields"]["gameplay_db"]["value"]
        fp, db = i.get("map_fp") or {}, (i.get("databases") or {}).get("gameplay_db") or {}
        return hashlib.sha1(repr((g, db.get("mtime"), i.get("profile"), fp.get("state"), fp.get("id"),
                                  (i.get("last_game") or {}).get("status"), len(e.get("warnings") or []))).encode()).hexdigest()[:12]

    def p(self, field):
        return self.env()["fields"][field]["value"]

    def get_engine(self):
        runs = self.p("runs_dir")
        key = (runs, self.p("engine_dir"), self.cfg.get("engine") or "local")
        with self.lock:
            if self.engine is None or self.engine_key != key:
                self.engine = engine_mod.get_engine(runs, self.p("engine_dir"), key[2])
                self.engine_key = key
            return self.engine

    def names(self):
        """scout's Chinese name table (l10n.CACHE: <HOME>/cache/l10n_zh.json, or the development tree's
        scout/l10n_zh.json). It is built from THIS machine's game + mod text files and is not shipped, so it is
        built here on first use (a few seconds; once per gameplay DB path). Falls back to raw type names."""
        sd = os.path.join(self.p("engine_dir"), "scout")
        try:
            if sd not in sys.path:
                sys.path.insert(0, sd)
            import l10n
            # the table lists the types of ONE gameplay DB: rebuilt when the DB in use has other types
            # (fingerprint kept next to the cache), e.g. first built from base-game data, then HID
            with self.lock:
                f = self.env()["fields"]
                db = f["gameplay_db"]["value"] if f["gameplay_db"]["ok"] else None
                prof = self.profile()
                fp, side = hidmeta.fingerprint(db), l10n.CACHE + ".fp"
                if fp and prof != "hid":      # vanilla: HID's texts only fill gaps (l10n._source_files)
                    fp = prof + ":" + fp
                try:
                    with open(side, encoding="utf-8") as fh:
                        have = fh.read().strip()
                except OSError:
                    have = None
                stale = not os.path.isfile(l10n.CACHE) or (fp and have != fp)
                if db and stale and self._l10n_tried != (db, fp):
                    self._l10n_tried = (db, fp)
                    print("building the name table: %s" % l10n.CACHE, flush=True)
                    l10n.build(db=db, out=l10n.CACHE, verbose=False, hid=prof == "hid")
                    if fp:
                        with open(side, "w", encoding="utf-8") as fh:
                            fh.write(fp)
            if not os.path.isfile(l10n.CACHE):
                return None
            return l10n.Names(l10n.CACHE)
        except Exception:  # noqa: BLE001
            return None

    def profile(self):
        """Active data profile: "hid" or "vanilla" (detect.choose_profile, from the game's mod manager state)."""
        return self.env()["info"].get("profile") or "hid"

    def meta(self):
        e = self.env()
        f = e["fields"]
        prof = self.profile()
        hid = e["info"].get("hid_dir") or ""
        key = tuple(f[k]["value"] for k in ("mods_dir", "gameplay_db", "config_db", "user_dir", "engine_dir", "game_dir")) + (hid,)
        mt = tuple(os.path.getmtime(v) if v and os.path.isfile(v) else 0 for v in key)
        with self.lock:
            if self._meta is not None and self._meta_key == (key, mt, prof):
                return self._meta
            nm = self.names()
            loc = os.path.join(f["user_dir"]["value"], "Cache", "DebugLocalization.sqlite") if f["user_dir"]["value"] else None
            gdb = f["gameplay_db"]["value"] if f["gameplay_db"]["ok"] else None
            cdb = f["config_db"]["value"] if f["config_db"]["ok"] else None
            # HID-only lists (industry usages ...) stay empty without HD_ tables; in the vanilla profile the HID mod
            # folder is not read at all (its texts must not rename vanilla content)
            lists = hidmeta.lists(gdb, nm, f["mods_dir"]["value"] if prof == "hid" else "", loc, f["engine_dir"]["value"],
                                  hid if prof == "hid" else "")
            if prof == "hid":     # HID's maps + the game's Gathering Storm list (run with HID's utilities)
                allv = gamedata.map_scripts(hid, loc, f["game_dir"]["value"], cdb)
            else:
                allv = gamedata.vanilla_map_scripts(f["game_dir"]["value"], cdb, loc)
            scripts = [s for s in allv if s.get("supported", True)]
            unsupported = [{"file": s["file"], "zh": s["zh"], "reason": s["reason"]} for s in allv if not s.get("supported", True)]
            # advanced-setup map options per script, as the game's setup screen offers them (mapgen/mapopts.py)
            try:
                srcs = mapopts.load_sources(cdb, f["game_dir"]["value"], hid if prof == "hid" else "", prof)
                scripts = [dict(s, options=mapopts.options_for(s["script"], loc_db=loc, sources=srcs)) for s in scripts]
            except Exception:  # noqa: BLE001  (no options listed = defaults only, as before)
                scripts = [dict(s, options=[]) for s in scripts]
            # game modes (gamemodes.py): only the vanilla profile offers the map-affecting ones (天启, 秘密结社);
            # default = what the gameplay DB in use shows
            try:
                modes = gamemodes.catalog(prof, gdb, f["game_dir"]["value"])
            except Exception:  # noqa: BLE001
                modes = {"offered": [], "others": [], "in_db": [], "default": []}
            modes["note"] = gamemodes.NOTE_UNVERIFIED
            m = {"profile": prof, "profile_zh": detect.PROFILE_ZH[prof], "experimental": prof == "vanilla",
                 "scripts": scripts, "scripts_unsupported": unsupported, "game_modes": modes,
                 "sizes": gamedata.map_sizes(cdb, prof),
                 "leaders": gamedata.leaders(gdb, nm), "city_states": gamedata.city_states(gdb, nm),
                 "rule_ui": filterspec.ui_catalog(), "templates": filterspec.templates(prof),
                 "default_rules": filterspec.default_rules(),
                 "default_key_city_states": [], "cpu_count": os.cpu_count() or 2,
                 "lists": lists, "builtin_presets": filterspec.builtin_presets(),
                 "fingerprint": hidmeta.fingerprint(gdb)}
            self._meta, self._meta_key = m, (key, mt, prof)
            return m

    def require_profile_data(self):
        """Refuse to generate when the gameplay DB in use does not belong to the active profile: base-game data
        (the game rewrites its cache DB at the main menu) or the other mod set would make maps that silently differ
        from the game. A manually set DB path is trusted."""
        e = self.env()
        g = e["fields"]["gameplay_db"]
        if g["source"] == "manual" or not g["ok"]:
            return
        prof = self.profile()
        kind = detect.classify_db(g["value"])
        if kind == prof:
            return
        if prof == "hid":
            raise ValueError("游戏当前的缓存数据库不含和而不同（游戏停在主菜单，或最近一局没有启用和而不同），刷图器也还没有保存过"
                             "和而不同数据，现在生成的图会和游戏里不一样。请启用和而不同开一局（到第一回合即可），"
                             "再回到“设置 → 环境检测”点“重新检测”。")
        raise ValueError("原版模式（没有启用和而不同）需要一局原版风云变幻的游戏数据，但游戏当前的缓存数据库不是（游戏停在主菜单，"
                         "或最近一局启用了和而不同），刷图器也还没有保存过原版数据。请在游戏里不启用和而不同（用现在的模组组合），"
                         "选“风云变幻”规则开一局（到第一回合即可），再回到“设置 → 环境检测”点“重新检测”。")

    require_hid_data = require_profile_data      # old name

    def require_game_build(self):
        """Refuse to generate when every map would fail: the game's GameCore DLL is not the build the engine was made
        for, or it is missing (detect.gamecore_build, the file-based form of the engine's own build check)."""
        i = self.env()["info"]
        b = i.get("game_build") or {}
        if detect.build_blocks_run(b):
            raise ValueError(detect.build_message(b, i.get("game_version"), i.get("platform")))

    def last_request_key(self):
        """Config key of the last submitted request form, one per profile (the two profiles have different map
        scripts, leaders and city states): "last_request" (hid, the old key) / "last_request_vanilla"."""
        return "last_request" if self.profile() == "hid" else "last_request_vanilla"

    def validation_dbs(self, capture_name):
        """(gameplay_db, config_db) for re-generating a capture: data of the capture's own profile (HID in the
        capture's enabled-mod list -> hid, else vanilla), i.e. the DB in use when it serves that profile, else the
        newest kept copy of that profile. Raises ValueError when there is none."""
        kind = "hid"
        try:
            d = os.path.join(self.p("captures_dir"), capture_name)
            if validate.NAME_RX.match(capture_name or "") and os.path.isfile(os.path.join(d, "capture.json")):
                with open(os.path.join(d, "capture.json"), encoding="utf-8") as fh:
                    cap = json.load(fh)
                ids = " ".join(str(m) for c in ("gameplay", "ui") for k in ("enabled_mods", "mods")
                               for m in ((cap.get(c) or {}).get(k) or []))
                if ids and detect.HID_GUID not in ids.lower():
                    kind = "vanilla"
        except (OSError, ValueError):
            pass
        f = self.env()["fields"]
        g, c = f["gameplay_db"], f["config_db"]
        if g["ok"] and detect.classify_db(g["value"]) == kind:
            return g["value"], c["value"]
        s = detect.saved_dbs(self.home, kind)
        if s:
            return s["gameplay_db"], s["config_db"]
        if g["ok"] and g["source"] == "manual":     # a manually set DB of another kind: last resort, as before
            return g["value"], c["value"]
        raise ValueError("这份采集是%s的一局，但现在没有%s的游戏数据：请用和采集时相同的模组组合开一局（到第一回合即可），"
                         "再回到“设置 → 环境检测”点“重新检测”。" % ((detect.PROFILE_ZH[kind],) * 2))

    def valid_lists(self):
        """{source: set of keys} of the meta lists (None when this DB has no such data) for rule validation."""
        out = {}
        for k, v in self.meta()["lists"].items():
            if isinstance(v, list):
                out[k] = {e["key"] for e in v} or None
        return out

    def list_names(self):
        out = {k: {e["key"]: e["zh"] for e in v} for k, v in self.meta()["lists"].items() if isinstance(v, list)}
        out.setdefault("city_states", {}).update({c["civ"]: c["zh"] for c in self.meta()["city_states"]})
        return out

    def cs_valid(self):
        return {c["civ"] for c in self.meta()["city_states"]} or None

    def build_filter(self, form):
        return filterspec.build_spec(form or {}, self.cs_valid(), self.valid_lists())

    def upgrade_request(self, req):
        """Stored request (preset / last request) with its filter converted to the version-2 rule form."""
        if not isinstance(req, dict):
            return req
        r = dict(req)
        r["filter"] = filterspec.upgrade_form(req.get("filter"), self.valid_lists())
        return r

    def check_rules(self, req):
        """Validation + sentences + feasibility hints of a request's rule list (the request page calls this on
        every edit). Never raises for invalid rules: returns {"error"}."""
        req = req if isinstance(req, dict) else {}
        lists = self.meta()["lists"]
        sizes = {x["type"]: x for x in self.meta()["sizes"]}
        size = req.get("size") if req.get("size") in sizes else "MAPSIZE_HUGE"

        def num(v, d):
            try:
                return int(v)
            except (TypeError, ValueError):
                return d
        majors = num(req.get("majors"), (sizes.get(size) or {}).get("majors"))
        css = num(req.get("city_states"), (sizes.get(size) or {}).get("city_states"))
        # excluded city states and leaders of the other civilizations: checked even while a rule is invalid
        setup, excluded, ai = {"problem": "", "note": ""}, [], []
        try:
            excluded, ai = self.player_setup(req, majors)
            pools = playersetup.clean_pools(req.get("leader_pools"), req.get("human"), ai)
            setup["note"] = "；".join(t for t in [self.few_city_states(excluded, css)] +
                                     self.few_leaders(req.get("human"), ai, pools) if t)
        except ValueError as e:
            setup["problem"] = str(e)
        try:
            spec = self.build_filter(req.get("filter"))
            if not setup["problem"]:
                self.check_excluded_keys(excluded, spec["key_city_states"])
        except (filterspec.SpecError, ValueError) as e:
            return {"ok": False, "error": str(e), "setup": setup}
        ctx = filterspec.hint_context(lists, size, majors, css, spec["key_city_states"], excluded)
        import filters
        return {"ok": True, "setup": setup, "rules": spec["rules"], "texts": filterspec.rule_texts(spec, self.list_names()),
                "hints": filterspec.hints(spec, ctx), "early": filters.early_rules(spec),
                "key_cs": self.key_cs_info(spec["key_city_states"], ctx["majors"],
                                           playersetup.n_fixed(req.get("human"), ai), ctx["city_states"], excluded)}

    def player_setup(self, req, majors):
        """Excluded city states and leaders of the other civilizations of a request -> (sorted list, list by slot);
        ([], []) when unused. ValueError (Chinese): unknown names, a slot the game does not have, a leader or
        civilization used twice."""
        excluded = playersetup.clean_excluded(req.get("exclude_city_states"))
        ai = playersetup.clean_ai_leaders(req.get("ai_leaders"))
        if excluded:
            known = {c["civ"] for c in self.meta()["city_states"]}
            bad = [c for c in excluded if c not in known]
            if bad:
                raise ValueError("要排除的城邦不在当前的游戏数据里：%s" % "、".join(bad[:6]))
        if ai:
            ld = {l["leader"]: l for l in self.meta()["leaders"]}
            bad = ["%d 号位 %s" % (k + 2, l) for k, l in enumerate(ai) if l and l not in ld and l not in playersetup.POOLS]
            if bad:
                raise ValueError("其他文明的领袖不在当前的游戏数据里：%s" % "、".join(bad[:6]))
            playersetup.majors(None, ai, majors or 2)
            dup = playersetup.conflicts(req.get("human"), ai,
                                        {l: (e["leader_group"], e["civ_group"]) for l, e in ld.items()},
                                        lambda l: "%s（%s）" % (ld[l]["leader_zh"], ld[l]["civ_zh"]) if l in ld else l)
            if dup:
                raise ValueError("；".join(dup) + "。游戏默认不允许重复的领袖和文明")
        return excluded, ai

    def check_excluded_keys(self, excluded, keys):
        both = [k for k in keys or [] if k in set(excluded)]
        if both:
            zh = self.list_names()["city_states"]
            raise ValueError("%s既是关键城邦又被排除，请去掉其中一处" % "、".join(zh.get(k, k) for k in both))

    def few_city_states(self, excluded, city_states):
        """Fewer city states left than asked for: allowed, as in the game (its setup screen warns, then creates only
        those left)."""
        left = len(self.meta()["city_states"]) - len(excluded)
        if not excluded or city_states is None or left >= city_states:
            return ""
        return "排除后只剩 %d 个城邦，不够 %d 个：每局只会有这 %d 个（游戏里也是这样）" % (left, city_states, left) if left else \
            "所有城邦都排除了：每局都没有城邦（游戏里也是这样）"

    def few_leaders(self, human, ai, pools):
        """Leader pools with fewer free leaders than slots that use them: allowed, as in the game. -> [text]"""
        out, slots = [], [human] + list(ai or [])
        group = {l["leader"]: l["leader_group"] for l in self.meta()["leaders"]}
        taken = {group.get(l) for l in slots if l}
        for p, removed in zip(playersetup.POOLS, pools or ()):
            n, left = slots.count(p), len({g for l, g in group.items() if l not in set(removed)} - taken)
            if n and removed and left < n:
                zh = playersetup.POOL_ZH[p]
                out.append("“%s”里没有可用的领袖，用它的位置会从全部领袖里抽（游戏里也是这样）" % zh if not left else
                           "“%s”里可用的领袖只有 %d 位，不够 %d 个位置：抽完后从全部领袖里抽（游戏里也是这样）" % (zh, left, n))
        return out

    def players_text(self, setup):
        """One line about the excluded city states, the leaders of the other civilizations and the leader pools; ""
        when unused."""
        ex, ai, pools = (setup.get(k) for k in ("exclude_city_states", "ai_leaders", "leader_pools"))
        if not ex and not ai and not pools:
            return ""
        zh = self.list_names()["city_states"]
        ld = {l["leader"]: "%s（%s）" % (l["leader_zh"], l["civ_zh"]) for l in self.meta()["leaders"]}
        return playersetup.text(ex, ai, lambda c: zh.get(c, c), lambda l: ld.get(l, l), pools=pools,
                                human=setup.get("human"), leaders=list(ld))

    def key_filter(self, keys, majors, fixed, city_states, excluded=()):
        """keycs.KeyFilter of a request: this DB's city states (membership and counts only; the engines draw in
        the DB's own order). fixed: number of civilizations with a chosen leader, the own one included."""
        kc = engine_mod.keycs_module()
        return kc.KeyFilter(keys, [c["civ"] for c in self.meta()["city_states"]], majors, fixed, city_states,
                            excluded=excluded)

    def key_cs_info(self, keys, majors, fixed, city_states, excluded=()):
        """Hit rate / scan estimate of the key city states for the request page (None without keys):
        {"k", "take", "pool", "p", "attempts", "seconds", "problems": [refusals], "warn": text or None}."""
        if not keys:
            return None
        kc = engine_mod.keycs_module()
        kf = self.key_filter(keys, majors, fixed, city_states, excluded)
        out = kf.estimate()
        out["problems"] = kf.problems(self.list_names()["city_states"].get)
        out["warn"] = None
        if not out["problems"] and out["seconds"] is not None and out["seconds"] > kc.WARN_SECONDS:
            out["warn"] = "关键城邦较多：每张图平均要检查约 %s 个种子（约 %s），批次会明显变慢" % (
                kc.fmt_count(out["attempts"]), _fmt_secs(out["seconds"]))
        return out

    def run_dir(self, run_id):
        if not engine_mod.RUN_ID_RX.match(run_id or ""):
            raise ValueError("无效的批次编号")
        d = os.path.join(self.p("runs_dir"), run_id)
        if not os.path.isdir(d):
            raise ValueError("批次不存在")
        return d

    def raw_rows(self, run_id):
        """(run.json, raw result rows incl. probes) of a run of either engine."""
        d = self.run_dir(run_id)
        meta = engine_mod._read_json(os.path.join(d, "run.json")) or {}
        if meta.get("engine") == "roll":
            rows = []
            for x in engine_mod._read_jsonl(os.path.join(d, "results.jsonl")):
                try:
                    x["tag"] = engine_mod.tag_of(int(x["map_seed"]), int(x["game_seed"]))
                except (KeyError, TypeError, ValueError):
                    continue
                rows.append(x)
        else:
            rows = engine_mod._read_jsonl(os.path.join(d, "rows.jsonl"))
        return meta, engine_mod.latest_per_tag(rows)

    def trial(self, req, run_ids=None, max_maps=50000):
        """试算: evaluate the request's rules on the stored probes of earlier runs (same script + size unless run
        ids are given) without regenerating anything."""
        import filters
        spec = self.build_filter((req or {}).get("filter"))
        keys = set(spec["key_city_states"])
        eng = self.get_engine()
        runs = eng.list_runs()
        if run_ids:
            if not isinstance(run_ids, list) or len(run_ids) > 500:
                raise ValueError("批次列表格式错误")
            want = set(map(str, run_ids))
            runs = [r for r in runs if r["id"] in want]
        else:
            # same script, size and advanced-setup options (non-default ones; {} = defaults, also every older run)
            try:
                want = mapopts.validate(req.get("map_options"), self.script_options(req.get("script")))
            except mapopts.OptionError:
                want = {}
            try:
                want_modes = gamemodes.parse(req.get("game_modes")) if self.profile() == "vanilla" else []
            except gamemodes.ModeError:
                want_modes = []
            runs = [r for r in runs if r.get("script") == req.get("script") and r.get("size") == req.get("size")
                    and (r.get("map_options") or {}) == want and list(r.get("game_modes") or []) == want_modes]
        results, used, no_probe, bad, old_river = [], [], 0, 0, 0
        for r in runs:
            try:
                _meta, rows = self.raw_rows(r["id"])
            except ValueError:
                continue
            n0 = len(results)
            for x in rows:
                if x.get("status") not in ("pass", "fail"):
                    continue
                pr = x.get("probe")
                if not pr:
                    no_probe += 1
                    continue
                if len(results) >= max_maps:
                    break
                try:
                    world = filters.decode_probe(pr)
                    if not filters.river_data_ok(world, spec):
                        old_river += 1
                        continue
                    ev = filters.evaluate_world(world, spec, keys, names=lambda t: t)
                except Exception:  # noqa: BLE001  (a damaged row must not stop the trial)
                    bad += 1
                    continue
                results.append({"run": r["id"], "tag": x.get("tag"), "map_seed": x.get("map_seed"),
                                "game_seed": x.get("game_seed"), "pass": ev["pass"], "score": ev["score"],
                                "rules": ev["rules"], "fails": ev["fails"][:3], "status": "pass" if ev["pass"] else "fail",
                                "civ_zh": x.get("civ_zh")})
            if len(results) > n0:
                used.append({"id": r["id"], "created": r.get("created"), "maps": len(results) - n0,
                             "script_zh": r.get("script_zh"), "size_zh": r.get("size_zh")})
        st = filters.rule_stats(spec["rules"], results)
        top = sorted((x for x in results if x["pass"]), key=lambda x: -(x["score"] or 0))[:50]
        for x in top:
            x.pop("rules", None)
        return {"maps": len(results), "runs": used, "no_probe": no_probe, "damaged": bad, "old_river": old_river, "stats": st,
                "texts": filterspec.rule_texts(spec, self.list_names()), "rules": spec["rules"], "top": top,
                "limited": len(results) >= max_maps}

    def run_rule_stats(self, run_id, rows, meta=None):
        """Per-rule statistics of a run's rows (for the results page)."""
        import filters
        if meta is None:
            meta = engine_mod._read_json(os.path.join(self.run_dir(run_id), "run.json")) or {}
        filt = (meta.get("spec") or {}).get("filter") or {}
        try:
            spec = filters.upgrade(filt)
        except (filters.RuleError, ValueError):
            return None
        st = filters.rule_stats(spec["rules"], rows)
        if not st["n"]:
            return None
        return {"stats": st, "texts": filterspec.rule_texts(spec, self.list_names()), "rules": spec["rules"]}

    def diagnostics(self, run_id):
        """复制诊断信息 text of one run (diag.run_report; no Windows user name in paths)."""
        eng = self.get_engine()
        out = eng.poll(run_id, 0)
        own = eng.engine_for(run_id)
        d = self.run_dir(run_id)
        meta = engine_mod._read_json(os.path.join(d, "run.json")) or {}
        failure = (out.get("run") or {}).get("failure")
        try:
            env = self.env()
        except Exception as e:  # noqa: BLE001  (the report must still come out)
            env = {"warnings": ["环境检测出错：%s: %s" % (type(e).__name__, e)]}
        return diag.run_report(VERSION, own.name, out, meta, env, failure=failure, log_text=own.log_text(d))

    def save_cfg(self):
        config.save(self.cfg)
        self.env(refresh=True)

    # ------------------------------------------------------------ run request -> engine spec
    def build_run_spec(self, req):
        if not isinstance(req, dict):
            raise ValueError("请求格式错误")
        env, meta = self.env(), self.meta()
        f = env["fields"]
        for k in ("engine_dir", "python_exe", "mods_dir"):
            if not f[k]["ok"]:
                raise ValueError("环境未就绪：%s" % f[k]["label"])
        self.require_profile_data()
        scripts = {s["script"]: s for s in meta["scripts"]}
        script = req.get("script")
        if script not in scripts:
            raise ValueError("请选择地图脚本" if not script else
                             "当前%s模式没有地图脚本 %s（切换过模组组合？请重新选择地图脚本）" % (meta["profile_zh"], script))
        sizes = {s["type"]: s for s in meta["sizes"]}
        size = req.get("size")
        if size not in sizes:
            raise ValueError("请选择地图尺寸")


        try:
            map_options = mapopts.validate(req.get("map_options"), scripts[script].get("options") or [])
        except mapopts.OptionError as e:
            raise ValueError(str(e))
        game_modes = self.validate_game_modes(req.get("game_modes"))
        majors = rint(req.get("majors"), 2, 24, "文明数", sizes[size]["majors"])
        css = rint(req.get("city_states"), 0, 40, "城邦数", sizes[size]["city_states"])
        leaders = {l["leader"]: l for l in meta["leaders"]}
        human = req.get("human") or None
        if human is not None and human not in leaders and human not in playersetup.POOLS:
            raise ValueError("未知领袖 %s" % human)
        excluded, ai_leaders = self.player_setup(req, majors)
        leader_pools = playersetup.clean_pools(req.get("leader_pools"), human, ai_leaders)
        sd = req.get("seeds") or {}
        mode = sd.get("mode")
        I32 = 2 ** 31
        if mode == "random":
            seeds = {"mode": mode, "count": rint(sd.get("count"), 1, 100000, "张数")}
        elif mode == "fixed_map":
            seeds = {"mode": mode, "map_seed": rint(sd.get("map_seed"), -I32, I32 - 1, "地图种子"),
                     "count": rint(sd.get("count"), 1, 100000, "张数")}
        elif mode == "list":
            pairs = parse_pairs(sd.get("pairs_text") or "", sd.get("pairs_order") == "game_map")
            seeds = {"mode": mode, "pairs": pairs}
        else:
            raise ValueError("请选择种子方式")
        workers = rint(req.get("workers"), 1, max(1, (os.cpu_count() or 2)), "并行数", self.cfg.get("workers") or 1)
        list_names = self.list_names()
        filt = self.build_filter(req.get("filter"))
        filt["player"] = 0
        # key city states: every map of the run contains all of them (seeds lacking one are not generated)
        keys = filt.get("key_city_states") or []
        if keys:
            self.check_excluded_keys(excluded, keys)
            bad = self.key_filter(keys, majors, playersetup.n_fixed(human, ai_leaders), css, excluded).problems(list_names["city_states"].get)
            if bad:
                raise ValueError("；".join(bad))
        # mod adaptations: the enabled-mod list goes with every mode: besides choosing the scripts in "auto" it tells postpass.py
        # whether HID's Maps/Utility files are in the VFS of the scripts it runs (not in the vanilla profile)
        mod_list = env["info"].get("enabled_mod_ids")
        post = self.post_mods_setting(env)
        prof = meta["profile"]
        sp = {"profile": prof, "experimental": prof == "vanilla",
              "script": script, "script_zh": scripts[script]["zh"], "size": size, "size_zh": sizes[size]["zh"],
              "majors": majors, "city_states": css, "human": human,
              # non-default advanced-setup options only ({} = the game's defaults); shown with the run, its
              # reports and favourites, to be set the same in the game; compared with the real GameCore offline
              "map_options": map_options,
              "map_options_text": mapopts.describe(map_options, scripts[script].get("options")),
              # map-affecting game modes (vanilla only; [] = none); marked 未与实机对比 until a capture confirms them
              "game_modes": game_modes, "game_modes_text": gamemodes.describe(game_modes),
              "modes_unverified": any(not gamemodes.get(k)["verified"] for k in game_modes),
              "human_zh": ("%s（%s）" % (leaders[human]["leader_zh"], leaders[human]["civ_zh"])) if human in leaders
              else playersetup.POOL_ZH.get(human) or "随机",
              "seeds": seeds, "workers": workers, "filter": filt, "filter_text": filterspec.describe(filt, None, list_names),
              "require_keys": bool(keys),
              "key_names": {k: list_names["city_states"].get(k, k) for k in keys},
              "post_mods": post, "mod_list": mod_list,
              # map fingerprint of this batch: components, joined per map with the post-pass scripts that ran for it
              "map_fp": {k: (env["info"].get("map_fp") or {}).get(k) for k in ("profile", "maps", "post", "data", "state")},
              "ocean_start_leaders": [l["leader"] for l in meta["leaders"] if l["ocean_start"]],
              "paths": {"python": self.p("python_exe"), "engine_dir": self.p("engine_dir"),
                        "gameplay_db": self.p("gameplay_db") if f["gameplay_db"]["ok"] else None,
                        "config_db": self.p("config_db") if f["config_db"]["ok"] else None},
              "request": req}
        # only when used: a batch without them is stored exactly as before
        if excluded:
            sp["exclude_city_states"] = excluded
        if ai_leaders:
            sp["ai_leaders"] = ai_leaders
        if leader_pools:
            sp["leader_pools"] = leader_pools
        if excluded or ai_leaders or leader_pools:
            sp["players_text"] = self.players_text(sp)
        return sp


    def post_mods_setting(self, env):
        """设置 → 模组设置 as session.py's --post-mods."""
        mm = self.cfg.get("mods") or {}
        if mm.get("mode") == "custom":
            on = [m["key"] for m in env["info"].get("map_mods") or [] if m["supported"] and mm.get("custom", {}).get(m["key"])]
            return ",".join(on) if on else "none"
        return "none" if mm.get("mode") == "off" else "auto"

    def stale_confirm(self):
        """What to ask before a batch when map files are newer than the last game (mapfp.stale_notice), else None."""
        fp = self.env()["info"].get("map_fp") or {}
        if fp.get("state") == "stale":          # a game may have been started within the last seconds: look again
            fp = self.env(refresh=True)["info"].get("map_fp") or {}
        return fp.get("confirm") if fp.get("state") == "stale" else None

    def saves_dir(self):
        return gamecfg.saves_dir(self.env()["fields"]["mods_dir"]["value"])

    def game_configs(self):
        """The game's saved configurations for the import list (read-only)."""
        root = self.saves_dir()
        items, more = gamecfg.list_configs(root, self.meta())
        return {"items": items, "more": more, "found": bool(root)}

    def data_note(self):
        """Chinese half sentence on the mods missing from the game data in use, or ''."""
        r = self.env()["info"].get("last_game") or {}
        if r.get("status") != "mismatch" or not r.get("missing_n"):
            return ""
        return "这份数据来自%s的一局，缺少你启用的 %s。" % (r.get("time") or "最近", lastgame._few(r["missing"], r["missing_n"]))

    def import_config(self, body):
        """One saved configuration -> what the request page fills in. body: {"id"} of the list, or {"data"} = the
        content of a file the user picked (base64)."""
        if body.get("data") is not None:
            try:
                x = gamecfg.read(base64.b64decode(str(body["data"]), validate=True))
            except binascii.Error:
                raise ValueError("文件内容没有传完整，请重试")
        else:
            x = gamecfg.read_listed(self.saves_dir(), body.get("id"))
        # without a game's data (never played with this mod set, the game sits in the main menu) no leader or city
        # state is known: say so now instead of importing every chosen leader as "random"
        self.require_profile_data()
        env = self.env()
        out = gamecfg.to_request(x, self.meta(), self.data_note())
        user = env["fields"]["user_dir"]["value"]
        db = os.path.join(user, "Mods.sqlite") if user else ""
        out["mods"] = gamecfg.compare_mods(x, detect.enabled_mods(db), env["info"].get("map_mods"), detect.HID_GUID,
                                           env["fields"]["workshop_dir"]["value"], detect.dlc_mod_ids(db) if db else ())
        return out

    def validate_game_modes(self, value):
        """Request's game modes -> keys (registry order). Refused (Chinese): unknown keys, modes in the HD profile,
        modes whose data this machine cannot build (no DLC folder and the DB lacks the rows)."""
        try:
            keys = gamemodes.parse(value)
        except gamemodes.ModeError as e:
            raise ValueError(str(e))
        if not keys:
            return []
        f = self.env()["fields"]
        gdb = f["gameplay_db"]["value"] if f["gameplay_db"]["ok"] else None
        bad = gamemodes.problems(keys, gdb, f["game_dir"]["value"], self.profile())
        if bad:
            raise ValueError("；".join(bad))
        return keys

    # ------------------------------------------------------------ favourites
    def fav_items(self):
        return fav.load(self.home)

    def fav_view(self, it):
        """Item + share code + whether its fingerprint matches the current gameplay DB."""
        cur = self.meta().get("fingerprint")
        v = dict(it)
        v["map_fp_local"] = self.local_map_fp(it["setup"])
        diff = mapfp.compare(it.get("map_fp"), v["map_fp_local"])
        v["map_fp_match"] = None if diff is None else not (diff["scripts"] or diff["data"])
        v["map_fp_text"] = mapfp.difference_text(diff)
        v["share"] = fav.share_code(it)
        if isinstance(it.get("filter"), dict):
            try:
                v["filter_text"] = filterspec.describe(self.build_filter(it["filter"]), None, self.list_names())
            except (filterspec.SpecError, ValueError):
                v["filter_text"] = "（条件与本机玩法数据库不符，无法显示）"
        v["fp_match"] = None if not (cur and it.get("fingerprint")) else cur == it["fingerprint"]
        v["map_options_text"] = self.options_text(it["setup"])
        v["game_modes_text"] = gamemodes.describe(it["setup"].get("game_modes"))
        v["players_text"] = self.players_text(it["setup"])
        return v

    def local_map_fp(self, setup):
        """Map fingerprint this machine would give a map of this setup (None when unknown)."""
        c = self.env()["info"].get("map_fp") or {}
        pm = (setup or {}).get("post_mods") or "auto"
        keys = c.get("auto") if pm == "auto" else [] if pm == "none" else pm.split(",")
        return mapfp.combine(c, keys)

    def script_options(self, script):
        return next((s.get("options") or [] for s in self.meta()["scripts"] if s["script"] == script), [])

    def options_text(self, setup):
        mo = (setup or {}).get("map_options") or {}
        return mapopts.describe(mo, self.script_options(setup.get("script"))) if mo else ""

    def run_row(self, run_id, tag):
        """(run.json, row) of one result of a run (any engine)."""
        if not engine_mod.RUN_ID_RX.match(run_id or "") or not engine_mod.TAG_RX.match(tag or ""):
            raise ValueError("无效的批次或地图标识")
        d = os.path.join(self.p("runs_dir"), run_id)
        meta = engine_mod._read_json(os.path.join(d, "run.json"))
        if not meta:
            raise ValueError("批次不存在")
        rows = [dict(r) for r in self.get_engine().poll(run_id, 0)["rows"] if r.get("tag") == tag]
        for r in rows:
            r.pop("probe", None)
        if not rows:
            raise ValueError("批次里没有这张图")
        return meta, rows[-1]

    def check_setup(self, setup):
        """Warnings for a favourite's setup on THIS machine (unknown script / leader, unsupported mods)."""
        meta, env = self.meta(), self.env()
        w = []
        if setup["script"] not in {s["script"] for s in meta["scripts"]}:
            w.append("本机没有地图脚本 %s" % setup["script"])
        if setup.get("human") and setup["human"] not in {l["leader"] for l in meta["leaders"]} | set(playersetup.POOLS):
            w.append("本机没有领袖 %s" % setup["human"])
        try:
            self.player_setup(setup, setup["majors"])
        except ValueError as e:
            w.append(str(e))
        if setup.get("map_options") and setup["script"] in {s["script"] for s in meta["scripts"]}:
            try:
                mapopts.validate(setup["map_options"], self.script_options(setup["script"]))
            except mapopts.OptionError as e:
                w.append(str(e))
        if setup.get("game_modes"):
            f = env["fields"]
            w += gamemodes.problems(setup["game_modes"], f["gameplay_db"]["value"] if f["gameplay_db"]["ok"] else None,
                                    f["game_dir"]["value"], meta["profile"])
        pm = setup.get("post_mods") or "auto"
        if pm not in ("auto", "none"):
            ok = {m["key"] for m in env["info"].get("map_mods") or [] if m["supported"]}
            bad = [k for k in pm.split(",") if k not in ok]
            if bad:
                w.append("本机不支持模组适配 %s" % ",".join(bad))
        return w

    def fill_names(self, st):
        """Chinese names of script / size / leader from this machine's lists (share codes carry only types)."""
        m = self.meta()
        sc = {x["script"]: x["zh"] for x in m["scripts"]}
        sz = {x["type"]: x["zh"] for x in m["sizes"]}
        ld = {x["leader"]: "%s（%s）" % (x["leader_zh"], x["civ_zh"]) for x in m["leaders"]}
        ld.update(playersetup.POOL_ZH)
        st["script_zh"] = st.get("script_zh") or sc.get(st["script"], "")
        st["size_zh"] = st.get("size_zh") or sz.get(st["size"], "")
        st["human_zh"] = st.get("human_zh") or (ld.get(st["human"], st["human"]) if st.get("human") else "随机")
        st["map_options_text"] = self.options_text(st)
        st["game_modes_text"] = gamemodes.describe(st.get("game_modes"))
        st["players_text"] = self.players_text(st)

    def regenerate(self, it):
        """Start a one-map run (built-in engine) reproducing a favourite. -> run_id"""
        st = it["setup"]
        bad = self.check_setup(st)
        if bad:
            raise ValueError("无法重新生成：" + "；".join(bad))
        filt = it.get("filter") if isinstance(it.get("filter"), dict) else {}
        req = {"script": st["script"], "size": st["size"], "majors": st["majors"], "city_states": st["city_states"],
               "human": st.get("human") or "", "workers": 1, "map_options": dict(st.get("map_options") or {}),
               "game_modes": list(st.get("game_modes") or []),
               "seeds": {"mode": "list", "pairs_text": "%d %d" % (st["map_seed"], st["game_seed"])},
               "filter": filt}
        req.update({k: list(st[k]) for k in ("exclude_city_states", "ai_leaders", "leader_pools") if st.get(k)})
        try:
            spec = self.build_run_spec(req)
        except (ValueError, filterspec.SpecError):
            req["filter"] = {"key_city_states": [k for k in st.get("key_city_states") or []
                                                 if k in {c["civ"] for c in self.meta()["city_states"]}]}
            spec = self.build_run_spec(req)
        pm = st.get("post_mods") or "auto"
        if pm != "auto":
            spec["post_mods"] = pm     # mod_list stays: postpass.py still needs to know whether HID is enabled
        spec["favorite"] = it["id"]
        spec["require_keys"] = False     # the favourite's own pair, as it was (kept maps of older versions too)
        return self.get_engine().local.start_run(spec)


APP = None


class Handler(BaseHTTPRequestHandler):
    server_version = "AutoCivRoller/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter console
        if os.environ.get("AUTOCIV_ROLLER_VERBOSE"):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # ------------------------------------------------------------ helpers
    def _host_ok(self):
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _err(self, code, msg):
        self._send(code, {"error": msg})

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("请求过大")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _guard(self):
        if not self._host_ok():
            self._err(HTTPStatus.FORBIDDEN, "只接受来自本机（127.0.0.1 / localhost）的请求")
            return False
        return True

    # ------------------------------------------------------------ dispatch
    def do_GET(self):
        if not self._guard():
            return
        try:
            self._get()
        except (ValueError, engine_mod.EngineError) as e:
            self._err(400, str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._err(500, "%s: %s" % (type(e).__name__, e))

    def do_POST(self):
        if not self._guard():
            return
        origin = self.headers.get("Origin")
        port = self.server.server_address[1]
        if origin and origin.lower() not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port):
            return self._err(HTTPStatus.FORBIDDEN, "跨站请求被拒绝")
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._err(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "需要 application/json")
        try:
            body = self._body()
        except ValueError as e:
            return self._err(400, "请求体不是有效 JSON: %s" % e)
        try:
            self._post(body)
        except (ValueError, filterspec.SpecError, engine_mod.EngineError) as e:
            self._err(400, str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._err(500, "%s: %s" % (type(e).__name__, e))

    def _static(self, rel):
        rel = rel.lstrip("/") or "index.html"
        full = os.path.normpath(os.path.join(paths.STATIC_DIR, rel))
        if not paths.is_within(full, paths.STATIC_DIR) or not os.path.isfile(full):
            return self._err(404, "not found")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def _get(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        parts = [x for x in u.path.split("/") if x]
        A = APP
        if u.path in ("/", "/index.html"):
            return self._static("index.html")
        if parts[:1] == ["static"]:
            return self._static("/".join(parts[1:]))
        if u.path == "/api/env":
            e = A.env(refresh="refresh" in q)
            eng = A.get_engine()
            return self._send(200, {"env": e, "stamp": A.stamp(), "mods": A.cfg["mods"], "workers": A.cfg["workers"],
                                    "config_path": paths.config_path(), "home": A.home,
                                    "engine": {"name": eng.name, "title": eng.title, "choice": A.cfg.get("engine") or "local",
                                               "roll_status": eng.roll_status, "roll_ok": eng.roll_ok},
                                    "version": VERSION, "links": LINKS})
        if u.path == "/api/meta":
            m = dict(A.meta())
            m["presets"] = {k: A.upgrade_request(v) for k, v in (A.cfg.get("presets") or {}).items()}
            m["last_request"] = A.upgrade_request(A.cfg.get(A.last_request_key()))
            return self._send(200, m)
        if u.path == "/api/runs":
            return self._send(200, {"runs": A.get_engine().list_runs()})
        if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "diag":
            return self._send(200, {"text": A.diagnostics(parts[2])})
        if len(parts) == 3 and parts[:2] == ["api", "runs"]:
            since = max(0, int((q.get("since") or ["0"])[0] or 0))
            out = A.get_engine().poll(parts[2], 0)
            rows = out["rows"]
            out["rows"] = [{k: v for k, v in r.items() if k != "probe"} for r in rows[since:]]
            out["rule_stats"] = A.run_rule_stats(parts[2], rows)
            return self._send(200, out)
        if len(parts) == 4 and parts[0] == "report":
            # /report/<run_id>/<tag>/scout_report.html  (generated on demand)
            eng = A.get_engine()
            try:
                html = eng.render_report(parts[1], parts[2], A.p("python_exe"), A.p("engine_dir"))
            except engine_mod.EngineError as e:
                return self._send(400, "<meta charset=utf-8><p>%s</p>" % str(e).replace("<", "&lt;"),
                                  "text/html; charset=utf-8")
            with open(html, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/favorites":
            return self._send(200, {"items": [A.fav_view(i) for i in A.fav_items()],
                                    "fingerprint": A.meta().get("fingerprint"), "path": fav.path(A.home)})
        if u.path == "/api/autocheck":
            return self._send(200, dict(A.autocheck.status(), stamp=A.stamp()))
        if u.path == "/api/gamecfg":
            return self._send(200, A.game_configs())
        if u.path == "/api/captures":
            v = A.validator
            return self._send(200, {"captures": v.list(A.p("captures_dir")), "collect": v.collect_job,
                                    "captures_dir": A.p("captures_dir")})
        return self._err(404, "not found")

    def _post(self, b):
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        A = APP
        if u.path == "/api/config/paths":
            vals = b.get("paths") or {}
            if not isinstance(vals, dict):
                raise ValueError("格式错误")
            with A.lock:
                for k, v in vals.items():
                    A.cfg["paths"][k] = config.validate_path_value(k, v)
                A.save_cfg()
            return self._send(200, {"ok": True, "env": A.env()})
        if u.path == "/api/config/mods":
            keys = {m["key"] for m in A.env()["info"].get("map_mods") or [] if m["supported"]}
            with A.lock:
                A.cfg["mods"] = config.validate_mods(b, keys)
                A.save_cfg()
            return self._send(200, {"ok": True, "mods": A.cfg["mods"]})
        if u.path == "/api/config/engine":
            if b.get("engine") not in ("local", "roll"):
                raise ValueError("引擎应为 local 或 roll")
            with A.lock:
                A.cfg["engine"] = b["engine"]
                config.save(A.cfg)
            eng = A.get_engine()
            return self._send(200, {"ok": True, "engine": eng.name})
        if u.path == "/api/config/workers":
            n = int(b.get("workers") or 1)
            if not 1 <= n <= (os.cpu_count() or 2):
                raise ValueError("并行数超出范围")
            with A.lock:
                A.cfg["workers"] = n
                config.save(A.cfg)
            return self._send(200, {"ok": True})
        if u.path == "/api/config/autocheck":
            if not isinstance(b.get("on"), bool):
                raise ValueError("格式错误")
            with A.lock:
                A.cfg["auto_check"] = b["on"]
                config.save(A.cfg)
            A.autocheck.kick()
            return self._send(200, A.autocheck.status())
        if u.path == "/api/autocheck":
            A.autocheck.kick(force=b.get("force") is True)
            return self._send(200, A.autocheck.status())
        if u.path == "/api/presets":
            name = (b.get("name") or "").strip()
            if not name or len(name) > 60:
                raise ValueError("预设名称应为 1–60 个字符")
            with A.lock:
                if b.get("delete"):
                    A.cfg["presets"].pop(name, None)
                else:
                    A.build_run_spec(dict(b.get("request") or {}))   # validate before saving
                    A.cfg["presets"][name] = b.get("request")
                config.save(A.cfg)
            return self._send(200, {"ok": True, "presets": A.cfg["presets"]})
        if u.path == "/api/gamecfg":
            return self._send(200, A.import_config(b))
        if u.path == "/api/runs":
            req = b.get("request") or {}
            A.require_game_build()
            spec = A.build_run_spec(req)
            ask = A.stale_confirm()
            if ask and b.get("confirmed") is not True:      # {"confirm"} instead of {"id"}: nothing was started
                return self._send(200, {"ok": False, "confirm": ask})
            with A.lock:
                A.cfg[A.last_request_key()] = req
                config.save(A.cfg)
            run_id = A.get_engine().start_run(spec)
            A.autocheck.kick()
            return self._send(200, {"ok": True, "id": run_id})
        if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] in ("stop", "resume"):
            if parts[3] == "resume":
                A.require_game_build()
            eng = A.get_engine()
            if parts[3] == "stop":
                eng.stop(parts[2])
            else:
                eng.resume(parts[2])
            return self._send(200, {"ok": True})
        if u.path == "/api/rules/check":
            return self._send(200, A.check_rules(b.get("request")))
        if u.path == "/api/rules/code":
            spec = A.build_filter(b.get("filter"))
            return self._send(200, {"code": filterspec.rules_code(spec), "text": filterspec.describe(spec, None, A.list_names())})
        if u.path == "/api/rules/decode":
            f = filterspec.parse_rules_code(b.get("code"), A.cs_valid(), A.valid_lists())
            return self._send(200, {"filter": f, "text": filterspec.describe(f, None, A.list_names())})
        if u.path == "/api/trial":
            return self._send(200, A.trial(b.get("request") or {}, b.get("runs")))
        if u.path.startswith("/api/favorites") or u.path == "/api/share":
            return self._fav_post(u.path, b)
        if u.path == "/api/captures/collect":
            A.validator.collect(A.p("python_exe"), A.p("engine_dir"), A.p("captures_dir"))
            return self._send(200, {"ok": True})
        if len(parts) == 4 and parts[:2] == ["api", "captures"] and parts[3] == "validate":
            A.require_game_build()
            gdb, cdb = A.validation_dbs(parts[2])
            A.validator.start(parts[2], A.p("captures_dir"), A.p("python_exe"), A.p("engine_dir"),
                              dbs={"AUTOCIV_GAMEPLAY_DB": gdb, "AUTOCIV_CONFIG_DB": cdb})
            return self._send(200, {"ok": True})
        return self._err(404, "not found")


def _fav_post(self, path, b):
    A = APP
    try:
        if path == "/api/share":            # share code of a result row without saving it
            meta, row = A.run_row(b.get("run_id"), b.get("tag"))
            it = fav.item_from_run(meta, row, A.meta().get("fingerprint"),
                                   engine_mod.map_fp_of(meta, row.get("postpass"))[0] or None)
            return self._send(200, {"share": fav.share_code(it)})
        with A.lock:
            items = A.fav_items()
            by_id = {i["id"]: i for i in items}
            if path == "/api/favorites/add":
                meta, row = A.run_row(b.get("run_id"), b.get("tag"))
                it = fav.item_from_run(meta, row, A.meta().get("fingerprint"),
                                       engine_mod.map_fp_of(meta, row.get("postpass"))[0] or None)
                items, added, dup = fav.merge(items, [it])
                fav.save(A.home, items)
                k = fav.dedupe_key(it["setup"])
                cur = next(i for i in items if fav.dedupe_key(i["setup"]) == k)
                return self._send(200, {"ok": True, "added": bool(added), "item": A.fav_view(cur)})
            if path == "/api/favorites/update":
                it = by_id.get(b.get("id"))
                if not it:
                    raise fav.FavError("收藏不存在")
                if "note" in b:
                    it["note"] = fav._str(b.get("note"), 2000, "备注")
                if "tags" in b:
                    it["tags"] = fav.clean_tags(b.get("tags"))
                fav.save(A.home, items)
                return self._send(200, {"ok": True, "item": A.fav_view(it)})
            if path == "/api/favorites/delete":
                ids = b.get("ids")
                if not isinstance(ids, list):
                    raise fav.FavError("格式错误")
                items = [i for i in items if i["id"] not in set(map(str, ids))]
                fav.save(A.home, items)
                return self._send(200, {"ok": True})
            if path == "/api/favorites/export":
                ids = b.get("ids")
                sel = [i for i in items if not ids or i["id"] in set(map(str, ids))]
                return self._send(200, fav.export_doc(sel, A.meta().get("fingerprint")))
            if path in ("/api/favorites/import", "/api/favorites/import_code"):
                if path.endswith("_code"):
                    codes = [c for c in re.split(r"\s*\n\s*", str(b.get("code") or "").strip()) if c]
                    if not codes or len(codes) > 200:
                        raise fav.FavError("请粘贴分享码（每行一个，最多 200 个）")
                    new = [fav.parse_code(c) for c in codes]
                else:
                    new = fav.parse_export(b.get("data"))
                for n in new:
                    A.fill_names(n["setup"])
                items, added, dup = fav.merge(items, new)
                fav.save(A.home, items)
                cur = A.meta().get("fingerprint")
                warn = []
                for n in added:
                    diff = mapfp.compare(n.get("map_fp"), A.local_map_fp(n["setup"]))
                    if diff is not None:        # says which part differs; the DB fingerprint is for older codes
                        if mapfp.difference_text(diff):
                            warn.append("%d / %d：%s（地图指纹 %s，本机 %s）" % (
                                n["setup"]["game_seed"], n["setup"]["map_seed"], mapfp.difference_text(diff),
                                n["map_fp"], A.local_map_fp(n["setup"])))
                    elif cur and n.get("fingerprint") and n["fingerprint"] != cur:
                        warn.append("%d / %d：模组组合或游戏版本指纹不同（%s ≠ 本机 %s），重新生成的地图可能不一样" % (
                            n["setup"]["game_seed"], n["setup"]["map_seed"], n["fingerprint"], cur))
                    warn += ["%d / %d：%s" % (n["setup"]["game_seed"], n["setup"]["map_seed"], x)
                             for x in A.check_setup(n["setup"])]
                return self._send(200, {"ok": True, "added": len(added), "duplicates": dup, "warnings": warn,
                                        "ids": [n["id"] for n in added]})
            if path == "/api/favorites/open":
                it = by_id.get(b.get("id"))
                if not it:
                    raise fav.FavError("收藏不存在")
                eng = A.get_engine()
                for src in ("origin", "regen"):
                    o = it.get(src)
                    if not o:
                        continue
                    try:
                        eng.render_report(o["run_id"], o["tag"], A.p("python_exe"), A.p("engine_dir"))
                        if not (it.get("result") or {}).get("metrics"):
                            try:     # imported from a share code: fill the metrics from the regenerated map
                                meta, row = A.run_row(o["run_id"], o["tag"])
                                it["result"] = fav.item_from_run(meta, row, None)["result"]
                                fav.save(A.home, items)
                            except (ValueError, fav.FavError, engine_mod.EngineError):
                                pass
                        return self._send(200, {"url": "/report/%s/%s/scout_report.html" % (o["run_id"], o["tag"])})
                    except (engine_mod.EngineError, OSError):
                        pass
                    if src == "regen":
                        try:
                            st = eng.poll(o["run_id"], 0)["run"]["status"]
                        except engine_mod.EngineError:
                            st = None
                        if st == "running":
                            return self._send(200, {"regen_run": o["run_id"], "tag": o["tag"]})
                if b.get("dry"):
                    return self._send(200, {"need_regen": True})
                run_id = A.regenerate(it)
                it["regen"] = {"run_id": run_id, "tag": engine_mod.tag_of(it["setup"]["map_seed"], it["setup"]["game_seed"])}
                fav.save(A.home, items)
                return self._send(200, {"regen_run": run_id, "tag": it["regen"]["tag"]})
    except fav.FavError as e:
        return self._err(400, str(e))
    return self._err(404, "not found")


Handler._fav_post = _fav_post


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_server(port=0):
    global APP
    APP = App()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    return httpd


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="AutoCiv 刷图器本地网页")
    ap.add_argument("--port", type=int, default=0, help="0 = 自动选空闲端口")
    ap.add_argument("--open", action="store_true", help="启动后打开默认浏览器")
    a = ap.parse_args(argv)
    httpd = make_server(a.port)
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    print("AutoCiv 刷图器已启动：%s （关闭此窗口即退出）" % url, flush=True)
    print("状态保存在：%s" % paths.config_path(), flush=True)
    APP.datawatch.start()
    if a.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
