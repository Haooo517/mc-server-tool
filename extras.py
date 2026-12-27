"""MC 開服工具 - 進階功能：拖檔案自動處理、用連結裝模組、連線檢查、複製伺服器、Discord 通知、自動更新"""
import base64
import collections
import datetime as dt
import hashlib
import io
import ipaddress
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import backend as B
from version import UPDATE_ASSET, UPDATE_REPO, VERSION

CF_API = "https://api.curse.tools/v1/cf"      # CurseForge 資料的公開鏡像，不用金鑰
BUILTIN_IDS = {"minecraft", "java", "fabricloader", "fabric-loader", "quilt_loader"}
# 模組 id 跟 Modrinth 網址名稱不一樣的常見前置
MOD_ALIAS = {"fabric": "fabric-api", "architectury": "architectury-api", "cloth-config2": "cloth-config",
             "geckolib3": "geckolib", "fabric-language-kotlin": "fabric-language-kotlin",
             "yet_another_config_lib_v3": "yacl", "midnightlib": "midnightlib", "owo": "owo-lib",
             "puzzleslib": "puzzles-lib", "forgeconfigapiport": "forge-config-api-port", "cardinal-components": "cardinal-components-api"}


class _Quiet:
    def update(self, *a):
        pass


# ================================================================ 版本條件（fabric.mod.json 的 depends）
def _ver(s):
    m = re.match(r"^v?(\d+(?:\.\d+)*)", s.strip())
    if not m:
        return None
    t = tuple(int(x) for x in m.group(1).split("."))
    return t + (0,) * (4 - len(t)) if len(t) < 4 else t


def _match_one(ver, term):
    """單一條件，例如 >=1.21、~1.21、1.21.x；看不懂回傳 None。"""
    term = term.strip()
    if term in ("", "*"):
        return True
    m = re.match(r"^(>=|<=|>|<|=|~|\^)?\s*(.+)$", term)
    op, val = m.group(1) or "=", m.group(2)
    if re.search(r"\.[xX*]", val):
        base = re.split(r"\.[xX*]", val)[0]
        if not re.fullmatch(r"\d+(\.\d+)*", base):
            return None
        parts = tuple(int(x) for x in base.split("."))
        return ver[:len(parts)] == parts
    v = _ver(val)
    if v is None:
        return None
    n = max(len(v), len(ver))
    a, b = ver + (0,) * (n - len(ver)), v + (0,) * (n - len(v))
    if op == "~":
        return a >= b and a[:2] == b[:2]
    if op == "^":
        return a >= b and a[0] == b[0]
    return {"=": a == b, ">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}[op]


def version_ok(mc, pred):
    """mc 是否符合條件。True / False / None（看不懂，不下結論）"""
    if not re.fullmatch(r"\d+(\.\d+)+", mc or ""):
        return None        # 快照版不判斷
    ver = _ver(mc)
    preds = pred if isinstance(pred, list) else [pred]
    unknown = False
    for p in preds:        # 清單 = 任一符合
        res = [_match_one(ver, t) for t in re.sub(r"(>=|<=|>|<|=|~|\^)\s+", r"\1", str(p)).split()] or [True]
        if all(r is True for r in res):
            return True
        if any(r is None for r in res) and not any(r is False for r in res):
            unknown = True
    return None if unknown else False


def _pred_text(p):
    return "、".join(map(str, p)) if isinstance(p, list) else str(p)


# ================================================================ 讀 jar
def _loads(raw):
    return json.loads(raw.decode("utf-8-sig", "replace"), strict=False)


def _fabric_ids(zf, depth=0):
    """這個 jar（含裡面包的 jar）提供的所有模組 id。"""
    ids = set()
    names = zf.namelist()
    if "fabric.mod.json" in names:
        try:
            j = _loads(zf.read("fabric.mod.json"))
            ids.add(j.get("id"))
            pv = j.get("provides") or []
            ids.update(pv if isinstance(pv, list) else pv.keys())
        except Exception:
            pass
    if depth < 3:
        for n in names:
            if n.startswith("META-INF/jars/") and n.endswith(".jar"):
                try:
                    with zipfile.ZipFile(io.BytesIO(zf.read(n))) as inner:
                        ids |= _fabric_ids(inner, depth + 1)
                except Exception:
                    pass
    ids.discard(None)
    return ids


def read_jar(path):
    """回傳 {loader: fabric/plugin/forge/None, id, title, version, depends, env, ids}"""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "fabric.mod.json" in names:
            j = _loads(z.read("fabric.mod.json"))
            return {"loader": "fabric", "id": j.get("id"), "title": j.get("name") or j.get("id"), "version": str(j.get("version", "")),
                    "depends": j.get("depends") or {}, "env": j.get("environment", "*"), "ids": _fabric_ids(z)}
        for f in ("paper-plugin.yml", "plugin.yml"):
            if f in names:
                y = z.read(f).decode("utf-8", "replace")

                def g(k):
                    m = re.search(rf"^{k}:\s*['\"]?([^'\"\r\n#]+)", y, re.M)
                    return m.group(1).strip() if m else None
                deps = []
                m = re.search(r"^depend:\s*\[([^\]]*)\]", y, re.M)
                if m:
                    deps = [x.strip(" '\"") for x in m.group(1).split(",") if x.strip(" '\"")]
                else:
                    m = re.search(r"^depend:\s*\r?\n((?:\s*-\s*.+\r?\n?)+)", y, re.M)
                    if m:
                        deps = [x.strip(" -'\"\r") for x in m.group(1).splitlines() if x.strip(" -'\"\r")]
                return {"loader": "plugin", "id": g("name"), "title": g("name"), "version": g("version") or "",
                        "depends": deps, "api": g("api-version"), "env": "server", "ids": {g("name")}}
        if names & {"META-INF/mods.toml", "META-INF/neoforge.mods.toml", "mcmod.info"}:
            return {"loader": "forge", "id": None, "title": os.path.basename(path), "version": "", "depends": {}, "env": "*", "ids": set()}
    return {"loader": None, "id": None, "title": os.path.basename(path), "version": "", "depends": {}, "env": "*", "ids": set()}


def zip_kind(names):
    """從檔名清單判斷 zip 是什麼。"""
    low = [n.replace("\\", "/") for n in names]
    if "modrinth.index.json" in low:
        return "modpack"
    if any(re.search(r"(^|/)level\.dat$", n) for n in low):
        return "world"
    roots = [n[:-len("pack.mcmeta")] for n in low if re.search(r"(^|/)pack\.mcmeta$", n)]
    if roots:
        root = min(roots, key=len)
        if any(n.startswith(root + "data/") for n in low):
            return "datapack"
        if any(n.startswith(root + "assets/") for n in low):
            return "resourcepack"
    if any(n.endswith(".jar") for n in low):
        return "jars"
    if any(n.lower().endswith(".zip") for n in low):
        return "nested"
    return "unknown"


KIND_LABEL = {"mod": "Fabric 模組", "plugin": "插件", "world": "地圖", "datapack": "資料包", "resourcepack": "材質包", "modpack": "模組包"}


# ================================================================ 主要功能
class Extras:
    def __init__(self, cfg, servers, library, packs):
        self.cfg, self.sm, self.library, self.packs = cfg, servers, library, packs
        self.notifier = Notifier(cfg)
        servers.notify = self.notifier.event

    # ---------------------------------------------------------------- 1. 拖檔案
    def analyze(self, paths, server=None):
        """看每個檔案是什麼、會放到哪、有沒有問題。不會改動任何東西。"""
        out = []
        m = self.sm.meta(server) if server else None
        have = self._installed_ids(server) if m else set()
        batch = []
        for p in paths:
            try:
                batch += self._expand(p)
            except zipfile.BadZipFile:
                out.append({"path": p, "name": os.path.basename(p), "kind": "unknown", "problems": ["檔案壞了或沒下載完整"], "actions": []})
        infos = {}
        for p in batch:
            if p.lower().endswith(".jar") and os.path.isfile(p):
                try:
                    infos[p] = read_jar(p)
                    have |= infos[p]["ids"]
                except Exception:
                    pass
        for p in batch:
            try:
                out.append(self._analyze_one(p, server, m, have, infos.get(p)))
            except Exception as e:
                out.append({"path": p, "name": os.path.basename(p), "kind": "unknown", "problems": [f"讀不到：{e}"], "actions": []})
        return out

    def _drop_dir(self):
        d = os.path.join(B.DIRS["cache"], "drop")
        if os.path.isdir(d):         # 清掉一天前拆開的暫存檔
            for x in os.listdir(d):
                f = os.path.join(d, x)
                if time.time() - os.path.getmtime(f) > 86400:
                    shutil.rmtree(f, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
        return tempfile.mkdtemp(dir=d)

    def _expand(self, p, depth=0):
        """裝著很多 jar 或 zip 的壓縮檔，先拆開再一個一個看。"""
        if os.path.isdir(p):
            if B.find_world_root(p) or B._find_pack_root(p):
                return [p]
            inner = [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.lower().endswith((".jar", ".zip", ".mrpack"))]
            return inner or [p]
        if depth >= 2 or not p.lower().endswith(".zip"):
            return [p]
        with zipfile.ZipFile(p) as z:
            kind = zip_kind(z.namelist())
            if kind not in ("jars", "nested"):
                return [p]
            d = self._drop_dir()
            res = []
            for n in z.namelist():
                base = os.path.basename(n.replace("\\", "/"))
                if base.lower().endswith((".jar", ".zip", ".mrpack")) and not n.startswith("__MACOSX"):
                    dst = os.path.join(d, B.slug(base))
                    with z.open(n) as a, open(dst, "wb") as b:
                        shutil.copyfileobj(a, b)
                    res += self._expand(dst, depth + 1)
            return res or [p]

    def _analyze_one(self, p, server, m, have, jar):
        r = {"path": p, "name": os.path.basename(p.rstrip("\\/")), "problems": [], "notes": [], "missing": [], "actions": [], "block": False}
        A = r["actions"]
        if jar:
            kind = {"fabric": "mod", "plugin": "plugin"}.get(jar["loader"])
            r.update(kind=kind or "unknown", title=jar["title"], version=jar["version"])
            if not kind:
                r["problems"].append("這是 Forge / NeoForge 的模組，這個工具只支援 Fabric" if jar["loader"] == "forge" else "看不出這是哪種模組")
                return r
            if not m:
                r["problems"].append("要先選一台伺服器才能裝")
                return r
            stype = m["type"]
            if kind == "mod" and stype != "fabric" or kind == "plugin" and stype not in B.PLUGIN_TYPES:
                r["problems"].append(f"「{server}」是{B.TYPE_NAMES[stype]}伺服器，不能裝{KIND_LABEL[kind]}（可以到「進階」換伺服器種類）")
                return r
            A.append({"id": "addon", "label": f"裝到「{server}」"})
            if kind == "mod":
                if jar["env"] == "client":
                    r["problems"].append("這是只給玩家端用的模組，裝在伺服器上沒有用")
                    r["block"] = True
                for dep, pred in jar["depends"].items():
                    if dep == "minecraft":
                        ok = version_ok(m["mc_version"], pred)
                        if ok is False:
                            r["problems"].append(f"版本不合：它要 Minecraft {_pred_text(pred)}，這台是 {m['mc_version']}")
                            r["block"] = True
                    elif dep in ("fabricloader", "fabric-loader"):
                        if m.get("loader") and version_ok(m["loader"], pred) is False:
                            r["problems"].append(f"需要 Fabric Loader {_pred_text(pred)}，這台是 {m['loader']}")
                    elif dep == "java":
                        if version_ok(f"{m['java']}.0", pred) is False:
                            r["problems"].append(f"需要 Java {_pred_text(pred)}，這台用 Java {m['java']}")
                    elif dep not in have and dep not in BUILTIN_IDS and not dep.startswith("fabric-"):
                        r["missing"].append(dep)
                    elif dep.startswith("fabric-") and dep not in have and not ({"fabric-api", "fabric"} & have):
                        if "fabric-api" not in r["missing"]:
                            r["missing"].append("fabric-api")
                old = self._same_mod(server, jar["id"], r["name"])
            else:
                r["missing"] = [d for d in jar["depends"] if d not in have]
                api = jar.get("api")
                if api and _ver(api) and _ver(m["mc_version"]) and _ver(api)[:3] > _ver(m["mc_version"])[:3]:
                    r["problems"].append(f"它是給 {api} 以上的版本用的，這台是 {m['mc_version']}")
                old = self._same_mod(server, jar["id"], r["name"])
            if old:
                r["notes"].append(f"會換掉現有的 {old}")
            if r["missing"]:
                r["notes"].append("缺前置：" + "、".join(r["missing"]) + "（會自動從 Modrinth 找）")
            return r
        if os.path.isdir(p):
            if B.find_world_root(p):
                kind = "world"
            else:
                root = B._find_pack_root(p)
                kind = "unknown" if not root else "datapack" if os.path.isdir(os.path.join(root, "data")) else "resourcepack"
        elif p.lower().endswith((".zip", ".mrpack")):
            with zipfile.ZipFile(p) as z:
                kind = zip_kind(z.namelist())
                if kind == "world":
                    lv = min((n for n in z.namelist() if n.replace("\\", "/").endswith("level.dat")), key=len)
                    r["mc_version"] = B.level_info(z.read(lv)).get("mc_version")
                if kind == "modpack":
                    idx = json.loads(z.read("modrinth.index.json").decode("utf-8"))
                    r["title"] = idx.get("name")
                    r["mc_version"] = idx.get("dependencies", {}).get("minecraft")
                    if "fabric-loader" not in idx.get("dependencies", {}):
                        r.update(kind=kind)
                        r["problems"].append("這個模組包不是 Fabric 的，目前只支援 Fabric")
                        return r
        else:
            kind = "unknown"
        if kind in ("jars", "nested"):
            kind = "unknown"
        r["kind"] = kind
        r.setdefault("title", os.path.splitext(r["name"])[0])
        stopped = server and self.sm.status(server) == "stopped"
        if kind == "world":
            if m and stopped:
                A.append({"id": "world_replace", "label": f"換成「{server}」的地圖（原本的會先備份）"})
            elif m:
                r["notes"].append("要直接換地圖的話，先把伺服器關掉")
            A.append({"id": "world_library", "label": "放進地圖存檔庫"})
            mv = r.get("mc_version")
            if m and mv and _ver(mv) and _ver(m["mc_version"]) and _ver(mv) != _ver(m["mc_version"]):
                if _ver(mv) > _ver(m["mc_version"]):
                    r["problems"].append(f"地圖是 {mv} 的，比這台伺服器（{m['mc_version']}）新，換上去可能會壞掉")
                    A.reverse()
                else:
                    r["notes"].append(f"地圖是 {mv} 的，開服後會升級成 {m['mc_version']}，指令地圖可能會不正常")
        elif kind == "datapack":
            if m:
                A.append({"id": "datapack_server", "label": f"放進「{server}」"})
            A.append({"id": "datapack_library", "label": "放進資料包庫"})
        elif kind == "resourcepack":
            if m:
                A.append({"id": "rp_server", "label": f"設成「{server}」的材質包"})
            else:
                r["problems"].append("要先選一台伺服器")
        elif kind == "modpack":
            A.append({"id": "modpack_new", "label": "用它建立新伺服器"})
        else:
            r["problems"].append("看不出這是什麼檔案（支援模組、插件、地圖、資料包、材質包、模組包）")
        return r

    def _addon_dir(self, server):
        what = "plugins" if self.sm.meta(server)["type"] in B.PLUGIN_TYPES else "mods"
        return what, self.sm._dir_for(server, what)

    def _jars(self, server):
        _, d = self._addon_dir(server)
        out = {}
        for fn in (os.listdir(d) if os.path.isdir(d) else []):
            if fn.lower().endswith(".jar"):
                try:
                    out[fn] = read_jar(os.path.join(d, fn))
                except Exception:
                    pass
        return out

    def _installed_ids(self, server):
        ids = set()
        for j in self._jars(server).values():
            ids |= j["ids"]
        ids.discard(None)
        return ids

    def _same_mod(self, server, mid, filename):
        for fn, j in self._jars(server).items():
            if mid and j["id"] == mid and fn != filename:
                return fn
        return None

    def apply(self, job, server, items):
        """items = [{path, action}]，照使用者選的動作做。"""
        done, errors, created = [], [], None
        addons = [i for i in items if i["action"] == "addon"]
        if addons:
            what, d = self._addon_dir(server)
            os.makedirs(d, exist_ok=True)
            for it in addons:
                nm = os.path.basename(it["path"])
                try:
                    job.update(f"安裝 {nm}…")
                    j = read_jar(it["path"])
                    old = self._same_mod(server, j["id"], nm)
                    if old:
                        try:
                            self._remove_file(server, what, old)
                        except OSError:
                            raise RuntimeError(f"換不掉舊的 {old}，請先關掉伺服器再試")
                    dst = os.path.join(d, nm)
                    if os.path.abspath(dst) != os.path.abspath(it["path"]):
                        try:
                            shutil.copy(it["path"], dst)
                        except PermissionError:
                            raise RuntimeError("伺服器正在用這個檔案，請先關服再試")
                    done.append(j["title"] or nm)
                    self._clear_pending(server, nm, j["title"])
                except Exception as e:
                    errors.append(f"{nm}：{e}")
            dep = self.install_missing(job, server)
            done += [f"{x}（前置）" for x in dep["installed"]]
            errors += [f"還缺前置「{x}」，Modrinth 上找不到對應版本，要自己找" for x in dep["failed"]]
            if what == "mods":
                job.update("更新朋友安裝包…")
                try:
                    self.sm.classify_mods(server)
                except Exception:
                    pass
                self.sm.client_pack_refresh(server)
        # 先換地圖再放資料包，不然剛放的資料包會跟舊地圖一起被換掉
        for it in sorted(items, key=lambda x: x["action"] != "world_replace"):
            a, p = it["action"], it["path"]
            nm = os.path.basename(p.rstrip("\\/"))
            label = os.path.splitext(nm)[0]
            try:
                if a == "world_replace":
                    self.sm.replace_world(job, server, file_path=p)
                    done.append(f"地圖 {label}")
                elif a == "world_library":
                    if os.path.isdir(p):
                        self.library.add_from_folder(B.find_world_root(p), label, f"匯入：{nm}", job)
                    else:
                        self.library.add_from_zip(p, label, job)
                    done.append(f"地圖 {label}（存檔庫）")
                elif a in ("datapack_server", "datapack_library"):
                    job.update(f"匯入資料包 {label}…")
                    pid = self.packs.add(p)
                    if a == "datapack_server":
                        self.sm.install_packs(server, [pid])
                        if self.sm.status(server) == "running":
                            self.sm.command(server, "reload")
                    done.append(f"資料包 {label}")
                elif a == "rp_server":
                    r = B.host_resource_pack(job, p)
                    if not r.get("url"):
                        raise RuntimeError("還沒開啟 Tailscale Funnel，沒辦法產生材質包連結（到「材質包」分頁設定）")
                    self.sm.set_props(server, {"resource-pack": r["url"], "resource-pack-sha1": r["sha1"]})
                    done.append(f"材質包 {label}（重新開服後生效）")
                elif a == "modpack_new":
                    if not self.cfg.get("eula_accepted"):
                        raise RuntimeError("要先同意 Minecraft EULA（建立伺服器時會問）")
                    created = self.sm.install_mrpack(job, p, self._free_name(it.get("title") or label), eula=True)
                    done.append(f"伺服器 {created}")
            except Exception as e:
                errors.append(f"{nm}：{e}")
        return {"done": done, "errors": errors, "created": created,
                "restart": bool(addons) and bool(done) and self.sm.status(server) != "stopped"}

    def _remove_file(self, server, what, fn):
        """移除舊版檔案（丟資源回收筒），順便更新索引，不觸發安裝包重做。"""
        d = self.sm._dir_for(server, what)
        B.remove_path(os.path.join(d, fn))
        idx_p = os.path.join(d, B.MOD_INDEX)
        idx = B.read_json(idx_p)
        if idx:
            B.write_json(idx_p, {k: v for k, v in idx.items() if v.get("file") != fn})

    def _free_name(self, name):
        name = base = B.slug(name)
        i = 2
        while os.path.exists(self.sm.path(name)):
            name, i = f"{base} {i}", i + 1
        return name

    # ---- 缺少的前置模組
    def missing_deps(self, server):
        what, _ = self._addon_dir(server)
        jars = self._jars(server)
        have = set().union(*[j["ids"] for j in jars.values()]) if jars else set()
        need = {}
        for fn, j in jars.items():
            for dep in (j["depends"] if what == "mods" else list(j["depends"])):
                if dep in have or dep in BUILTIN_IDS:
                    continue
                if what == "mods" and dep.startswith("fabric-") and dep != "fabric-language-kotlin":
                    if {"fabric-api", "fabric"} & have:
                        continue
                    dep = "fabric-api"
                need.setdefault(dep, []).append(fn)
        return need

    def install_missing(self, job, server):
        """補齊缺的前置。下載後會確認 jar 裡的 id 真的是要的那個，避免裝到同名的別的東西。"""
        m = self.sm.meta(server)
        what, d = self._addon_dir(server)
        installed, failed = [], []
        for _ in range(5):               # 前置可能還有前置
            need = [x for x in self.missing_deps(server) if x not in failed]
            if not need:
                break
            for dep in need:
                job.update(f"尋找前置模組 {dep}…")
                if self._install_dep(job, server, m, what, d, dep, installed):
                    continue
                failed.append(dep)
        return {"installed": installed, "failed": failed}

    def _install_dep(self, job, server, m, what, d, dep, installed):
        cands = [MOD_ALIAS.get(dep, dep), dep, dep.replace("_", "-")]
        for c in dict.fromkeys(x.lower() for x in cands):
            try:
                proj = B.http_json(f"{B.MODRINTH}/project/{urllib.parse.quote(c)}")
                v = B.modrinth_best_version(proj["id"], m["mc_version"], B.loaders_for(m["type"]))
            except Exception:
                continue
            if not v:
                continue
            f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
            fn = os.path.basename(f["filename"])
            tmp = os.path.join(B.DIRS["cache"], "dep.jar")
            B.download(f["url"], tmp, job, f"下載 {proj.get('title')}")
            if B.sha1_file(tmp) != f["hashes"]["sha1"]:
                continue
            ids = read_jar(tmp)["ids"]
            if dep not in ids and not (dep == "fabric-api" and "fabric" in ids):
                continue
            shutil.move(tmp, os.path.join(d, fn))
            idx_p = os.path.join(d, B.MOD_INDEX)
            idx = B.read_json(idx_p) or {}
            idx[proj["id"]] = {"file": fn, "title": proj.get("title"), "version": v.get("version_number"),
                               "client_side": proj.get("client_side"), "server_side": proj.get("server_side")}
            B.write_json(idx_p, idx)
            installed.append(proj.get("title"))
            return True
        return False

    # ---- 等使用者自己下載的模組
    @staticmethod
    def _norm(s):
        return re.sub(r"[^a-z0-9]", "", (s or "").lower())

    def pending(self, server):
        return self.sm.meta(server).get("pending_mods") or []

    def _clear_pending(self, server, fn, title=None):
        m = self.sm.meta(server)
        pend = m.get("pending_mods") or []
        keep = [x for x in pend if self._norm(x.get("file")) != self._norm(fn) and self._norm(x.get("title")) != self._norm(title)]
        if len(keep) != len(pend):
            m["pending_mods"] = keep
            self.sm.save_meta(server, m)

    def dismiss_pending(self, server, url):
        m = self.sm.meta(server)
        m["pending_mods"] = [x for x in m.get("pending_mods") or [] if x["url"] != url]
        self.sm.save_meta(server, m)
        return m["pending_mods"]

    # ---------------------------------------------------------------- 2. 用連結裝
    def resolve_links(self, job, text, mc=None, kind=None):
        """看懂貼上來的網址，找出每個模組支援的版本。mc / kind 有給就用給的。"""
        urls = list(dict.fromkeys(u.rstrip(").,;，。、") for u in re.findall(r"https?://[^\s<>\"'）」]+", text or "")))
        if not urls:
            raise RuntimeError("沒有看到任何網址，請貼上 Modrinth 或 CurseForge 的連結")
        items, seen = [], set()
        for i, u in enumerate(urls[:60]):
            job.update(f"讀取連結 {i + 1}/{min(60, len(urls))}…", (i + 1) * 100 / min(60, len(urls)))
            try:
                it = self._parse_link(u)
            except Exception as e:
                it = {"url": u, "title": u, "state": "error", "reason": str(e)}
            if it is None:
                continue
            key = it.get("key") or u
            if key not in seen:
                seen.add(key)
                items.append(it)
        good = [i for i in items if i.get("files")]
        if not good:
            return {"items": [self._pub(i) for i in items], "versions": [], "mc": mc, "kind": kind}
        if not kind:
            fab = sum(any("fabric" in f["loaders"] for f in i["files"]) for i in good)
            plug = sum(any(set(f["loaders"]) & {"paper", "spigot", "bukkit", "purpur"} for f in i["files"]) for i in good)
            kind = "paper" if plug > fab else "fabric"
        loaders = set(B.loaders_for(kind))
        count = collections.Counter()
        for i in good:
            i["vers"] = {g for f in i["files"] if set(f["loaders"]) & loaders or not f["loaders"] for g in f["mc"]}
            count.update(i["vers"])
        rel = sorted((v for v in count if re.fullmatch(r"\d+(\.\d+)+", v)), key=lambda v: (count[v], _ver(v)), reverse=True)
        if not mc and rel:
            top = [v for v in rel if count[v] == count[rel[0]]]
            said = [v for v in top if re.search(rf"(?<![\d.]){re.escape(v)}(?![\d]|\.\d)", re.sub(r"https?://\S+", " ", text))]
            mc = (said or top)[0]
        for i in good:
            self._choose(i, mc, loaders)
        return {"items": [self._pub(i) for i in items], "versions": rel[:30], "mc": mc, "kind": kind,
                "counts": {v: count[v] for v in rel[:30]}, "total": len(good)}

    @staticmethod
    def _pub(i):
        return {k: v for k, v in i.items() if k not in ("files", "vers")}

    @staticmethod
    def _choose(i, mc, loaders):
        c = [f for f in i["files"] if mc in f["mc"] and (not f["loaders"] or set(f["loaders"]) & loaders)]
        if i.get("want"):
            w = [f for f in c if f["id"] == i["want"]]
            if not w:
                i["note"] = "連結指定的檔案不支援這個版本，改用符合的"
            c = w or c
        if not c:
            i.update(state="error", reason=f"沒有支援 {mc} 的版本")
            return
        f = next((x for x in c if x.get("release")), c[0])
        i["file"] = f["name"]
        if i["source"] == "CurseForge" and not i.get("auto"):
            i.update(state="manual", url=f"{i['page']}/files/{f['id']}", reason="作者不允許第三方工具下載，要自己到網站下載")
        elif not f.get("url"):
            i.update(state="manual", url=i["page"], reason="沒有直接下載的網址，要自己到網站下載")
        else:
            i.update(state="ok", dl={k: f.get(k) for k in ("url", "name", "sha1")})

    def _parse_link(self, u):
        p = urllib.parse.urlparse(u)
        host = p.netloc.lower().removeprefix("www.")
        seg = [urllib.parse.unquote(x) for x in p.path.split("/") if x]
        if host == "modrinth.com" and len(seg) >= 2 and seg[0] in ("mod", "plugin", "project", "datapack", "modpack", "resourcepack", "shader"):
            proj = B.http_json(f"{B.MODRINTH}/project/{urllib.parse.quote(seg[1])}")
            page = f"https://modrinth.com/project/{proj['slug']}"
            base = {"url": page, "page": page, "title": proj["title"], "source": "Modrinth", "key": "mr:" + proj["id"], "pid": proj["id"],
                    "client_side": proj.get("client_side"), "server_side": proj.get("server_side")}
            if proj["project_type"] not in ("mod", "plugin"):
                return {**base, "state": "error", "reason": f"這是{ {'modpack': '模組包，請用「從模組包建立」', 'resourcepack': '材質包', 'shader': '光影'}.get(proj['project_type'], '其他類型的東西') }，不是模組"}
            if proj.get("server_side") == "unsupported":
                return {**base, "state": "skip", "reason": "只給玩家端用，伺服器不用裝"}
            files = []
            want = None
            for v in B.http_json(f"{B.MODRINTH}/project/{proj['id']}/version"):
                f = next((x for x in v["files"] if x.get("primary")), v["files"][0] if v["files"] else None)
                if not f:
                    continue
                files.append({"id": v["id"], "name": os.path.basename(f["filename"]), "url": f["url"], "sha1": f["hashes"]["sha1"],
                              "mc": v["game_versions"], "loaders": v["loaders"], "release": v["version_type"] == "release"})
                if len(seg) >= 4 and seg[2] == "version" and seg[3] in (v["id"], v["version_number"]):
                    want = v["id"]
            return {**base, "files": files, "want": want}
        if host.endswith("curseforge.com") and len(seg) >= 3 and seg[0] == "minecraft":
            cls = {"mc-mods": 6, "bukkit-plugins": 5}.get(seg[1])
            page = f"https://www.curseforge.com/minecraft/{seg[1]}/{seg[2]}"
            if not cls:
                return {"url": page, "title": seg[2], "source": "CurseForge", "state": "error", "reason": "不是模組或插件的頁面"}
            base = {"url": page, "page": page, "title": seg[2], "source": "CurseForge", "key": "cf:" + seg[2]}
            try:
                res = B.http_json(f"{CF_API}/mods/search?" + urllib.parse.urlencode({"gameId": 432, "classId": cls, "slug": seg[2]}))["data"]
                mod = next(x for x in res if x.get("slug") == seg[2])
                fl = []
                for idx in range(0, 400, 50):
                    part = B.http_json(f"{CF_API}/mods/{mod['id']}/files?pageSize=50&index={idx}")["data"]
                    fl += part
                    if len(part) < 50:
                        break
                want = next((b for a, b in zip(seg, seg[1:]) if a in ("files", "download") and b.isdigit()), None)
                if want and not any(str(f["id"]) == want for f in fl):     # 檔案太多時，指定的那個可能不在清單裡
                    fl.append(B.http_json(f"{CF_API}/mods/{mod['id']}/files/{want}")["data"])
            except Exception:
                return {**base, "state": "manual", "reason": "查不到檔案資訊，要自己到網站下載"}
            files = []
            for f in fl:
                gv = f.get("gameVersions", [])
                files.append({"id": str(f["id"]), "name": os.path.basename(f["fileName"]), "url": f.get("downloadUrl"),
                              "sha1": next((h["value"] for h in f.get("hashes", []) if h.get("algo") == 1), None),
                              "mc": [g for g in gv if re.match(r"\d", g)],
                              "loaders": [g.lower() for g in gv if g.lower() in ("fabric", "forge", "neoforge", "quilt")] or (["bukkit"] if cls == 5 else []),
                              "release": f.get("releaseType") == 1})
            return {**base, "title": mod["name"], "files": files, "want": want, "auto": mod.get("allowModDistribution") is not False}
        if host == "github.com" and len(seg) >= 6 and seg[2:4] == ["releases", "download"] and seg[-1].endswith(".jar"):
            return {"url": u, "title": seg[-1], "source": "GitHub", "state": "ok", "file": seg[-1], "dl": {"url": u, "name": seg[-1], "sha1": None}}
        if host == "cdn.modrinth.com" and seg and seg[-1].endswith(".jar"):
            return {"url": u, "title": seg[-1], "source": "Modrinth", "state": "ok", "file": seg[-1], "dl": {"url": u, "name": seg[-1], "sha1": None}}
        if host == "github.com" and len(seg) >= 2:
            return {"url": f"https://github.com/{seg[0]}/{seg[1]}/releases", "title": seg[1], "source": "GitHub", "state": "manual",
                    "reason": "GitHub 專案要自己挑檔案（也可以直接貼 .jar 的下載連結）"}
        return {"url": u, "title": host + p.path[:40], "state": "error", "reason": "不認得這個網站，支援 Modrinth、CurseForge、GitHub"}

    def install_links(self, job, text, mc, kind, server=None, name=None, ram_mb=4096, eula=False):
        """server 有給就裝到那台，沒有就建立新伺服器。"""
        if server:
            m = self.sm.meta(server)
            mc, kind = m["mc_version"], m["type"]
            if kind == "vanilla":
                raise RuntimeError("原版伺服器不能裝模組或插件，請先到「進階」換伺服器種類")
        plan = self.resolve_links(job, text, mc, kind)
        if server is None:
            server = self._free_name(name or f"模組伺服器 {plan['mc']}")
            self.sm.create(job, server, plan["kind"], plan["mc"], int(ram_mb), eula=eula)
            created = True
        else:
            created = False
        what, d = self._addon_dir(server)
        os.makedirs(d, exist_ok=True)
        done, errors, manual = [], [], []
        idx_p = os.path.join(d, B.MOD_INDEX)
        for it in plan["items"]:
            if it["state"] == "manual":
                manual.append({"title": it["title"], "url": it["url"], "file": it.get("file"), "reason": it["reason"]})
                continue
            if it["state"] != "ok":
                if it["state"] == "error":
                    errors.append(f"{it['title']}：{it['reason']}")
                continue
            try:
                tmp = os.path.join(B.DIRS["cache"], "link.jar")
                B.download(it["dl"]["url"], tmp, job, f"下載 {it['title']}")
                if it["dl"].get("sha1") and B.sha1_file(tmp) != it["dl"]["sha1"]:
                    raise RuntimeError("下載不完整，請再試一次")
                j = read_jar(tmp)
                if j["loader"] != ("fabric" if what == "mods" else "plugin"):
                    raise RuntimeError(f"這個檔案不是{'Fabric 模組' if what == 'mods' else '插件'}")
                req = j["depends"].get("minecraft") if what == "mods" else None
                if req and version_ok(plan["mc"], req) is False:
                    raise RuntimeError(f"這個檔案要 Minecraft {_pred_text(req)}")
                fn = B.slug(it["dl"]["name"])
                old = self._same_mod(server, j["id"], fn)
                if old:
                    self._remove_file(server, what, old)
                shutil.move(tmp, os.path.join(d, fn))
                if it.get("pid"):
                    idx = B.read_json(idx_p) or {}
                    idx[it["pid"]] = {"file": fn, "title": it["title"], "client_side": it.get("client_side"), "server_side": it.get("server_side")}
                    B.write_json(idx_p, idx)
                done.append(it["title"])
            except Exception as e:
                errors.append(f"{it['title']}：{e}")
        dep = self.install_missing(job, server)
        done += [f"{x}（前置）" for x in dep["installed"]]
        pend_names = [self._norm(x["title"]) for x in manual]
        errors += [f"還缺前置「{x}」" for x in dep["failed"] if not any(self._norm(x) in n or n in self._norm(x) for n in pend_names)]
        if manual:
            m = self.sm.meta(server)
            old = [x for x in m.get("pending_mods") or [] if x["url"] not in {y["url"] for y in manual}]
            m["pending_mods"] = old + manual
            self.sm.save_meta(server, m)
        if what == "mods":
            try:
                self.sm.classify_mods(server)
            except Exception:
                pass
            self.sm.client_pack_refresh(server)
        return {"server": server, "created": created, "done": done, "errors": errors, "manual": manual}

    # ---------------------------------------------------------------- 3. 連線檢查
    def player_routes(self, server):
        p = self.sm.procs.get(server)
        if not p or not p.alive():
            return []
        out = []
        for n in sorted(p.players):
            c = p.conns.get(n) or {}
            r = route_of(c.get("ip"))
            e = {"name": n, "ip": c.get("ip"), "route": r, "label": ROUTE_LABEL[r], "ms": None, "via": None}
            if r == "tailscale":
                e.update(tailscale_ping(c["ip"]))
            elif r == "lan":
                e["ms"] = icmp_ms(c["ip"])
            out.append(e)
        return out

    def check_connection(self, job, server, friend=None):
        """從伺服器本機一路檢查到外面，回傳每一項 ok / warn / bad 和怎麼修。"""
        out = []

        def add(state, title, detail="", fix="", action=None):
            out.append({"state": state, "title": title, "detail": detail, "fix": fix, "action": action})
        props = B.read_props(self.sm.props_path(server))
        port = int(props.get("server-port") or 25565)
        m = self.sm.meta(server)
        job.update("檢查伺服器…")
        st = self.sm.status(server)
        local = slp("127.0.0.1", port) if st == "running" else None
        if st != "running":
            add("bad", "伺服器沒有開" if st == "stopped" else "伺服器還在啟動或關閉", "", "先按「開服」，等狀態變成執行中再檢查")
        elif not local:
            add("bad", "伺服器有開，但沒有回應", f"連接埠 {port}", "看主控台有沒有錯誤，或重新開服")
        else:
            add("ok", "伺服器正常回應", f"{local.get('version')}，{local.get('online')}/{local.get('max')} 人")
        job.update("檢查 Tailscale…")
        ts = B.tailscale_status()
        if not ts.get("installed"):
            add("info", "沒有安裝 Tailscale", "", "只用 playit 或區網的話不用裝")
        elif not ts.get("running"):
            add("bad", "Tailscale 沒有登入或沒開", "", "打開 Tailscale 並登入", "tailscale")
        else:
            ok = slp(ts["ip"], port) if local else None
            if local:
                add("ok" if ok else "bad", "Tailscale 地址" + ("可以連" if ok else "連不到伺服器"), f"{ts['ip']}{'' if port == 25565 else ':' + str(port)}",
                    "" if ok else "到「設定」確認 server-ip 是空的")
            peers = tailscale_peers()
            on = [p for p in peers if p["online"]]
            add("info", f"你的 Tailscale 看得到 {len(peers)} 台其他裝置，{len(on)} 台在線", "、".join(p["name"] for p in on[:8]),
                "用分享的朋友，要接受分享並且連過一次才會出現在這裡")
        job.update("檢查 Windows 防火牆…")
        fw = firewall_allows(port, B.java_exe(m["java"]))
        if fw is True:
            add("ok", "Windows 防火牆有放行")
        elif fw is False:
            add("bad", "Windows 防火牆可能擋住了", f"找不到放行連接埠 {port} 的規則", "按右邊的按鈕加規則，Windows 會問你要不要允許", "firewall")
        else:
            add("info", "查不到防火牆設定")
        job.update("檢查 playit…")
        ps, addr = B.playit_status(), self.cfg.get("playit_address", "")
        if not addr:
            add("info", "沒有設定 playit 地址", "", "只用 Tailscale 或區網的話不用設")
        elif not ps.get("running"):
            add("bad", "playit 沒有在執行", addr, "到「連線」頁按「啟動 playit」", "playit")
        elif local:
            job.update("從外面繞一圈測試 playit 地址…")
            h, pt = resolve_srv(addr)
            r = slp(h, pt, 8)
            if r:
                add("ok", "playit 地址從外面連得進來", f"{addr}，來回約 {r['ms']} ms")
            else:
                add("bad", "playit 地址連不進來", addr, f"到 playit 網站確認通道的本機連接埠是 {port}")
        job.update("檢查白名單和最近的失敗紀錄…")
        name = (friend or "").strip()
        if props.get("white-list") == "true":
            wl = [x.get("name", "").lower() for x in B.read_json(self.sm._pfile(server, "whitelist.json"), []) or []]
            ops = [x.get("name", "").lower() for x in B.read_json(self.sm._pfile(server, "ops.json"), []) or []]
            if name and name.lower() not in wl + ops:
                add("bad", f"{name} 不在白名單上", "", "到「玩家」分頁加白名單", "players")
            elif not name:
                add("warn", "白名單有開", f"只有名單上的 {len(wl)} 個人能進", "朋友進不來的話，先確認他在名單上")
        if name:
            ban = {x.get("name", "").lower() for x in B.read_json(self.sm._pfile(server, "banned-players.json"), []) or []}
            if name.lower() in ban:
                add("bad", f"{name} 被封鎖了", "", "到「玩家」分頁解除封鎖", "players")
        if props.get("online-mode") == "true":
            add("info", "正版驗證有開", "", "朋友如果不是正版帳號就進不來")
        need = []
        if m["type"] == "fabric":
            idx = B.read_json(os.path.join(self.sm.path(server), "mods", B.MOD_INDEX)) or {}
            nm = self.sm.needs_map(idx)
            need = [v.get("title") or v["file"] for k, v in idx.items() if nm[k] == "required"]
        add("info", f"朋友要用 Minecraft {m['mc_version']}" + ("，而且要裝模組" if need else ""), "、".join(need[:8]),
            "把「模組」分頁的朋友安裝包傳給他" if need else "")
        fails = self.recent_failures(server)
        if name:
            fails = [f for f in fails if f["name"].lower() == name.lower()]
        for f in fails[-6:][::-1]:
            add("warn", f"{f['time']}　{f['name']} 沒連成功", f"{f['label']}：{f['reason']}", f["fix"])
        if name and not fails and local:
            add("info", f"伺服器沒有收到 {name} 的連線", "", "代表他還沒連到這台電腦：確認地址沒打錯；用 Tailscale 的話，他要先接受你的分享並打開 Tailscale")
        return {"items": out, "players": self.player_routes(server)}

    def recent_failures(self, server):
        p = self.sm.procs.get(server)
        if p:
            lines = [l for _, l in list(p.lines)]
        else:
            f = os.path.join(self.sm.path(server), "logs", "latest.log")
            lines = open(f, encoding="utf-8", errors="replace").read().splitlines()[-3000:] if os.path.exists(f) else []
        return parse_failures(lines)

    # ---------------------------------------------------------------- 4. 複製伺服器
    def clone(self, job, name, new, with_world=True):
        new = B.slug(new)
        src, dst = self.sm.path(name), self.sm.path(new)
        if os.path.exists(dst):
            raise RuntimeError(f"已經有叫「{new}」的伺服器了")
        if self.sm.status(name) in ("starting", "stopping"):
            raise RuntimeError("伺服器正在啟動或關閉，等一下再試")
        job.update("讀取檔案…")
        lvl = os.path.basename(self.sm.level_dir(name))
        skip_top = {"logs", "crash-reports", "mcst-playtime.json", "debug", ".fabric"}
        if not with_world:
            skip_top |= {lvl, lvl + "_nether", lvl + "_the_end"}

        def ign(d, names):
            top = os.path.abspath(d) == os.path.abspath(src)
            return [n for n in names if n == "session.lock" or n.endswith(".tmp") or (top and n in skip_top)]
        total = max(1, B.dir_size(src))
        copied = [0]

        def cp(a, b):
            shutil.copy2(a, b)
            copied[0] += os.path.getsize(b)
            job.update("複製中…", min(99, copied[0] * 100 / total))
            return b
        flushed = self.sm._flush_if_running(name)
        try:
            shutil.copytree(src, dst, ignore=ign, copy_function=cp)
            m = B.read_json(os.path.join(dst, "mcst.json"))
            for k in ("client_pack", "last_started"):
                m.pop(k, None)          # 安裝包是原本那台的，複製品要自己產生
            m["created_at"] = B.now_str()
            m["cloned_from"] = name
            if (m.get("automation") or {}).get("start_with_tool"):
                m["automation"]["start_with_tool"] = False    # 不要兩台一起自動開
            self.sm.save_meta(new, m)
        except Exception:
            shutil.rmtree(dst, ignore_errors=True)
            raise
        finally:
            if flushed:
                try:
                    self.sm.procs[name].send("save-on")
                except Exception:
                    pass
        return new


# ================================================================ 連線工具
ROUTE_LABEL = {"tailscale": "Tailscale", "playit": "playit", "lan": "同一個網路", "self": "這台電腦", "bot": "伺服器上的假人",
               "public": "直接連線", None: "不明"}


def route_of(ip):
    if not ip:
        return None
    if ip == "local":
        return "bot"
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return None
    own = set(B.lan_ips())
    ts = getattr(route_of, "ts", None)
    if ts is None or time.time() - ts[1] > 300:
        ts = route_of.ts = (B.tailscale_status().get("ip"), time.time())
    if ip in own or ip == ts[0] or ip in ("127.0.0.1", "::1"):
        # playit 會用 127.x.x.x 連進來，但 127.0.0.1 也可能是自己
        return "self"
    if a.is_loopback:
        return "playit"
    if a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10") or a.version == 6 and a in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
        return "tailscale"
    return "lan" if a.is_private else "public"


def tailscale_ping(ip):
    try:
        t = B._ts("ping", "-c", "2", "--timeout", "3s", ip, timeout=9)
    except Exception:
        return {}
    got = re.findall(r"pong from .*? via (DERP\(([^)]+)\)|\S+) in ([\d.]+)ms", t)
    if not got:
        return {}
    g = got[-1]
    return {"ms": round(float(g[2])), "via": "中繼" if g[1] else "直連"}


def tailscale_peers():
    try:
        j = json.loads(B._ts("status", "--json"))
        return [{"name": f"朋友的裝置 {p['TailscaleIPs'][0]}" if p.get("ShareeNode") else p.get("HostName") or "?", "online": bool(p.get("Online"))}
                for p in (j.get("Peer") or {}).values() if "funnel-ingress" not in (p.get("HostName") or "")]
    except Exception:
        return []


def icmp_ms(ip):
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", "1500", ip], capture_output=True, timeout=5, creationflags=B.CREATE_NO_WINDOW)
        m = re.search(rb"[=<]\s*(\d+)\s*ms", r.stdout)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def _varint(n):
    out = b""
    n &= 0xFFFFFFFF
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def slp(host, port, timeout=4):
    """跟 Minecraft 伺服器清單一樣的查詢，確認真的連得到。失敗回傳 None。"""
    def rd(s, n):
        b = b""
        while len(b) < n:
            c = s.recv(n - len(b))
            if not c:
                raise OSError("closed")
            b += c
        return b

    def rvar(s):
        n = i = 0
        while True:
            b = rd(s, 1)[0]
            n |= (b & 0x7F) << (7 * i)
            i += 1
            if not b & 0x80:
                return n
            if i > 5:
                raise OSError("bad varint")
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            h = host.encode()
            body = b"\x00" + _varint(-1) + _varint(len(h)) + h + struct.pack(">H", port) + b"\x01"
            s.sendall(_varint(len(body)) + body + b"\x01\x00")
            rvar(s)
            rvar(s)
            n = rvar(s)
            if n > 4_000_000:
                return None
            j = json.loads(rd(s, n).decode("utf-8", "replace"))
            t = time.time()
            s.sendall(b"\x09\x01" + b"\x00" * 8)
            rvar(s)
            rd(s, 9)
            pl = j.get("players") or {}
            return {"version": (j.get("version") or {}).get("name"), "online": pl.get("online"), "max": pl.get("max"), "ms": round((time.time() - t) * 1000)}
    except Exception:
        return None


def resolve_srv(addr):
    host, _, pt = addr.strip().partition(":")
    if pt.isdigit():
        return host, int(pt)
    try:
        j = B.http_json("https://dns.google/resolve?" + urllib.parse.urlencode({"name": f"_minecraft._tcp.{host}", "type": "SRV"}), timeout=8)
        d = next(a["data"] for a in j.get("Answer", []) if a.get("type") == 33).split()
        return d[3].rstrip("."), int(d[2])
    except Exception:
        return host, 25565


def firewall_allows(port, exe):
    ps = ("$ErrorActionPreference='SilentlyContinue';"
          "$ids=@{};Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow|%{$ids[$_.InstanceID]=1};"
          f"$ok=$false;$p={int(port)};"
          "Get-NetFirewallPortFilter -Protocol TCP|?{$ids[$_.InstanceID]}|%{foreach($x in $_.LocalPort){"
          "if($x -eq \"$p\"){$ok=$true}elseif($x -match '^(\\d+)-(\\d+)$' -and $p -ge [int]$matches[1] -and $p -le [int]$matches[2]){$ok=$true}}};"
          f"if(-not $ok){{Get-NetFirewallApplicationFilter -Program '{exe.replace(chr(39), chr(39) * 2)}'|?{{$ids[$_.InstanceID]}}|%{{$ok=$true}}}};"
          "if($ids.Count -eq 0){'UNKNOWN'}elseif($ok){'YES'}else{'NO'}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=60, creationflags=B.CREATE_NO_WINDOW)
        t = r.stdout.decode("utf-8", "replace")
        return True if "YES" in t else False if "NO" in t and "UNKNOWN" not in t else None
    except Exception:
        return None


def add_firewall_rule():
    """跳出 Windows 的系統管理員確認視窗，由使用者決定要不要加。只開放私人網路。"""
    args = "advfirewall firewall add rule name=\"MC Server Tool (Minecraft)\" dir=in action=allow protocol=TCP localport=25565-25575 profile=private"
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"try{{$p=Start-Process netsh -ArgumentList '{args}' -Verb RunAs -WindowStyle Hidden -Wait -PassThru;exit $p.ExitCode}}catch{{exit 5}}"],
                       capture_output=True, timeout=180, creationflags=B.CREATE_NO_WINDOW)
    if r.returncode == 5:
        raise RuntimeError("沒有允許，所以沒有加規則")
    if r.returncode:
        raise RuntimeError("加防火牆規則失敗")
    return True


FAIL_REASONS = [
    (r"not white-?listed", "不在白名單上", "到「玩家」分頁把他加進白名單"),
    (r"You are banned|IP address is banned", "被封鎖了", "到「玩家」分頁解除封鎖"),
    (r"Outdated client|outdated_client|Outdated server|outdated_server|Incompatible client", "Minecraft 版本不一樣", "請他換成跟伺服器一樣的版本"),
    (r"Failed to verify username|unverified_username|Invalid session|Not authenticated|not_authenticated", "正版驗證沒過", "請他重開 Minecraft 啟動器登入；不是正版帳號就要關掉「正版驗證」"),
    (r"requires Fabric|registry entries|registry sync|Unknown registry|missing .*(mods?|registr)|Mismatched mod|Fabric Loader and Fabric API", "缺少模組，或模組版本不一樣", "把「模組」分頁的朋友安裝包傳給他重新匯入"),
    (r"server is full|server_full", "伺服器滿了", "到「設定」把人數上限調高"),
    (r"Timed out|ReadTimeout|Took too long", "連線逾時", "網路不穩或載入太慢，請他再試一次；用 playit 的話可以改用 Tailscale"),
    (r"authentication servers are down|authservers_down", "Mojang 驗證伺服器暫時連不上", "等一下再試"),
    (r"required resource pack|resource pack", "沒有接受材質包", "請他在伺服器清單編輯，把「伺服器資源包」改成啟用"),
    (r"Internal Exception|IOException|Connection reset", "連線中斷", "請他再試一次；一直這樣的話檢查雙方模組版本"),
]


def parse_failures(lines):
    """從紀錄找出「還沒進到遊戲就斷線」的人。"""
    out, joined = [], set()
    for l in lines:
        t = re.search(r"(\d\d:\d\d):\d\d", l)
        m = re.search(r"\]: (?:System chat: )?(\w{1,16}) joined the game", l)
        if m:
            joined.add(m.group(1))
            continue
        m = re.search(r"\]: (?:System chat: )?(\w{1,16}) left the game", l)
        if m:
            joined.discard(m.group(1))
            continue
        m = (re.search(r"Disconnecting (?:com\.mojang\.authlib\.GameProfile@\w+\[.*?name=)?(\w{1,16})[^(]*\(/?([^)]*?)\)?\)?: (.+)$", l)
             or re.search(r"\]: (?:com\.mojang\.authlib\.GameProfile@\w+\[.*?name=)?(\w{1,16})[^(\]]*\]? ?\(/?([^)]*)\) lost connection: (.+)$", l))
        if not m or m.group(1) in joined:
            continue
        nm, ip, why = m.group(1), re.sub(r":\d+$", "", m.group(2)), m.group(3).strip()
        if why in ("Disconnected", "Quitting") and not out:
            why = "Disconnected"
        lab, fix = next(((a, b) for rx, a, b in FAIL_REASONS if re.search(rx, why, re.I)), ("斷線", "這是他那邊自己斷的；如果一直發生，請他看 Minecraft 顯示的錯誤訊息，常見原因是模組沒裝齊"))
        e = {"name": nm, "ip": ip, "time": t.group(1) if t else "", "reason": why[:160], "label": lab, "fix": fix}
        if out and out[-1]["name"] == nm and out[-1]["time"] == e["time"]:
            continue       # Disconnecting 和 lost connection 會成對出現
        out.append(e)
    return out


# ================================================================ 5. Discord 通知
EVENTS = {"start": "開服完成", "join": "有人上線", "leave": "有人離線", "stop": "關服", "crash": "伺服器當機", "backup_fail": "自動備份失敗"}
EVENT_DEFAULT = {"start": True, "join": True, "leave": False, "stop": False, "crash": True, "backup_fail": True}
WEBHOOK_RE = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+")


class Notifier:
    def __init__(self, cfg):
        self.cfg = cfg
        self.q = queue.Queue(maxsize=200)
        threading.Thread(target=self._loop, daemon=True).start()

    def settings(self):
        c = self.cfg.get("discord") or {}
        ev = dict(EVENT_DEFAULT)
        ev.update({k: bool(v) for k, v in (c.get("events") or {}).items() if k in EVENTS})
        return {"url": c.get("url", ""), "events": ev, "labels": EVENTS}

    def save(self, url=None, events=None):
        c = self.settings()
        if url is not None:
            url = url.strip()
            if url and not WEBHOOK_RE.fullmatch(url):
                raise RuntimeError("這不是 Discord Webhook 網址（應該像 https://discord.com/api/webhooks/…）")
            c["url"] = url
        c["events"].update({k: bool(v) for k, v in (events or {}).items() if k in EVENTS})
        self.cfg.set("discord", {"url": c["url"], "events": c["events"]})
        return self.settings()

    def event(self, kind, server, text=""):
        s = self.settings()
        if s["url"] and s["events"].get(kind):
            try:
                self.q.put_nowait((kind, server, text))
            except queue.Full:
                pass

    @staticmethod
    def _fmt(kind, server, texts):
        n = "、".join(dict.fromkeys(texts))
        return {"start": f"🟢 **{server}** 開服了", "stop": f"⚪ **{server}** 關服了", "join": f"👋 {n} 進入 **{server}**",
                "leave": f"🚪 {n} 離開 **{server}**", "crash": f"🔴 **{server}** 當機了。{n}",
                "backup_fail": f"⚠️ **{server}** 自動備份失敗：{n}"}[kind]

    def send(self, content):
        url = self.settings()["url"]
        if not url:
            raise RuntimeError("還沒設定 Discord Webhook")
        for _ in range(3):
            req = urllib.request.Request(url, method="POST", headers={**B.UA, "Content-Type": "application/json"},
                                         data=json.dumps({"content": content[:1900], "username": "Minecraft 伺服器", "allowed_mentions": {"parse": []}}).encode())
            try:
                urllib.request.urlopen(req, timeout=15).read()
                return True
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(min(20, float(e.headers.get("Retry-After") or 2)))
                    continue
                raise RuntimeError("Webhook 已經失效，請重新建立一個" if e.code in (401, 404) else f"Discord 回應錯誤 {e.code}")
        raise RuntimeError("Discord 太忙，請稍後再試")

    def _loop(self):
        while True:
            batch = [self.q.get()]
            time.sleep(3)          # 同一時間的上線通知合併成一則
            while not self.q.empty():
                batch.append(self.q.get())
            groups = collections.OrderedDict()
            for k, s, t in batch:
                groups.setdefault((k, s), []).append(t)
            try:
                self.send("\n".join(self._fmt(k, s, ts) for (k, s), ts in groups.items()))
            except Exception:
                pass               # 通知送不出去不能影響伺服器


# ================================================================ 6. 自動更新（GitHub Releases）
def _update_api():
    return os.environ.get("MCST_UPDATE_API") or (f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest" if UPDATE_REPO else None)


def check_update():
    api = _update_api()
    if not api:
        return {"current": VERSION, "configured": False, "newer": False}
    try:
        r = B.http_json(api, timeout=15)
    except urllib.error.HTTPError as e:
        if e.code == 404:          # 還沒發布任何版本
            return {"current": VERSION, "configured": True, "newer": False, "latest": VERSION}
        raise RuntimeError(f"查不到更新（GitHub 回應 {e.code}）")
    tag = r.get("tag_name", "").lstrip("vV")
    a = next((x for x in r.get("assets", []) if x["name"] == UPDATE_ASSET), None)
    newer = bool(a and _ver(tag) and _ver(tag) > _ver(VERSION))
    return {"current": VERSION, "configured": True, "latest": tag, "newer": newer, "notes": (r.get("body") or "")[:3000], "page": r.get("html_url"),
            "asset": {"url": a["browser_download_url"], "size": a.get("size"), "digest": a.get("digest")} if a else None}


def download_update(job):
    u = check_update()
    if not u["newer"]:
        raise RuntimeError("已經是最新版了")
    dg = u["asset"].get("digest") or ""
    if not dg.startswith("sha256:"):
        raise RuntimeError("這個版本沒有附檢查碼，為了安全不自動更新，請到 GitHub 手動下載")
    d = os.path.join(B.DIRS["cache"], "update")
    os.makedirs(d, exist_ok=True)
    new = os.path.join(d, "new.exe")
    B.download(u["asset"]["url"], new, job, f"下載 {u['latest']} 版")
    job.update("檢查檔案…")
    h = hashlib.sha256()
    with open(new, "rb") as f:
        head = f.read(2)
        h.update(head)
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    if head != b"MZ" or h.hexdigest() != dg[7:].lower():
        os.remove(new)
        raise RuntimeError("下載的檔案跟官方的檢查碼不一樣，已經刪掉，沒有更新")
    return {"path": new, "version": u["latest"]}


def launch_swap(new, target, start_args=""):
    """背景小程式：等這個工具完全結束 -> 舊版改名備份 -> 換上新版 -> 打開。換失敗就把舊版開回來。"""
    q = lambda s: "'" + s.replace("'", "''") + "'"
    old = os.path.join(os.path.dirname(target), "舊版備份.exe")
    ps = (f"$n={q(new)};$t={q(target)};$o={q(old)};"
          "Get-ChildItem Env:|?{$_.Name -like '_PYI*' -or $_.Name -like '_MEI*'}|%{Remove-Item \"Env:$($_.Name)\"};$env:PYINSTALLER_RESET_ENVIRONMENT='1';"
          # 執行中的 exe 也能被改名，所以要先確認它真的關掉了；兩分鐘還沒關就放棄更新
          "for($i=0;$i -lt 240 -and (Get-Process|?{$_.Path -eq $t});$i++){Start-Sleep -Milliseconds 500};"
          "if(Get-Process|?{$_.Path -eq $t}){exit};"
          "$ok=$false;for($i=0;$i -lt 240;$i++){try{Move-Item -LiteralPath $t -Destination $o -Force -ErrorAction Stop;$ok=$true;break}catch{Start-Sleep -Milliseconds 500}};"
          "if($ok){try{Move-Item -LiteralPath $n -Destination $t -Force -ErrorAction Stop}catch{Move-Item -LiteralPath $o -Destination $t -Force}};"
          f"Start-Process -FilePath $t -WorkingDirectory (Split-Path $t){' -ArgumentList ' + q(start_args) if start_args else ''}")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
                     creationflags=B.CREATE_NO_WINDOW | (0x00000200 if os.name == "nt" else 0), close_fds=True)
