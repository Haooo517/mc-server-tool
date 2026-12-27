"""Minecraft 伺服器小工具 - 後端邏輯（下載、Java、伺服器程序、設定檔、地圖存檔庫、連線）"""
import base64
import collections
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile

from i18n import tr, tr_all

try:
    from send2trash import send2trash
except Exception:  # pragma: no cover
    send2trash = None

APP_NAME = "MC 開服工具"
UA = {"User-Agent": "Haooo517/mc-server-tool (github.com/Haooo517/mc-server-tool)"}
MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FABRIC_META = "https://meta.fabricmc.net/v2"
PAPER_FILL = "https://fill.papermc.io/v3/projects/paper"
PURPUR_API = "https://api.purpurmc.org/v2/purpur"
TYPE_NAMES = {"vanilla": "原版", "fabric": "Fabric", "paper": "Paper", "purpur": "Purpur"}
PLUGIN_TYPES = ("paper", "purpur")
ADOPTIUM = "https://api.adoptium.net/v3/binary/latest/{v}/ga/windows/x64/{img}/hotspot/normal/eclipse"
PLAYIT_GUI_URL = "https://github.com/playit-cloud/playit-agent/releases/latest/download/playit-gui-windows-x86_64-signed.exe"
TAILSCALE_EXE = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# 記住使用者選的資料夾（exe 放哪裡都沒關係）
ROOT_POINTER = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "MCServerTool", "root.txt")


def _default_root():
    if os.environ.get("MCST_ROOT"):
        return os.environ["MCST_ROOT"]
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    up = os.path.dirname(here)
    if os.path.basename(here).lower() == "app" and os.path.exists(os.path.join(up, "data", "config.json")):
        return up                          # exe 放在 <資料夾>/app/ 裡
    beside = os.path.join(here, "MinecraftServers")
    if getattr(sys, "frozen", False) and not os.path.exists(os.path.join(beside, "data", "config.json")):
        try:                               # 第一次使用時選了別的資料夾
            saved = open(ROOT_POINTER, encoding="utf-8").read().strip()
            if saved and os.path.exists(os.path.join(saved, "data", "config.json")):
                return saved
        except OSError:
            pass
    return beside                          # 其他情況：資料放在程式旁邊的 MinecraftServers


ROOT = _default_root()
DIRS = {k: os.path.join(ROOT, k) for k in ("servers", "worlds", "datapacks", "resourcepacks", "java", "tools", "cache", "data")}
CONFIG_PATH = os.path.join(DIRS["data"], "config.json")
for _d in DIRS.values():
    os.makedirs(_d, exist_ok=True)


def set_root(path):
    """第一次使用時換資料夾（只在還沒有任何伺服器的時候用）。"""
    global ROOT, CONFIG_PATH, PLAYIT_DATA, PLAYIT_SECRET
    path = os.path.abspath(path)
    low = path.lower()
    if "onedrive" in low:
        raise RuntimeError(tr("不要放在 OneDrive 裡，同步會跟伺服器搶檔案，地圖可能會壞掉"))
    if low.startswith((os.environ.get("ProgramFiles", "c:\\program files").lower(), os.environ.get("SystemRoot", "c:\\windows").lower())):
        raise RuntimeError(tr("這個資料夾需要系統管理員權限，請換一個"))
    if os.path.isdir(path) and os.listdir(path) and not os.path.exists(os.path.join(path, "data", "config.json")):
        path = os.path.join(path, "MinecraftServers")     # 選到有東西的資料夾就在裡面開一個新的
    if os.path.normcase(path) == os.path.normcase(os.path.abspath(ROOT)):
        return ROOT
    try:
        for k in DIRS:
            os.makedirs(os.path.join(path, k), exist_ok=True)
        t = os.path.join(path, "cache", "write.test")
        open(t, "w").close()
        os.remove(t)
    except OSError:
        raise RuntimeError(tr("沒辦法在這個資料夾裡寫檔案，請換一個"))
    old_root, old = ROOT, dict(DIRS)
    ROOT = path
    for k in DIRS:
        DIRS[k] = os.path.join(path, k)
    CONFIG_PATH = os.path.join(DIRS["data"], "config.json")
    PLAYIT_DATA = os.path.join(DIRS["tools"], "playit-data")
    PLAYIT_SECRET = os.path.join(PLAYIT_DATA, "playit.toml")
    os.makedirs(os.path.dirname(ROOT_POINTER), exist_ok=True)
    with open(ROOT_POINTER, "w", encoding="utf-8") as f:
        f.write(path)
    # 原本自動建立的空資料夾順手清掉；裡面有東西的不動
    try:
        cfg = os.path.join(old["data"], "config.json")
        if not os.listdir(old["servers"]):
            os.remove(cfg)
    except OSError:
        pass
    for d in [*old.values(), old_root]:
        try:
            os.rmdir(d)
        except OSError:
            pass
    return ROOT

# ---------------------------------------------------------------- server.properties 常用欄位
PROP_FIELDS = [
    # key, 中文標籤, 型別, 選項
    ("motd", "伺服器名稱（清單上顯示的文字）", "text", None),
    ("server-port", "連接埠", "int", None),
    ("max-players", "最多玩家數", "int", None),
    ("gamemode", "預設遊戲模式", "select", ["survival", "creative", "adventure", "spectator"]),
    ("difficulty", "難度", "select", ["peaceful", "easy", "normal", "hard"]),
    ("hardcore", "極限模式", "bool", None),
    ("pvp", "玩家互相攻擊 (PVP)", "bool", None),
    ("online-mode", "正版驗證（關掉的話盜版也能進）", "bool", None),
    ("white-list", "啟用白名單", "bool", None),
    ("allow-flight", "允許飛行（裝模組常需要開）", "bool", None),
    ("spawn-protection", "重生點保護範圍（格）", "int", None),
    ("view-distance", "視野距離（區塊）", "int", None),
    ("simulation-distance", "模擬距離（區塊）", "int", None),
    ("level-seed", "世界種子（新世界才有效）", "text", None),
    ("level-type", "世界類型（新世界才有效）", "select",
     ["minecraft:normal", "minecraft:flat", "minecraft:large_biomes", "minecraft:amplified"]),
    ("generate-structures", "生成結構（村莊、神殿…）", "bool", None),
    ("allow-nether", "允許地獄", "bool", None),
    ("enable-command-block", "啟用指令方塊", "bool", None),
    ("spawn-monsters", "生成怪物", "bool", None),
]

DEFAULT_PROPS = {
    "motd": "A Minecraft Server",
    "server-port": "25565",
    "max-players": "10",
    "gamemode": "survival",
    "difficulty": "normal",
    "hardcore": "false",
    "pvp": "true",
    "online-mode": "true",
    "white-list": "false",
    "allow-flight": "true",
    "spawn-protection": "0",
    "view-distance": "10",
    "simulation-distance": "10",
    "level-seed": "",
    "level-type": "minecraft:normal",
    "generate-structures": "true",
    "allow-nether": "true",
    "enable-command-block": "true",
    "spawn-monsters": "true",
}

DEFAULT_CONFIG = {
    "default_props": DEFAULT_PROPS,
    "default_ram_mb": 4096,
    "eula_accepted": False,
    "show_snapshots": False,
    "playit_address": "",
    "connection_mode": "playit",
}


# ---------------------------------------------------------------- 小工具
def now_str():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def slug(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s).strip().strip(".")
    return s or "server"


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def http_json(url, timeout=30, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = dict(UA, **({"Content-Type": "application/json"} if data else {}))
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _nbt_str(s):
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def servers_dat(entries):
    """產生 Minecraft 的 servers.dat（多人遊戲清單），entries = [(名稱, 地址)]"""
    out = b"\x0a" + _nbt_str("")                     # root compound
    out += b"\x09" + _nbt_str("servers") + b"\x0a" + struct.pack(">i", len(entries))
    for name, ip in entries:
        out += b"\x08" + _nbt_str("name") + _nbt_str(name)
        out += b"\x08" + _nbt_str("ip") + _nbt_str(ip)
        out += b"\x01" + _nbt_str("acceptTextures") + b"\x01"   # 自動接受伺服器材質包
        out += b"\x00"
    out += b"\x00"
    return out


def download(url, dest, job=None, label=None):
    label = label or tr("下載中")
    req = urllib.request.Request(url, headers=UA)
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if job:
                pct = got * 100 / total if total else None
                job.update(f"{label} {got / 1048576:.1f} MB" + (f" / {total / 1048576:.1f} MB" if total else ""), pct)
    os.replace(tmp, dest)
    return dest


def sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_size(path):
    total = 0
    for dp, _, fs in os.walk(path):
        for fn in fs:
            try:
                total += os.path.getsize(os.path.join(dp, fn))
            except OSError:
                pass
    return total


def remove_path(path):
    """刪除時盡量丟進資源回收筒。"""
    if not os.path.exists(path):
        return
    if send2trash:
        send2trash(os.path.abspath(path))
    elif os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


# ---------------------------------------------------------------- 設定
class Config:
    def __init__(self):
        self.lock = threading.Lock()
        data = read_json(CONFIG_PATH, {}) or {}
        self.data = json.loads(json.dumps(DEFAULT_CONFIG))
        self.data.update(data)
        merged = dict(DEFAULT_PROPS)
        merged.update(self.data.get("default_props") or {})
        self.data["default_props"] = merged
        self.save()

    def get(self, k, d=None):
        return self.data.get(k, d)

    def set(self, k, v):
        with self.lock:
            self.data[k] = v
            self.save()

    def save(self):
        write_json(CONFIG_PATH, self.data)


# ---------------------------------------------------------------- 背景工作（給介面看進度）
class Job:
    def __init__(self, title):
        self.id = uuid.uuid4().hex[:8]
        self.title = title
        self.message = tr("準備中…")
        self.progress = None
        self.done = False
        self.error = None
        self.result = None

    def update(self, msg, pct=None):
        self.message = msg
        self.progress = pct

    def to_dict(self):
        return {k: getattr(self, k) for k in ("id", "title", "message", "progress", "done", "error", "result")}


class Jobs:
    def __init__(self):
        self.jobs = collections.OrderedDict()

    def start(self, title, fn, *args, **kw):
        job = Job(title)
        self.jobs[job.id] = job

        def run():
            try:
                job.result = fn(job, *args, **kw)
                job.message = tr("完成")
                job.progress = 100
            except Exception as e:  # 顯示給使用者
                job.error = str(e) or e.__class__.__name__
            finally:
                job.done = True

        threading.Thread(target=run, daemon=True).start()
        while len(self.jobs) > 30:
            self.jobs.popitem(last=False)
        return job.id

    def get(self, jid):
        j = self.jobs.get(jid)
        return j.to_dict() if j else None

    def active_count(self, exclude=None):
        return sum(1 for j in self.jobs.values() if not j.done and j is not exclude)

    def active(self):
        return [j.to_dict() for j in self.jobs.values() if not j.done]


# ---------------------------------------------------------------- 版本與 Java
class Versions:
    def __init__(self):
        self._manifest = None
        self._manifest_time = 0
        self._info = {}

    def manifest(self):
        cache = os.path.join(DIRS["cache"], "version_manifest.json")
        if self._manifest and time.time() - self._manifest_time < 1800:
            return self._manifest
        try:
            self._manifest = http_json(MANIFEST_URL)
            write_json(cache, self._manifest)
        except Exception:
            self._manifest = read_json(cache)
            if not self._manifest:
                raise RuntimeError(tr("抓不到 Minecraft 版本清單，請確認網路連線"))
        self._manifest_time = time.time()
        return self._manifest

    def list(self, snapshots=False):
        m = self.manifest()
        out = []
        for v in m["versions"]:
            if v["type"] == "release" or (snapshots and v["type"] == "snapshot"):
                out.append({"id": v["id"], "type": v["type"], "date": v["releaseTime"][:10]})
        return {"latest": m["latest"], "versions": out}

    def info(self, mc):
        if mc in self._info:
            return self._info[mc]
        cache = os.path.join(DIRS["cache"], f"version_{slug(mc)}.json")
        data = read_json(cache)
        if not data:
            entry = next((v for v in self.manifest()["versions"] if v["id"] == mc), None)
            if not entry:
                raise RuntimeError(tr("找不到版本 {0}", mc))
            data = http_json(entry["url"])
            write_json(cache, data)
        server = (data.get("downloads") or {}).get("server")
        if not server:
            raise RuntimeError(tr("{0} 沒有官方伺服器檔（太舊的版本）", mc))
        java = (data.get("javaVersion") or {}).get("majorVersion", 8)
        res = {"id": mc, "server_url": server["url"], "server_sha1": server["sha1"], "java": java}
        self._info[mc] = res
        return res

    def fabric_loader(self, mc, want=None):
        loaders = http_json(f"{FABRIC_META}/versions/loader/{mc}")
        if not loaders:
            raise RuntimeError(tr("Fabric 不支援 {0}", mc))
        stable = [l for l in loaders if l["loader"].get("stable")] or loaders
        if want:
            exact = [l for l in loaders if l["loader"]["version"] == want]
            stable = exact or stable
        installers = http_json(f"{FABRIC_META}/versions/installer")
        inst = next((i for i in installers if i.get("stable")), installers[0])
        return stable[0]["loader"]["version"], inst["version"]

    # ---- Paper / Purpur
    def _cached(self, key, fn, ttl=1800):
        c = getattr(self, "_c", None)
        if c is None:
            c = self._c = {}
        if key in c and time.time() - c[key][0] < ttl:
            return c[key][1]
        val = fn()
        c[key] = (time.time(), val)
        return val

    def paper_versions(self):
        def f():
            j = http_json(PAPER_FILL)
            out = []
            for group in (j.get("versions") or {}).values():
                out += group
            return out
        return self._cached("paper", f)

    def purpur_versions(self):
        return self._cached("purpur", lambda: http_json(PURPUR_API).get("versions", []))

    def server_supported(self, kind, mc):
        try:
            if kind == "vanilla":
                return True
            if kind == "fabric":
                return self.fabric_supported(mc)
            if kind == "paper":
                return mc in self.paper_versions()
            if kind == "purpur":
                return mc in self.purpur_versions()
        except Exception:
            return False
        return False

    def paper_build(self, mc):
        builds = http_json(f"{PAPER_FILL}/versions/{mc}/builds")
        if not builds:
            raise RuntimeError(tr("Paper 沒有 {0} 的版本", mc))
        stable = [b for b in builds if b.get("channel") == "STABLE"]
        b = (stable or builds)[0]
        d = b["downloads"]["server:default"]
        return {"url": d["url"], "sha256": (d.get("checksums") or {}).get("sha256"), "build": b["id"],
                "channel": b.get("channel", "STABLE")}

    def purpur_build(self, mc):
        info = http_json(f"{PURPUR_API}/{mc}")
        build = (info.get("builds") or {}).get("latest")
        if not build:
            raise RuntimeError(tr("Purpur 沒有 {0} 的版本", mc))
        md5 = None
        try:
            md5 = http_json(f"{PURPUR_API}/{mc}/{build}").get("md5")
        except Exception:
            pass
        return {"url": f"{PURPUR_API}/{mc}/{build}/download", "md5": md5, "build": build, "channel": "STABLE"}

    def build_info(self, kind, mc):
        """給介面顯示用：這個版本是不是實驗版。"""
        if kind == "paper":
            return self.paper_build(mc)
        if kind == "purpur":
            return self.purpur_build(mc)
        return {"channel": "STABLE"}

    def fabric_supported(self, mc):
        try:
            return bool(http_json(f"{FABRIC_META}/versions/loader/{mc}"))
        except Exception:
            return False


def java_for(major):
    """Adoptium 沒有 Java 16 的 JRE，用 17 代替（1.17 可以用 17 跑）。"""
    major = int(major)
    if major == 16:
        return 17
    return major


def java_exe(major):
    return os.path.join(DIRS["java"], str(major), "bin", "java.exe" if os.name == "nt" else "java")


def installed_javas():
    out = []
    for name in sorted(os.listdir(DIRS["java"]), key=lambda x: int(x) if x.isdigit() else 0):
        if name.isdigit() and os.path.exists(java_exe(name)):
            out.append({"major": int(name), "path": os.path.dirname(os.path.dirname(java_exe(name))),
                        "size_mb": round(dir_size(os.path.join(DIRS["java"], name)) / 1048576)})
    return out


def ensure_java(major, job=None):
    major = java_for(major)
    exe = java_exe(major)
    if os.path.exists(exe):
        return exe
    if os.name != "nt":
        raise RuntimeError(tr("只支援 Windows"))
    zpath = os.path.join(DIRS["cache"], f"java{major}.zip")
    last_err = None
    for img in ("jre", "jdk"):
        try:
            download(ADOPTIUM.format(v=major, img=img), zpath, job, tr("下載 Java {0}", major))
            break
        except Exception as e:
            last_err = e
    else:
        raise RuntimeError(tr("下載 Java {0} 失敗：{1}", major, last_err))
    if job:
        job.update(tr("解壓縮 Java {0}…", major))
    target = os.path.join(DIRS["java"], str(major))
    tmp = target + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(tmp)
    inner = [os.path.join(tmp, d) for d in os.listdir(tmp)]
    src = inner[0] if len(inner) == 1 and os.path.isdir(inner[0]) else tmp
    shutil.rmtree(target, ignore_errors=True)
    shutil.move(src, target)
    shutil.rmtree(tmp, ignore_errors=True)
    os.remove(zpath)
    if not os.path.exists(exe):
        raise RuntimeError(tr("Java 解壓後找不到 java.exe"))
    return exe


# ---------------------------------------------------------------- server.properties
def read_props(path):
    props = collections.OrderedDict()
    if not os.path.exists(path):
        return props
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.rstrip("\r\n")
            if not s or s.lstrip().startswith(("#", "!")) or "=" not in s:
                continue
            k, v = s.split("=", 1)
            props[k.strip()] = v.replace("\\:", ":").replace("\\=", "=")
    return props


def write_props(path, props):
    lines = ["#Minecraft server properties", tr("#由 {0} 寫入 {1}", tr(APP_NAME), now_str())]
    for k, v in props.items():
        v = "" if v is None else str(v)
        v = v.replace("\\", "\\\\").replace(":", "\\:").replace("=", "\\=") if k == "motd" else v.replace(":", "\\:")
        lines.append(f"{k}={v}")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- 讀 level.dat 的版本（極簡 NBT）
def _nbt_read(buf, tag):
    if tag == 1:
        return struct.unpack(">b", buf.read(1))[0]
    if tag == 2:
        return struct.unpack(">h", buf.read(2))[0]
    if tag == 3:
        return struct.unpack(">i", buf.read(4))[0]
    if tag == 4:
        return struct.unpack(">q", buf.read(8))[0]
    if tag == 5:
        return struct.unpack(">f", buf.read(4))[0]
    if tag == 6:
        return struct.unpack(">d", buf.read(8))[0]
    if tag == 7:
        n = struct.unpack(">i", buf.read(4))[0]
        buf.read(n)
        return None
    if tag == 8:
        n = struct.unpack(">H", buf.read(2))[0]
        return buf.read(n).decode("utf-8", "replace")
    if tag == 9:
        sub = buf.read(1)[0]
        n = struct.unpack(">i", buf.read(4))[0]
        return [_nbt_read(buf, sub) for _ in range(n)]
    if tag == 10:
        out = {}
        while True:
            t = buf.read(1)
            if not t or t[0] == 0:
                return out
            n = struct.unpack(">H", buf.read(2))[0]
            name = buf.read(n).decode("utf-8", "replace")
            out[name] = _nbt_read(buf, t[0])
    if tag == 11:
        n = struct.unpack(">i", buf.read(4))[0]
        buf.read(4 * n)
        return None
    if tag == 12:
        n = struct.unpack(">i", buf.read(4))[0]
        buf.read(8 * n)
        return None
    raise ValueError(f"unknown NBT tag {tag}")


def level_info(level_dat_bytes):
    try:
        raw = gzip.decompress(level_dat_bytes)
        buf = io.BytesIO(raw)
        tag = buf.read(1)[0]
        n = struct.unpack(">H", buf.read(2))[0]
        buf.read(n)
        root = _nbt_read(buf, tag)
        data = root.get("Data", {})
        ver = (data.get("Version") or {}).get("Name")
        return {"mc_version": ver, "level_name": data.get("LevelName"),
                "last_played": data.get("LastPlayed")}
    except Exception:
        return {}


def find_world_root(path):
    """在資料夾裡找出含 level.dat 的那一層（最淺的）。"""
    best = None
    for dp, dns, fns in os.walk(path):
        if "level.dat" in fns:
            depth = dp[len(path):].count(os.sep)
            if best is None or depth < best[0]:
                best = (depth, dp)
        dns[:] = [d for d in dns if d not in ("region", "data", "playerdata", "entities", "poi", "stats", "advancements")]
    return best[1] if best else None


# ---------------------------------------------------------------- 地圖存檔庫
class WorldLibrary:
    def list(self):
        out = []
        for wid in os.listdir(DIRS["worlds"]):
            info = read_json(os.path.join(DIRS["worlds"], wid, "info.json"))
            if info:
                info["id"] = wid
                icon = os.path.join(DIRS["worlds"], wid, "icon.png")
                if os.path.exists(icon):
                    with open(icon, "rb") as f:
                        info["icon"] = "data:image/png;base64," + base64.b64encode(f.read()).decode()
                out.append(info)
        out.sort(key=lambda x: x.get("saved_at", ""), reverse=True)
        return out

    def add_from_folder(self, world_dir, label, source, job=None, mc_version=None, extra=None, extra_dims=None):
        root = find_world_root(world_dir)
        if not root:
            raise RuntimeError(tr("這個資料夾裡找不到 level.dat，不像是 Minecraft 地圖"))
        try:
            with open(os.path.join(root, "level.dat"), "rb") as f:
                li = level_info(f.read())
        except PermissionError:
            raise RuntimeError(tr("沒有權限讀取這張地圖（檔案可能被別的程式鎖住，或屬於其他使用者）"))
        wid =dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        wdir = os.path.join(DIRS["worlds"], wid)
        os.makedirs(wdir)
        zpath = os.path.join(wdir, "world.zip")
        files = []
        for dp, _, fns in os.walk(root):
            for fn in fns:
                if fn == "session.lock":
                    continue
                full = os.path.join(dp, fn)
                files.append((full, os.path.relpath(full, root)))
        # 舊版 Paper 拆出去的地獄/終界：存成原版的 DIM-1 / DIM1 結構，任何伺服器都能用
        for src, dim in (extra_dims or []):
            for dp, _, fns in os.walk(src):
                for fn in fns:
                    if fn == "session.lock":
                        continue
                    full = os.path.join(dp, fn)
                    files.append((full, os.path.join(dim, os.path.relpath(full, src))))
        try:
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for i, (full, rel) in enumerate(files):
                    try:
                        z.write(full, rel)
                    except (PermissionError, OSError):
                        pass
                    if job and i % 50 == 0:
                        job.update(tr("壓縮地圖 {0}/{1}", i, len(files)), i * 100 / max(1, len(files)))
        except Exception:
            shutil.rmtree(wdir, ignore_errors=True)
            raise
        icon = os.path.join(root, "icon.png")
        if os.path.exists(icon):
            shutil.copy(icon, os.path.join(wdir, "icon.png"))
        info = {"label": label or li.get("level_name") or tr("未命名地圖"),
                "source": source,
                "mc_version": li.get("mc_version") or mc_version or "",
                "saved_at": now_str(),
                "size_mb": round(os.path.getsize(zpath) / 1048576, 1)}
        info.update(extra or {})
        write_json(os.path.join(wdir, "info.json"), info)
        return wid

    def add_from_zip(self, zpath, label, job=None):
        with tempfile.TemporaryDirectory(dir=DIRS["cache"]) as tmp:
            if job:
                job.update(tr("解壓縮…"))
            with zipfile.ZipFile(zpath) as z:
                z.extractall(tmp)
            return self.add_from_folder(tmp, label or os.path.splitext(os.path.basename(zpath))[0],
                                        tr("匯入：{0}", os.path.basename(zpath)), job)

    def extract_to(self, wid, target_dir, job=None):
        zpath = os.path.join(DIRS["worlds"], wid, "world.zip")
        if not os.path.exists(zpath):
            raise RuntimeError(tr("存檔不存在"))
        if job:
            job.update(tr("還原地圖…"))
        os.makedirs(target_dir, exist_ok=True)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(target_dir)

    def rename(self, wid, label):
        p = os.path.join(DIRS["worlds"], wid, "info.json")
        info = read_json(p)
        if info is None:
            raise RuntimeError(tr("存檔不存在"))
        info["label"] = label
        write_json(p, info)

    def delete(self, wid):
        remove_path(os.path.join(DIRS["worlds"], wid))

    def export(self, wid, dest_path):
        shutil.copy(os.path.join(DIRS["worlds"], wid, "world.zip"), dest_path)


# ---------------------------------------------------------------- 資料包庫
def _flatten_text(t):
    """pack.mcmeta 的 description 可能是字串、文字元件或陣列。"""
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(_flatten_text(x) for x in t)
    if isinstance(t, dict):
        return (t.get("text") or t.get("translate") or "") + "".join(_flatten_text(x) for x in t.get("extra", []))
    return ""


def _find_pack_root(path):
    """回傳含 pack.mcmeta 的資料夾（最淺的）。"""
    best = None
    for dp, dns, fns in os.walk(path):
        if "pack.mcmeta" in fns:
            depth = dp[len(path):].count(os.sep)
            if best is None or depth < best[0]:
                best = (depth, dp)
        dns[:] = [d for d in dns if d != "data"]
    return best[1] if best else None


class DatapackLibrary:
    def _dir(self, pid):
        d = os.path.join(DIRS["datapacks"], pid)
        if os.path.dirname(os.path.abspath(d)) != os.path.abspath(DIRS["datapacks"]):
            raise RuntimeError(tr("名稱不合法"))
        return d

    def list(self):
        out = []
        for pid in os.listdir(DIRS["datapacks"]):
            info = read_json(os.path.join(DIRS["datapacks"], pid, "info.json"))
            if not info:
                continue
            info["id"] = pid
            icon = os.path.join(DIRS["datapacks"], pid, "pack.png")
            if os.path.exists(icon):
                with open(icon, "rb") as f:
                    info["icon"] = "data:image/png;base64," + base64.b64encode(f.read()).decode()
            out.append(info)
        out.sort(key=lambda x: x.get("added_at", ""), reverse=True)
        return out

    def add(self, src):
        """匯入一個資料包（.zip 或資料夾）。統一存成 pack.zip，pack.mcmeta 一定在 zip 最上層。"""
        src = src.rstrip("\\/")
        with tempfile.TemporaryDirectory(dir=DIRS["cache"]) as tmp:
            if os.path.isfile(src):
                try:
                    with zipfile.ZipFile(src) as z:
                        z.extractall(tmp)
                except zipfile.BadZipFile:
                    raise RuntimeError(tr("{0} 不是 zip 檔", os.path.basename(src)))
                base = tmp
            else:
                base = src
            root = _find_pack_root(base)
            if not root:
                raise RuntimeError(tr("{0} 裡找不到 pack.mcmeta，不像是資料包", os.path.basename(src)))
            if not os.path.isdir(os.path.join(root, "data")):
                raise RuntimeError(tr("{0} 沒有 data 資料夾，可能是材質包而不是資料包", os.path.basename(src)))
            try:
                meta = json.load(open(os.path.join(root, "pack.mcmeta"), encoding="utf-8-sig")).get("pack", {})
            except Exception:
                meta = {}
            name = os.path.splitext(os.path.basename(src))[0]
            pid = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
            d = self._dir(pid)
            os.makedirs(d)
            try:
                with zipfile.ZipFile(os.path.join(d, "pack.zip"), "w", zipfile.ZIP_DEFLATED) as z:
                    for dp, _, fns in os.walk(root):
                        for fn in fns:
                            full = os.path.join(dp, fn)
                            z.write(full, os.path.relpath(full, root))
                if os.path.exists(os.path.join(root, "pack.png")):
                    shutil.copy(os.path.join(root, "pack.png"), os.path.join(d, "pack.png"))
            except Exception:
                shutil.rmtree(d, ignore_errors=True)
                raise
            fmt = meta.get("pack_format") or meta.get("min_format")
            if isinstance(fmt, list):
                fmt = fmt[0]
            info = {"label": name, "file": slug(name) + ".zip",
                    "description": _flatten_text(meta.get("description", ""))[:300],
                    "pack_format": fmt, "added_at": now_str(),
                    "size_kb": round(os.path.getsize(os.path.join(d, "pack.zip")) / 1024)}
            write_json(os.path.join(d, "info.json"), info)
            return pid

    def install(self, ids, target_dir):
        os.makedirs(target_dir, exist_ok=True)
        done = []
        for pid in ids:
            d = self._dir(pid)
            info = read_json(os.path.join(d, "info.json"))
            if not info:
                raise RuntimeError(tr("資料包不存在"))
            dst = os.path.join(target_dir, info.get("file") or f"{pid}.zip")
            shutil.copy(os.path.join(d, "pack.zip"), dst)
            done.append(os.path.basename(dst))
        return done

    def rename(self, pid, label):
        p = os.path.join(self._dir(pid), "info.json")
        info = read_json(p)
        if info is None:
            raise RuntimeError(tr("資料包不存在"))
        info["label"] = label
        write_json(p, info)

    def delete(self, pid):
        remove_path(self._dir(pid))


# ---------------------------------------------------------------- 伺服器
SWALLOW = re.compile(r"(The game is running normally|Target tick rate|Average time per tick|Percentiles:|"
                     r"P50:|P95:|P99:|Sample:|Unknown or incomplete command.*tick|<--\[HERE\]|tick query|"
                     r"The game is (frozen|sprinting|stepping)|Incorrect argument)")


class ServerProcess:
    def __init__(self, name, popen, playtime_path=None, on_event=None):
        self.name = name
        self.on_event = on_event or (lambda *a: None)
        self.conns = {}               # 玩家 -> {ip}，看他是從哪條路連進來的
        self.p = popen
        self.playtime_path = playtime_path
        self.sessions = {}            # 玩家 -> 上線時間
        self.cap_re = None            # 工具自己送的查詢（例如 gamerule），回覆收起來不顯示
        self.cap_until = 0
        self.cap_lines = []
        self.pregen = None            # Chunky 預先生成進度
        self.lines = collections.deque(maxlen=3000)
        self.seq = 0
        self.state = "starting"
        self.started_at = time.time()
        self.players = set()
        self.intent_stop = False          # 使用者或工具要求關服
        self.saw_stopping = False         # 伺服器自己說要關（例如遊戲內 /stop）
        self.last_occupied = time.time()  # 最後一次有人在線的時間
        self.activity_since_backup = False
        self.perf = collections.deque(maxlen=120)  # (t, rss_mb, cpu, mspt)
        self.mspt = None
        self.lag_warnings = 0
        self.tick_supported = None
        self.swallow_until = 0
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for raw in iter(self.p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            m = re.search(r"Average time per tick: ([\d.]+)\s*ms", line)
            if m:
                self.mspt = float(m.group(1))
                self.tick_supported = True
            if "Unknown or incomplete command" in line and time.time() < self.swallow_until:
                self.tick_supported = False
            if time.time() < self.swallow_until and SWALLOW.search(line):
                continue  # 工具自己送的效能查詢，不顯示在主控台
            if self.cap_re is not None and time.time() < self.cap_until and self.cap_re.search(line):
                self.cap_lines.append(line)
                continue
            m = re.search(r"\[Chunky\] Task (running|finished|stopped|paused|cancelled) for (\S+)\. Processed: (\d+) chunks \(([\d.]+)%\)(?:, ETA: ([\d:]+))?", line)
            if m:
                self.pregen = {"state": m.group(1), "world": m.group(2), "chunks": int(m.group(3)),
                               "pct": float(m.group(4)), "eta": m.group(5), "t": time.time()}
                if m.group(1) == "running":
                    continue  # 進度訊息很多，不塞滿主控台（工具裡有進度條）
            self.seq += 1
            self.lines.append((self.seq, line))
            if "Done (" in line and "For help" in line:
                self.state = "running"
                self.last_occupied = time.time()
                self.on_event("start", self.name)
            m = re.search(r"\]: (\w{1,16})\[/?([^\]]+)\] logged in with entity id", line)
            if m:
                ip = m.group(2)
                self.conns[m.group(1)] = {"ip": "local" if ip == "local" else re.sub(r":\d+$", "", ip).strip("[]")}
            m = re.search(r"\]: (?:System chat: )?(\w{1,16}) joined the game", line)
            if m:
                self.players.add(m.group(1))
                self.activity_since_backup = True
                self._join(m.group(1))
                self.on_event("join", self.name, m.group(1))
            m = re.search(r"\]: (?:System chat: )?(\w{1,16}) left the game", line)
            if m:
                self.players.discard(m.group(1))
                self.last_occupied = time.time()
                self._leave(m.group(1))
                self.on_event("leave", self.name, m.group(1))
            if "Can't keep up!" in line:
                self.lag_warnings += 1
            if "Stopping server" in line or "Stopping the server" in line:
                self.state = "stopping"
                self.saw_stopping = True
        self.p.wait()
        self.state = "stopped"
        for pl in list(self.sessions):
            self._leave(pl)
        self.players.clear()
        self.on_event("crash" if self.crashed else "stop", self.name,
                      "" if not self.crashed else tr("結束代碼 {0}", self.p.returncode))
        self.add_line(tr("[{0}] 伺服器已關閉（結束代碼 {1}）", tr(APP_NAME), self.p.returncode))

    # ---- 遊玩時間
    def _pt_update(self, fn):
        if not self.playtime_path:
            return
        try:
            data = read_json(self.playtime_path, {}) or {}
            fn(data)
            write_json(self.playtime_path, data)
        except Exception:
            pass

    def _join(self, pl):
        self.sessions[pl] = time.time()

        def f(d):
            e = d.setdefault(pl, {"seconds": 0, "sessions": 0})
            e["sessions"] = e.get("sessions", 0) + 1
            e["last_seen"] = now_str()
        self._pt_update(f)

    def _leave(self, pl):
        start = self.sessions.pop(pl, None)
        if start is None:
            return

        def f(d):
            e = d.setdefault(pl, {"seconds": 0, "sessions": 1})
            e["seconds"] = int(e.get("seconds", 0) + (time.time() - start))
            e["last_seen"] = now_str()
        self._pt_update(f)

    def capture(self, regex, cmds, wait=1.5):
        """送出指令並把符合 regex 的回覆收起來（不顯示在主控台）。"""
        self.cap_lines = []
        self.cap_re = re.compile(regex)
        self.cap_until = time.time() + wait + 0.3 * len(cmds)
        for c in cmds:
            self.send(c)
            time.sleep(0.05)
        time.sleep(wait)
        out = list(self.cap_lines)
        self.cap_re = None
        return out

    def add_line(self, text):
        self.seq += 1
        self.lines.append((self.seq, text))

    @property
    def crashed(self):
        return self.state == "stopped" and not self.intent_stop and not self.saw_stopping

    def alive(self):
        return self.p.poll() is None

    def send(self, cmd):
        if not self.alive():
            raise RuntimeError(tr("伺服器沒有在執行"))
        self.p.stdin.write((cmd.strip() + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def query_tick(self):
        if self.tick_supported is False or self.state != "running":
            return
        self.swallow_until = time.time() + 2.5
        try:
            self.send("tick query")
        except Exception:
            pass

    def log_since(self, seq):
        return [l for l in self.lines if l[0] > seq]


AUTOMATION_DEFAULTS = {"backup": True, "backup_minutes": 30, "backup_keep": 5,
                       "auto_restart": True, "auto_stop": False, "auto_stop_minutes": 15,
                       "start_with_tool": False, "restart_on_self_stop": False}

# 遊戲規則：(舊名稱 1.21.10 以前, 新名稱 26.x, 中文說明, 分類)
# 新版有些規則改了意思，例如 doFireTick(開關) -> fire_spread_radius_around_player(數字)，型別會照伺服器回覆自動判斷
GAMERULES = [
    ("keepInventory", "keep_inventory", "死亡不掉落物品", "常用"),
    ("mobGriefing", "mob_griefing", "生物破壞方塊（苦力怕炸地形、終界使者搬方塊）", "常用"),
    ("doDaylightCycle", "advance_time", "日夜循環（關掉就停在現在的時間）", "常用"),
    ("doWeatherCycle", "advance_weather", "天氣變化", "常用"),
    ("doFireTick", "fire_spread_radius_around_player", "火會蔓延（新版是蔓延範圍，0 = 不蔓延）", "常用"),
    ("playersSleepingPercentage", "players_sleeping_percentage", "跳過夜晚要多少 % 的玩家在睡覺", "常用"),
    ("doImmediateRespawn", "immediate_respawn", "死掉立刻重生（不顯示死亡畫面）", "常用"),
    ("naturalRegeneration", "natural_health_regeneration", "自然回血", "常用"),
    ("pvp", "pvp", "玩家互相攻擊", "常用"),
    ("randomTickSpeed", "random_tick_speed", "隨機刻速度（作物生長快慢，預設 3）", "常用"),
    ("doMobSpawning", "spawn_mobs", "生成生物", "生物"),
    ("", "spawn_monsters", "生成怪物", "生物"),
    ("doInsomnia", "spawn_phantoms", "生成夜魅（太久沒睡覺會出現）", "生物"),
    ("doPatrolSpawning", "spawn_patrols", "生成掠奪者巡邏隊", "生物"),
    ("doTraderSpawning", "spawn_wandering_traders", "生成流浪商人", "生物"),
    ("doWardenSpawning", "spawn_wardens", "生成伏守者", "生物"),
    ("disableRaids", "raids", "突襲事件（舊版這個是「停用突襲」，開 = 沒有突襲）", "生物"),
    ("universalAnger", "universal_anger", "中立生物被惹怒時攻擊所有玩家", "生物"),
    ("forgiveDeadPlayers", "forgive_dead_players", "中立生物在你死後就不生氣", "生物"),
    ("maxEntityCramming", "max_entity_cramming", "同一格最多幾隻生物（太多會受傷）", "生物"),
    ("fallDamage", "fall_damage", "摔落傷害", "傷害"),
    ("fireDamage", "fire_damage", "火焰傷害", "傷害"),
    ("drowningDamage", "drowning_damage", "溺水傷害", "傷害"),
    ("freezeDamage", "freeze_damage", "細雪凍傷", "傷害"),
    ("doTileDrops", "block_drops", "方塊掉落物", "掉落物"),
    ("doMobLoot", "mob_drops", "生物掉落物", "掉落物"),
    ("doEntityDrops", "entity_drops", "實體掉落物（礦車、盔甲座…）", "掉落物"),
    ("enderPearlsVanishOnDeath", "ender_pearls_vanish_on_death", "死掉時丟出去的終界珍珠消失", "掉落物"),
    ("tntExplodes", "tnt_explodes", "TNT 會爆炸", "世界"),
    ("projectilesCanBreakBlocks", "projectiles_can_break_blocks", "投射物可以打破方塊", "世界"),
    ("spawnRadius", "respawn_radius", "重生點範圍（格）", "世界"),
    ("", "allow_entering_nether_using_portals", "可以用傳送門進地獄", "世界"),
    ("", "locator_bar", "顯示定位條", "世界"),
    ("doLimitedCrafting", "limited_crafting", "只能合成已解鎖的配方", "世界"),
    ("showDeathMessages", "show_death_messages", "顯示死亡訊息", "訊息與指令"),
    ("announceAdvancements", "show_advancement_messages", "公告玩家完成的進度", "訊息與指令"),
    ("sendCommandFeedback", "send_command_feedback", "顯示指令回饋", "訊息與指令"),
    ("commandBlockOutput", "command_block_output", "指令方塊在聊天室輸出", "訊息與指令"),
    ("logAdminCommands", "log_admin_commands", "記錄管理員指令", "訊息與指令"),
    ("commandBlocksEnabled", "command_blocks_work", "指令方塊可以運作", "訊息與指令"),
    ("spawnerBlocksEnabled", "spawner_blocks_work", "生怪磚可以運作", "訊息與指令"),
    ("reducedDebugInfo", "reduced_debug_info", "F3 畫面隱藏座標等資訊", "訊息與指令"),
]
GR_QUERY_RE = r"(Gamerule|Game rule) (?:minecraft:)?\w+ is (currently|now) set to|Incorrect argument for command|<--\[HERE\]|Unknown or incomplete command"
GR_VALUE_RE = re.compile(r"(?:Gamerule|Game rule) (?:minecraft:)?(\w+) is (?:currently|now) set to:? (\S+)")


# 當機原因：(regex, 標題, 說明, 建議, 動作)
CRASH_PATTERNS = [
    (r"OutOfMemoryError|Java heap space", "記憶體不夠",
     "伺服器用完了分配到的記憶體。", "到「進階」把記憶體調高（模組多的伺服器建議 6 GB 以上）。", "adv"),
    (r"UnsupportedClassVersionError|compiled by a more recent version of the Java Runtime", "Java 版本太舊",
     "伺服器或某個模組需要更新的 Java。", "到「進階」把 Java 版本調高（新版 Minecraft 用 25、1.20.5 以後至少 21）。", "adv"),
    (r"FAILED TO BIND TO PORT|Address already in use|BindException", "連接埠被佔用",
     "已經有別的程式（可能是另一台伺服器）在用同一個連接埠。", "關掉另一台伺服器，或到「設定」改連接埠。", "props"),
    (r"You need to agree to the EULA", "還沒同意 EULA", "開服前要同意 Minecraft EULA。", "重新按一次開服，照提示同意。", None),
    (r"Incompatible mods? (found|set)|Mod resolution failed|requires (any )?version .* of", "模組不相容或缺少前置模組",
     "有模組跟這個版本或其他模組不合。", "看下面列出的模組，到「模組」分頁移除或補裝缺少的前置模組。", "mods"),
    (r"Mixin apply failed|MixinApplyError|InvalidMixinException|mixin.* failed", "模組衝突（Mixin 錯誤）",
     "某個模組沒辦法套用到這個版本，通常是模組版本跟 Minecraft 版本不合。", "到「模組」分頁移除最近加的模組，或換成對應版本。", "mods"),
    (r"Duplicate mods? found|Found duplicate mod|is loaded multiple times", "同一個模組裝了兩次",
     "mods 資料夾裡有重複的模組（可能是不同版本）。", "到「模組」分頁把舊的那個刪掉。", "mods"),
    (r"Failed to load level|Failed to read level|level\.dat.*(corrupt|error)|Exception reading .*level\.dat|Failed to load datapacks", "地圖或資料包讀取失敗",
     "地圖檔可能壞了，或某個資料包有問題。", "先移除最近加的資料包；還是不行的話，從地圖存檔庫還原備份。", "map"),
    (r"UnknownHostException|Connection timed out|Failed to download", "下載失敗（網路問題）",
     "伺服器需要下載檔案但連不上網路。", "確認網路正常後再開一次。", None),
    (r"Could not load '?plugins[\\/]|Error occurred while enabling|Could not load plugin|UnknownDependencyException|Invalid plugin\.yml",
     "插件載入失敗", "有插件跟這個版本不合，或缺少它需要的前置插件。", "到「插件」分頁移除或更新下面提到的插件。", "mods"),
    (r"Exception in server tick loop|Encountered an unexpected exception", "伺服器執行時出錯",
     "伺服器在執行中遇到錯誤。", "看下面的錯誤摘要；如果有提到模組名稱，先試著移除那個模組。", "mods"),
]


class ServerManager:
    def __init__(self, cfg, versions, library, packs=None):
        self.packs = packs
        self.cfg = cfg
        self.versions = versions
        self.library = library
        self.procs = {}
        self.restarts = {}   # name -> [時間戳記]
        self.notify = lambda *a: None   # 由 extras 設定（Discord 通知）
        self.jobs = None     # 由 app 設定，讓自動重開也能用背景工作
        threading.Thread(target=self._supervisor, daemon=True).start()

    # ---- 基本
    def path(self, name):
        p = os.path.join(DIRS["servers"], name)
        if os.path.dirname(os.path.abspath(p)) != os.path.abspath(DIRS["servers"]):
            raise RuntimeError(tr("名稱不合法"))
        return p

    def meta(self, name):
        m = read_json(os.path.join(self.path(name), "mcst.json"))
        if not m:
            raise RuntimeError(tr("找不到伺服器 {0}", name))
        return m

    def save_meta(self, name, m):
        write_json(os.path.join(self.path(name), "mcst.json"), m)

    def props_path(self, name):
        return os.path.join(self.path(name), "server.properties")

    def level_dir(self, name):
        lvl = read_props(self.props_path(name)).get("level-name") or "world"
        return os.path.join(self.path(name), lvl)

    def status(self, name):
        p = self.procs.get(name)
        if p and (p.alive() or p.state != "stopped"):
            return p.state
        return "stopped"

    def list(self):
        out = []
        for name in sorted(os.listdir(DIRS["servers"]), key=str.lower):
            m = read_json(os.path.join(DIRS["servers"], name, "mcst.json"))
            if not m:
                continue
            props = read_props(self.props_path(name))
            p = self.procs.get(name)
            out.append({**m, "name": name, "status": self.status(name),
                        "port": props.get("server-port", "25565"),
                        "players": sorted(p.players) if p and p.alive() else [],
                        "has_world": os.path.exists(os.path.join(self.level_dir(name), "level.dat"))})
        return out

    # ---- 下載伺服器檔（四種類型共用）
    def _fetch_jar(self, job, kind, mc, jar, loader_version=None):
        """下載對應類型的伺服器檔到 jar，回傳要寫進 meta 的資訊。"""
        tmp = jar + ".new"
        if kind == "fabric":
            job.update(tr("查詢 Fabric 版本…"))
            loader, inst = self.versions.fabric_loader(mc, loader_version)
            download(f"{FABRIC_META}/versions/loader/{mc}/{loader}/{inst}/server/jar", tmp, job, tr("下載 Fabric 伺服器"))
            os.replace(tmp, jar)
            return {"loader": loader, "build": None, "channel": "STABLE"}
        if kind == "paper":
            b = self.versions.paper_build(mc)
            download(b["url"], tmp, job, tr("下載 Paper 伺服器"))
            if b.get("sha256"):
                h = hashlib.sha256(open(tmp, "rb").read()).hexdigest()
                if h != b["sha256"]:
                    os.remove(tmp)
                    raise RuntimeError(tr("Paper 伺服器檔下載不完整，請再試一次"))
            os.replace(tmp, jar)
            return {"loader": None, "build": b["build"], "channel": b["channel"]}
        if kind == "purpur":
            b = self.versions.purpur_build(mc)
            download(b["url"], tmp, job, tr("下載 Purpur 伺服器"))
            if b.get("md5") and hashlib.md5(open(tmp, "rb").read()).hexdigest() != b["md5"]:
                os.remove(tmp)
                raise RuntimeError(tr("Purpur 伺服器檔下載不完整，請再試一次"))
            os.replace(tmp, jar)
            return {"loader": None, "build": b["build"], "channel": b["channel"]}
        info = self.versions.info(mc)
        cached = os.path.join(DIRS["cache"], f"server-{info['server_sha1']}.jar")
        if not os.path.exists(cached):
            download(info["server_url"], cached, job, tr("下載伺服器檔"))
            if sha1_file(cached) != info["server_sha1"]:
                os.remove(cached)
                raise RuntimeError(tr("伺服器檔下載不完整（SHA1 不符），請再試一次"))
        shutil.copy(cached, jar)
        return {"loader": None, "build": None, "channel": "STABLE"}

    # ---- 地圖資料夾：舊版 Paper/Purpur 會把地獄、終界拆成 world_nether / world_the_end
    def _split_dims(self, name):
        lvl = self.level_dir(name)
        parent, base = os.path.dirname(lvl), os.path.basename(lvl)
        out = []
        for suffix, dim in (("_nether", "DIM-1"), ("_the_end", "DIM1")):
            src = os.path.join(parent, base + suffix, dim)
            if os.path.isdir(src):
                out.append((src, dim))
        return out

    def _split_roots(self, name):
        lvl = self.level_dir(name)
        parent, base = os.path.dirname(lvl), os.path.basename(lvl)
        return [p for p in (os.path.join(parent, base + "_nether"), os.path.join(parent, base + "_the_end")) if os.path.isdir(p)]

    def _backup(self, job, name, label, extra=None):
        lvl = self.level_dir(name)
        return self.library.add_from_folder(lvl, label, tr("伺服器：{0}", name), job, self.meta(name).get("mc_version"),
                                            extra, extra_dims=self._split_dims(name))

    def _wipe_world(self, name, keep_datapacks=False):
        lvl = self.level_dir(name)
        dp = os.path.join(lvl, "datapacks")
        keep = None
        if keep_datapacks and os.path.isdir(dp):
            keep = tempfile.mkdtemp(dir=DIRS["cache"])
            shutil.move(dp, os.path.join(keep, "datapacks"))
        for d in [lvl] + self._split_roots(name):
            if os.path.exists(d):
                shutil.rmtree(d)
        if keep:
            os.makedirs(lvl, exist_ok=True)
            shutil.move(os.path.join(keep, "datapacks"), dp)
            shutil.rmtree(keep, ignore_errors=True)

    def _merge_split_world(self, name):
        """Paper -> 原版/Fabric：把 world_nether/DIM-1、world_the_end/DIM1 搬回 world 裡。"""
        lvl = self.level_dir(name)
        for src, dim in self._split_dims(name):
            dst = os.path.join(lvl, dim)
            if not os.path.exists(dst):
                shutil.move(src, dst)
        for d in self._split_roots(name):
            shutil.rmtree(d, ignore_errors=True)

    # ---- 建立
    def create(self, job, name, kind, mc, ram_mb, world_mode="new", world_ref=None, seed="",
               prop_overrides=None, eula=False, datapacks=None, loader_version=None):
        name = slug(name)
        sdir = self.path(name)
        if os.path.exists(sdir):
            raise RuntimeError(tr("已經有叫「{0}」的伺服器了", name))
        job.update(tr("讀取版本資訊…"))
        info = self.versions.info(mc)
        java = java_for(info["java"])
        os.makedirs(sdir)
        try:
            jar = os.path.join(sdir, "server.jar")
            if kind not in TYPE_NAMES:
                raise RuntimeError(tr("未知的伺服器種類"))
            if kind in PLUGIN_TYPES and not self.versions.server_supported(kind, mc):
                raise RuntimeError(tr("{0} 還不支援 {1}", tr(TYPE_NAMES[kind]), mc))
            fetched = self._fetch_jar(job, kind, mc, jar, loader_version)
            loader = fetched["loader"]
            if kind == "fabric":
                os.makedirs(os.path.join(sdir, "mods"), exist_ok=True)
            if kind in PLUGIN_TYPES:
                os.makedirs(os.path.join(sdir, "plugins"), exist_ok=True)
            ensure_java(java, job)

            props = collections.OrderedDict(self.cfg.get("default_props"))
            props.update(prop_overrides or {})
            props["level-name"] = "world"
            if seed:
                props["level-seed"] = seed
            write_props(self.props_path(name), props)
            if eula:
                with open(os.path.join(sdir, "eula.txt"), "w", encoding="utf-8") as f:
                    f.write(tr("# 使用者在 {0} 裡勾選同意 https://aka.ms/MinecraftEULA\neula=true\n", tr(APP_NAME)))
            job.update(tr("套用預設 OP 名單…"))
            self.apply_default_ops(name)

            if world_mode == "library" and world_ref:
                self.library.extract_to(world_ref, os.path.join(sdir, "world"), job)
            elif world_mode == "file" and world_ref:
                job.update(tr("匯入地圖…"))
                self._import_world_into(world_ref, os.path.join(sdir, "world"))
            if datapacks:
                job.update(tr("放入資料包…"))
                self.packs.install(datapacks, os.path.join(sdir, "world", "datapacks"))

            meta = {"type": kind, "mc_version": mc, "java": java, "ram_mb": int(ram_mb),
                    "loader": loader, "build": fetched.get("build"), "channel": fetched.get("channel"),
                    "created_at": now_str()}
            self.save_meta(name, meta)
            return name
        except Exception:
            shutil.rmtree(sdir, ignore_errors=True)
            raise

    def _import_world_into(self, src, target):
        with tempfile.TemporaryDirectory(dir=DIRS["cache"]) as tmp:
            if os.path.isfile(src) and src.lower().endswith(".zip"):
                with zipfile.ZipFile(src) as z:
                    z.extractall(tmp)
                base = tmp
            else:
                base = src
            root = find_world_root(base)
            if not root:
                raise RuntimeError(tr("找不到 level.dat，不像是 Minecraft 地圖"))
            shutil.copytree(root, target, ignore=shutil.ignore_patterns("session.lock"))

    # ---- 啟動 / 停止
    def start(self, job, name):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("已經在執行了"))
        m = self.meta(name)
        sdir = self.path(name)
        port = read_props(self.props_path(name)).get("server-port", "25565")
        for other in self.list():
            if other["name"] != name and other["status"] != "stopped" and other["port"] == port:
                raise RuntimeError(tr("「{0}」正在用連接埠 {1}，請先關掉它或改連接埠", other['name'], port))
        eula = os.path.join(sdir, "eula.txt")
        if not (os.path.exists(eula) and "eula=true" in open(eula, encoding="utf-8", errors="ignore").read()):
            raise RuntimeError("EULA_REQUIRED")
        exe = ensure_java(m["java"], job)
        ram = int(m.get("ram_mb", 4096))
        cmd = [exe, f"-Xmx{ram}M", f"-Xms{min(ram, 1024)}M", "-Dfile.encoding=UTF-8",
               "-Duser.language=en", "-Duser.country=US",   # 錯誤訊息固定英文，當機原因比對比較準
               "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
               "-jar", "server.jar", "nogui"]
        p = subprocess.Popen(cmd, cwd=sdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        self.procs[name] = ServerProcess(name, p, os.path.join(sdir, "mcst-playtime.json"),
                                         on_event=lambda *a: self.notify(*a))
        m["last_started"] = now_str()
        self.save_meta(name, m)
        return name

    def stop(self, name, wait=60):
        p = self.procs.get(name)
        if not p or not p.alive():
            return
        p.intent_stop = True
        try:
            p.send("stop")
        except Exception:
            pass
        t = time.time()
        while p.alive() and time.time() - t < wait:
            time.sleep(0.3)
        if p.alive():
            p.p.kill()

    def kill(self, name):
        p = self.procs.get(name)
        if p and p.alive():
            p.intent_stop = True
            p.p.kill()

    def stop_all(self):
        threads = [threading.Thread(target=self.stop, args=(n,)) for n in list(self.procs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def command(self, name, cmd):
        p = self.procs.get(name)
        if not p:
            raise RuntimeError(tr("伺服器沒有在執行"))
        p.send(cmd)

    def log(self, name, since=0):
        p = self.procs.get(name)
        if not p:
            return {"lines": [], "status": "stopped", "seq": since, "players": []}
        last = p.perf[-1] if p.perf else None
        return {"lines": p.log_since(since), "status": self.status(name), "seq": p.seq,
                "players": sorted(p.players),
                "perf": {"history": list(p.perf)[-60:], "rss_mb": last[1] if last else None,
                         "cpu": last[2] if last else None, "mspt": p.mspt,
                         "tps": (round(min(20.0, 1000 / p.mspt), 1) if p.mspt else None),
                         "lag_warnings": p.lag_warnings, "uptime": int(time.time() - p.started_at),
                         "ram_max": self.meta(name).get("ram_mb")}}

    # ---- 自動化
    def automation(self, name):
        a = dict(AUTOMATION_DEFAULTS)
        saved = self.meta(name).get("automation") or {}
        if "restart_on_self_stop" not in saved and self.is_bingo(name):
            a["restart_on_self_stop"] = True   # Bingo 大廳模式會自己關服、等主機重開
        a.update(saved)
        return a

    def is_bingo(self, name):
        try:
            mp = (self.meta(name).get("modpack") or {}).get("slug", "")
            if "bingo" in mp:
                return True
            d = os.path.join(self.path(name), "mods")
            return os.path.isdir(d) and any(f.lower().startswith("bingo-") for f in os.listdir(d))
        except Exception:
            return False

    def set_automation(self, name, changes):
        m = self.meta(name)
        a = dict(AUTOMATION_DEFAULTS)
        a.update(m.get("automation") or {})
        for k, v in changes.items():
            if k in AUTOMATION_DEFAULTS:
                a[k] = type(AUTOMATION_DEFAULTS[k])(v)
        a["backup_minutes"] = max(5, a["backup_minutes"])
        a["backup_keep"] = max(1, a["backup_keep"])
        a["auto_stop_minutes"] = max(1, a["auto_stop_minutes"])
        m["automation"] = a
        self.save_meta(name, m)
        return a

    def _supervisor(self):
        try:
            import psutil
        except Exception:
            psutil = None
        handles = {}
        tick_n = 0
        while True:
            time.sleep(5)
            tick_n += 1
            for name, p in list(self.procs.items()):
                try:
                    self._supervise_one(name, p, psutil, handles, tick_n)
                except Exception as e:  # 監看本身出錯不要影響伺服器
                    p.add_line(tr("[{0}] 自動功能出錯：{1}", tr(APP_NAME), e))

    def _supervise_one(self, name, p, psutil, handles, tick_n):
        if not os.path.exists(self.path(name)):
            return
        # 1) 當機自動重開
        # 伺服器自己說要關（遊戲內 /stop、Bingo 大廳模式…），但 45 秒後還卡著沒結束 -> 強制結束
        if p.alive() and p.saw_stopping and not p.intent_stop:
            if not getattr(p, "stopping_since", None):
                p.stopping_since = time.time()
            elif time.time() - p.stopping_since > 45:
                p.add_line(tr("[{0}] 伺服器關閉時卡住超過 45 秒，強制結束（地圖在關閉前已經存好了）", tr(APP_NAME)))
                p.p.kill()
                return
        if not p.alive():
            if (not p.crashed and p.saw_stopping and not p.intent_stop and not getattr(p, "handled", False)
                    and self.automation(name).get("restart_on_self_stop")):
                p.handled = True
                recent = [t for t in self.restarts.get(name, []) if time.time() - t < 600]
                if len(recent) >= 10:
                    p.add_line(tr("[{0}] 10 分鐘內已經自動重開 10 次，先停下來，請檢查伺服器", tr(APP_NAME)))
                    return
                recent.append(time.time())
                self.restarts[name] = recent
                p.add_line(tr("[{0}] 伺服器自己關閉了（例如 Bingo 大廳模式），3 秒後自動重新開服", tr(APP_NAME)))
                time.sleep(3)
                old_lines = list(p.lines)
                self.start(None, name)
                np_ = self.procs[name]
                for _, l in old_lines[-200:]:
                    np_.add_line(l)
                np_.add_line(tr("[{0}] ───── 已自動重新開服 ─────", tr(APP_NAME)))
                return
            if p.crashed and not getattr(p, "handled", False):
                p.handled = True
                a = self.automation(name)
                if a["auto_restart"]:
                    recent = [t for t in self.restarts.get(name, []) if time.time() - t < 600]
                    if len(recent) >= 3:
                        p.add_line(tr("[{0}] 10 分鐘內已經當機 3 次，先不自動重開了，請看上面的錯誤訊息", tr(APP_NAME)))
                        return
                    recent.append(time.time())
                    self.restarts[name] = recent
                    p.add_line(tr("[{0}] 偵測到伺服器意外關閉，5 秒後自動重開（第 {1} 次）", tr(APP_NAME), len(recent)))
                    time.sleep(5)
                    old_lines = list(p.lines)
                    self.start(None, name)
                    np_ = self.procs[name]
                    for _, l in old_lines[-200:]:
                        np_.add_line(l)
                    np_.add_line(tr("[{0}] ───── 已自動重新啟動 ─────", tr(APP_NAME)))
            return
        # 2) 效能
        if psutil:
            h = handles.get(p.p.pid)
            if h is None:
                h = handles[p.p.pid] = psutil.Process(p.p.pid)
                h.cpu_percent(None)
            rss = round(h.memory_info().rss / 1048576)
            cpu = round(h.cpu_percent(None) / max(1, psutil.cpu_count()), 1)
            p.perf.append((int(time.time()), rss, cpu, p.mspt))
        if tick_n % 3 == 0:
            p.query_tick()
        if p.state != "running":
            return
        a = self.automation(name)
        if p.players:
            p.last_occupied = time.time()
            p.activity_since_backup = True
        # 3) 沒人自動關服
        if a["auto_stop"] and not p.players and time.time() - p.last_occupied > a["auto_stop_minutes"] * 60:
            p.add_line(tr("[{0}] 已經 {1} 分鐘沒有人在線，自動關服", tr(APP_NAME), a['auto_stop_minutes']))
            threading.Thread(target=self.stop, args=(name,), daemon=True).start()
            return
        # 4) 自動備份（這段時間有人玩過才備份）
        last = getattr(p, "last_backup", p.started_at)
        if a["backup"] and p.activity_since_backup and time.time() - last > a["backup_minutes"] * 60:
            p.last_backup = time.time()
            p.activity_since_backup = bool(p.players)
            self.auto_backup(name, a["backup_keep"])

    def auto_backup(self, name, keep):
        p = self.procs.get(name)
        class _J:
            def update(self, *x):
                pass
        try:
            self.save_world(_J(), name, tr("自動備份 {0} {1}", name, dt.datetime.now().strftime('%m/%d %H:%M')),
                            extra={"auto": True, "server": name})
            olds = [w for w in self.library.list() if w.get("auto") and w.get("server") == name]
            for w in olds[keep:]:
                shutil.rmtree(os.path.join(DIRS["worlds"], w["id"]), ignore_errors=True)
            if p:
                p.add_line(tr("[{0}] 已自動備份地圖（保留最近 {1} 份）", tr(APP_NAME), keep))
        except Exception as e:
            if p:
                p.add_line(tr("[{0}] 自動備份失敗：{1}", tr(APP_NAME), e))
            self.notify("backup_fail", name, str(e)[:200])

    # ---- 遊戲規則
    def gamerules(self, name):
        p = self.procs.get(name)
        if not p or not p.alive() or p.state != "running":
            raise RuntimeError("NOT_RUNNING")
        m = self.meta(name)
        style = m.get("gamerule_style")
        if not style:
            got = p.capture(GR_QUERY_RE, ["gamerule keep_inventory"], 1.2)
            style = "new" if any(GR_VALUE_RE.search(l) for l in got) else "old"
            m["gamerule_style"] = style
            self.save_meta(name, m)
        idx = 1 if style == "new" else 0
        rules = [(r[idx], r[2], r[3]) for r in tr_all(GAMERULES) if r[idx]]
        # 舊版 pvp 不是遊戲規則（在 server.properties），跳過
        if style == "old":
            rules = [r for r in rules if r[0] != "pvp"]
        got = p.capture(GR_QUERY_RE, [f"gamerule {r[0]}" for r in rules], 1.5)
        vals = {}
        for l in got:
            mm = GR_VALUE_RE.search(l)
            if mm:
                vals[mm.group(1)] = mm.group(2)
        out = []
        for key, label, group in rules:
            if key in vals:
                v = vals[key]
                out.append({"key": key, "label": label, "group": group, "value": v,
                            "type": "bool" if v in ("true", "false") else "int"})
        return {"style": style, "rules": out}

    def set_gamerule(self, name, key, value):
        p = self.procs.get(name)
        if not p or not p.alive():
            raise RuntimeError(tr("伺服器沒有在執行"))
        if not re.fullmatch(r"[A-Za-z_]+", key) or not re.fullmatch(r"true|false|-?\d+", str(value)):
            raise RuntimeError(tr("值不正確"))
        got = p.capture(GR_QUERY_RE, [f"gamerule {key} {value}"], 1.0)
        for l in got:
            mm = GR_VALUE_RE.search(l)
            if mm and mm.group(1) == key:
                return mm.group(2)
        raise RuntimeError(tr("伺服器沒有接受這個設定"))

    # ---- 當機原因
    def diagnose(self, name):
        """讀主控台紀錄和最新的當機報告，用白話說明可能原因。"""
        sdir = self.path(name)
        text = []
        p = self.procs.get(name)
        if p:
            text += [l for _, l in list(p.lines)[-400:]]
        else:
            lg = os.path.join(sdir, "logs", "latest.log")
            if os.path.exists(lg):
                text += open(lg, encoding="utf-8", errors="replace").read().splitlines()[-400:]
        crash_dir = os.path.join(sdir, "crash-reports")
        crash_file = None
        if os.path.isdir(crash_dir):
            files = sorted((os.path.join(crash_dir, f) for f in os.listdir(crash_dir)), key=os.path.getmtime)
            if files and time.time() - os.path.getmtime(files[-1]) < 3600 * 6:
                crash_file = files[-1]
                text += open(crash_file, encoding="utf-8", errors="replace").read().splitlines()[:200]
        blob = "\n".join(text)
        found = []
        for rx, title, why, fix, action in CRASH_PATTERNS:
            if re.search(rx, blob, re.I):
                found.append({"title": tr(title), "why": tr(why), "fix": tr(fix), "action": action})
        mods = sorted(set(re.findall(r"'([^'\n]{1,60})' \(([a-z0-9_\-]{2,40})\)", blob)) - {("Minecraft", "minecraft"), ("Java", "java"), ("Fabric Loader", "fabricloader")})
        details = [tr("{0}（{1}）", a, b) for a, b in mods][:8]
        plugins = sorted(set(re.findall(r"Could not load '?plugins[\\/]([^'\s]+)", blob) + re.findall(r"Error occurred while enabling (\S+)", blob)))
        details += [tr("插件：{0}", x) for x in plugins][:6]
        if not details:
            details = [l.strip() for l in text if re.search(r"Exception|Error:|ERROR\]|FATAL", l)][-4:]
        exit_code = p.p.returncode if p and not p.alive() else None
        return {"problems": found, "details": details, "crash_report": os.path.basename(crash_file) if crash_file else None,
                "crashed": bool(p and p.crashed), "exit_code": exit_code}

    # ---- 預先生成地圖（Chunky）
    def pregen_status(self, name):
        p = self.procs.get(name)
        t = self.meta(name).get("type")
        what = "mods" if t == "fabric" else "plugins" if t in PLUGIN_TYPES else None
        has = any("chunky" in (a.get("title") or a["name"]).lower() for a in self.list_addons(name, what)) if what else False
        return {"has_chunky": has, "running": self.status(name) == "running",
                "progress": p.pregen if p and p.alive() else None}

    def pregen_install(self, job, name):
        if self.meta(name).get("type") in PLUGIN_TYPES:
            return self.install_plugin(job, name, CHUNKY_ID)
        return self.install_mod(job, name, CHUNKY_ID)

    def pregen_cmd(self, name, action, radius=1000):
        cmds = {"start": ["chunky spawn", f"chunky radius {int(radius)}", "chunky start"],
                "pause": ["chunky pause"], "continue": ["chunky continue"], "cancel": ["chunky cancel", "chunky confirm"]}[action]
        for c in cmds:
            self.command(name, c)
            time.sleep(0.2)
        p = self.procs.get(name)
        if p and action == "cancel":
            p.pregen = None
        return True

    # ---- 遊玩時間
    def playtime(self, name):
        sdir = self.path(name)
        ours = read_json(os.path.join(sdir, "mcst-playtime.json"), {}) or {}
        names = {u.get("uuid"): u.get("name") for u in read_json(os.path.join(sdir, "usercache.json"), []) or []}
        stats = {}
        sd = os.path.join(self.level_dir(name), "stats")
        if os.path.isdir(sd):
            for fn in os.listdir(sd):
                try:
                    st = read_json(os.path.join(sd, fn), {}).get("stats", {}).get("minecraft:custom", {})
                    ticks = st.get("minecraft:play_time") or st.get("minecraft:play_one_minute") or 0
                    n = names.get(fn[:-5])
                    if n:
                        stats[n] = int(ticks / 20)
                except Exception:
                    pass
        p = self.procs.get(name)
        live = {pl: time.time() - t for pl, t in (p.sessions.items() if p and p.alive() else [])}
        out = []
        for n in set(ours) | set(stats) | set(live):
            e = ours.get(n, {})
            secs = max(e.get("seconds", 0) + int(live.get(n, 0)), stats.get(n, 0))
            out.append({"name": n, "seconds": secs, "last_seen": tr("線上") if n in live else e.get("last_seen", ""),
                        "sessions": e.get("sessions", 0), "online": n in live})
        out.sort(key=lambda x: -x["seconds"])
        return out

    # ---- 設定
    def get_props(self, name):
        return dict(read_props(self.props_path(name)))

    def set_props(self, name, props):
        cur = read_props(self.props_path(name))
        for k, v in props.items():
            cur[k] = v
        write_props(self.props_path(name), cur)

    def update_meta(self, name, changes):
        m = self.meta(name)
        for k in ("ram_mb", "java"):
            if k in changes:
                m[k] = int(changes[k])
        self.save_meta(name, m)

    def rename(self, name, new):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("請先關掉伺服器"))
        new = slug(new)
        if os.path.exists(self.path(new)):
            raise RuntimeError(tr("名稱重複"))
        os.rename(self.path(name), self.path(new))
        self.procs.pop(name, None)
        return new

    def delete(self, name):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("請先關掉伺服器"))
        remove_path(self.path(name))
        self.procs.pop(name, None)

    # ---- 地圖
    def _flush_if_running(self, name):
        p = self.procs.get(name)
        if p and p.alive() and p.state == "running":
            p.send("save-off")
            p.send("save-all flush")
            time.sleep(4)
            return True
        return False

    def save_world(self, job, name, label, extra=None):
        lvl = self.level_dir(name)
        if not os.path.exists(os.path.join(lvl, "level.dat")):
            raise RuntimeError(tr("這台伺服器還沒有地圖（要先開過一次）"))
        flushed = self._flush_if_running(name)
        try:
            return self._backup(job, name, label, extra)
        finally:
            if flushed:
                try:
                    self.procs[name].send("save-on")
                except Exception:
                    pass

    def replace_world(self, job, name, wid=None, file_path=None):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("換地圖前請先關掉伺服器"))
        lvl = self.level_dir(name)
        if os.path.exists(os.path.join(lvl, "level.dat")):
            job.update(tr("先把目前的地圖備份到存檔庫…"))
            self._backup(job, name, tr("自動備份（{0}，換地圖前）", name))
        self._wipe_world(name)
        if wid:
            self.library.extract_to(wid, lvl, job)
        elif file_path:
            self._import_world_into(file_path, lvl)
        else:
            job.update(tr("已清空，下次開服會產生新地圖"))
        return name

    def regenerate_world(self, job, name, backup=True, random_seed=True):
        """換一張新地圖，但保留資料包（datapacks 會在產生新地圖前放回去）。"""
        if self.status(name) != "stopped":
            raise RuntimeError(tr("換地圖前請先關掉伺服器"))
        lvl = self.level_dir(name)
        if backup and os.path.exists(os.path.join(lvl, "level.dat")):
            job.update(tr("先把目前的地圖備份到存檔庫…"))
            self._backup(job, name, tr("{0}（換地圖前的備份）", name))
        job.update(tr("清除舊地圖，保留資料包…"))
        self._wipe_world(name, keep_datapacks=True)
        os.makedirs(lvl, exist_ok=True)
        if random_seed:
            self.set_props(name, {"level-seed": ""})
        return name

    def install_packs(self, name, ids):
        return self.packs.install(ids, self._dir_for(name, "datapacks"))

    # ---- 資料包 / 模組
    def _dir_for(self, name, what):
        if what == "datapacks":
            return os.path.join(self.level_dir(name), "datapacks")
        if what == "mods":
            return os.path.join(self.path(name), "mods")
        if what == "plugins":
            return os.path.join(self.path(name), "plugins")
        raise RuntimeError(tr("未知類型"))

    def list_addons(self, name, what):
        d = self._dir_for(name, what)
        if not os.path.isdir(d):
            return []
        out = []
        idx_d = read_json(os.path.join(d, MOD_INDEX)) or {}
        nm = self.needs_map(idx_d)
        titles = {v.get("file"): v.get("title") for v in idx_d.values()}
        needs = {v.get("file"): nm[pid] for pid, v in idx_d.items()}
        for fn in sorted(os.listdir(d), key=str.lower):
            if fn == MOD_INDEX:
                continue
            full = os.path.join(d, fn)
            out.append({"name": fn, "title": titles.get(fn), "need": needs.get(fn, "unknown"), "folder": os.path.isdir(full),
                        "size_kb": round((dir_size(full) if os.path.isdir(full) else os.path.getsize(full)) / 1024)})
        return out

    def add_addons(self, name, what, paths):
        d = self._dir_for(name, what)
        os.makedirs(d, exist_ok=True)
        added = []
        for src in paths:
            dst = os.path.join(d, os.path.basename(src.rstrip("\\/")))
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy(src, dst)
            added.append(os.path.basename(dst))
        return added

    def remove_addon(self, name, what, fn):
        d = self._dir_for(name, what)
        full = os.path.join(d, fn)
        if os.path.dirname(os.path.abspath(full)) != os.path.abspath(d):
            raise RuntimeError(tr("名稱不合法"))
        remove_path(full)
        idx_path = os.path.join(d, MOD_INDEX)
        idx = read_json(idx_path)
        if idx:
            write_json(idx_path, {k: v for k, v in idx.items() if v.get("file") != fn})
        if what == "mods":
            self.client_pack_refresh(name)

    # ---- 模組分類：朋友要不要裝（看 Modrinth 的 client_side）
    def classify_mods(self, name):
        d = self._dir_for(name, "mods")
        idx_path = os.path.join(d, MOD_INDEX)
        idx = read_json(idx_path) or {}
        # 手動放進來的 jar：用 SHA1 去 Modrinth 查是哪個模組
        known = {v["file"] for v in idx.values()}
        loose = [fn for fn in (os.listdir(d) if os.path.isdir(d) else []) if fn.endswith(".jar") and fn not in known]
        if loose:
            hashes = {sha1_file(os.path.join(d, fn)): fn for fn in loose}
            try:
                found = http_json(f"{MODRINTH}/version_files", body={"hashes": list(hashes), "algorithm": "sha1"})
            except Exception:
                found = {}
            for h, ver in found.items():
                idx[ver["project_id"]] = {"file": hashes[h], "title": os.path.splitext(hashes[h])[0],
                                          "version": ver.get("version_number")}
        # 記下每個模組（目前這個版本）需要哪些前置模組，用來判斷「朋友要裝的模組」的前置也要裝
        nodeps = {sha1_file(os.path.join(d, v["file"])): pid for pid, v in idx.items()
                  if "deps" not in v and os.path.exists(os.path.join(d, v["file"]))}
        if nodeps:
            try:
                for h, ver in http_json(f"{MODRINTH}/version_files", body={"hashes": list(nodeps), "algorithm": "sha1"}).items():
                    idx[nodeps[h]]["deps"] = [x["project_id"] for x in ver.get("dependencies", [])
                                              if x.get("dependency_type") == "required" and x.get("project_id")]
            except Exception:
                pass
        missing = [pid for pid, v in idx.items() if "client_side" not in v]
        if missing:
            try:
                for pr in http_json(f"{MODRINTH}/projects?" + urllib.parse.urlencode({"ids": json.dumps(missing)})):
                    e = idx.get(pr["id"])
                    if e is not None:
                        e.update(client_side=pr.get("client_side"), server_side=pr.get("server_side"),
                                 title=pr.get("title") or e.get("title"))
            except Exception:
                pass
        if idx:
            write_json(idx_path, idx)
        return idx

    @staticmethod
    def _base_need(e):
        cs, ss = (e or {}).get("client_side"), (e or {}).get("server_side")
        if cs is None:
            return "unknown"
        if cs == "required":
            return "required"
        if cs == "optional" and ss == "required":
            return "optional"      # 伺服器一定要有、玩家可以選擇要不要用的功能
        if "voice" in ((e or {}).get("title") or "").lower():
            return "optional"      # 語音聊天：兩邊都裝才聽得到，但不裝也能進服
        return "no"                # 兩邊各自獨立運作（效能模組、Chunky…）或純伺服器模組

    @classmethod
    def needs_map(cls, idx):
        """每個模組朋友要不要裝；「要裝」和「可選」模組的前置模組，也跟著升級成同等級。"""
        need = {pid: cls._base_need(e) for pid, e in idx.items()}
        rank = {"required": 2, "optional": 1}
        changed = True
        while changed:
            changed = False
            for pid, e in idx.items():
                lv = need[pid]
                if lv in rank:
                    for dep in e.get("deps", []):
                        if dep in need and rank.get(need[dep], 0) < rank[lv]:
                            need[dep] = lv
                            changed = True
        return need

    def friend_need(self, entry, idx=None):
        if idx is not None:
            pid = next((k for k, v in idx.items() if v is entry), None)
            if pid:
                return self.needs_map(idx)[pid]
        return self._base_need(entry)

    # ---- 朋友安裝包（.mrpack）
    def pack_address(self, name):
        """安裝包裡的伺服器地址：優先用 Tailscale，沒有才用 playit。"""
        ip = tailscale_status().get("ip")
        if ip:
            if ip != self.cfg.get("tailscale_ip"):
                self.cfg.set("tailscale_ip", ip)
        else:
            ip = self.cfg.get("tailscale_ip")    # Tailscale 暫時沒開也沿用上次的 IP（IP 是固定的）
        if ip:
            port = read_props(self.props_path(name)).get("server-port", "25565")
            return ip if port == "25565" else f"{ip}:{port}"
        return self.cfg.get("playit_address") or None

    def build_client_pack(self, job, name):
        address = self.pack_address(name)
        m = self.meta(name)
        if m.get("type") != "fabric":
            raise RuntimeError(tr("只有 Fabric 伺服器需要安裝包"))
        job.update(tr("整理朋友需要的模組…"))
        idx = self.classify_mods(name)
        d = self._dir_for(name, "mods")
        nm = self.needs_map(idx)
        picks = [(pid, e) for pid, e in idx.items()
                 if nm[pid] in ("required", "optional") and os.path.exists(os.path.join(d, e["file"]))]
        hashes = {sha1_file(os.path.join(d, e["file"])): (pid, e) for pid, e in picks}
        vers = http_json(f"{MODRINTH}/version_files", body={"hashes": list(hashes), "algorithm": "sha1"}) if hashes else {}
        files = []
        for h, (pid, e) in hashes.items():
            v = vers.get(h)
            if not v:
                continue
            f = next((x for x in v["files"] if x["hashes"].get("sha1") == h), v["files"][0])
            files.append({"path": f"mods/{f['filename']}", "hashes": {"sha1": f["hashes"]["sha1"], "sha512": f["hashes"]["sha512"]},
                          "env": {"client": "required" if nm[pid] == "required" else "optional", "server": "unsupported"},
                          "downloads": [f["url"]], "fileSize": f["size"]})
        index = {"formatVersion": 1, "game": "minecraft", "versionId": dt.datetime.now().strftime("%Y%m%d-%H%M"),
                 "name": tr("{0}（伺服器模組）", name), "summary": tr("{0} 為「{1}」產生的模組包", tr(APP_NAME), name),
                 "files": files, "dependencies": {"minecraft": m["mc_version"], "fabric-loader": m.get("loader")}}
        tmp = os.path.join(DIRS["cache"], "client.mrpack")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("modrinth.index.json", json.dumps(index, ensure_ascii=False, indent=1))
            if address:
                z.writestr("overrides/servers.dat", servers_dat([(name, address)]))
        sha = sha1_file(tmp)
        fn = f"pack-{sha[:10]}.mrpack"
        old = (m.get("client_pack") or {}).get("file")
        os.replace(tmp, os.path.join(DIRS["resourcepacks"], fn))
        if old and old != fn:
            try:
                os.remove(os.path.join(DIRS["resourcepacks"], old))
            except OSError:
                pass
        job.update(tr("開啟下載連結…"))
        fs = funnel_setup()
        url = (fs.get("base") + fn) if fs.get("ok") else None
        m = self.meta(name)
        m["client_pack"] = {"file": fn, "url": url, "count": len(files), "built_at": now_str(),
                            "mods": [f["path"][5:] for f in files], "address": address}
        self.save_meta(name, m)
        return {**m["client_pack"], "need_enable": fs.get("enable_url"),
                "skipped": [e.get("title") for h, (pid, e) in hashes.items() if h not in vers]}

    def client_pack_refresh(self, name):
        """模組有變動時，如果之前產生過安裝包就自動更新。"""
        try:
            cp = self.meta(name).get("client_pack")
            if cp:
                class _J:
                    def update(self, *a):
                        pass
                self.build_client_pack(_J(), name)
        except Exception:
            pass

    # ---- Modrinth 模組
    def install_plugin(self, job, name, project_id):
        if self.meta(name).get("type") not in PLUGIN_TYPES:
            raise RuntimeError(tr("只有 Paper / Purpur 伺服器能裝插件"))
        return self._install_modrinth(job, name, project_id, "plugins")

    def install_mod(self, job, name, project_id):
        m = self.meta(name)
        if m.get("type") != "fabric":
            raise RuntimeError(tr("只有 Fabric 伺服器能裝模組（Paper / Purpur 請裝插件）"))
        return self._install_modrinth(job, name, project_id, "mods")

    def _install_modrinth(self, job, name, project_id, what):
        m = self.meta(name)
        mc = m["mc_version"]
        loaders = loaders_for(m.get("type"))
        tname = tr(TYPE_NAMES.get(m.get("type"), ""))
        d = self._dir_for(name, what)
        os.makedirs(d, exist_ok=True)
        idx_path = os.path.join(d, MOD_INDEX)
        idx = read_json(idx_path) or {}
        installed, skipped = [], []

        def inst(pid, top):
            if pid in idx and os.path.exists(os.path.join(d, idx[pid]["file"])):
                return
            v = modrinth_best_version(pid, mc, loaders)
            proj = http_json(f"{MODRINTH}/project/{pid}")
            if not v:
                if top:
                    raise RuntimeError(tr("「{0}」沒有支援 {1} {2} 的版本", proj.get('title', pid), tname, mc))
                skipped.append(proj.get("title", pid))
                return
            if what == "mods" and proj.get("server_side") == "unsupported":
                if top:
                    raise RuntimeError(tr("「{0}」是純客戶端模組，裝在伺服器上沒有用", proj.get('title')))
                return
            f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
            job.update(tr("下載 {0}…", proj.get('title')))
            download(f["url"], os.path.join(d, f["filename"]), job, tr("下載 {0}", proj.get('title')))
            idx[pid] = {"file": f["filename"], "title": proj.get("title"), "version": v.get("version_number"),
                        "client_side": proj.get("client_side"), "server_side": proj.get("server_side")}
            write_json(idx_path, idx)
            installed.append(proj.get("title"))
            for dep in v.get("dependencies", []):
                if dep.get("dependency_type") == "required" and dep.get("project_id"):
                    inst(dep["project_id"], False)

        inst(project_id, True)
        if what == "mods":
            self.client_pack_refresh(name)
        return {"installed": installed, "skipped": skipped}

    # ---- Modrinth 模組包
    def install_modpack(self, job, name, project_id, ram_mb=6144, eula=False):
        job.update(tr("讀取模組包資訊…"))
        proj = http_json(f"{MODRINTH}/project/{project_id}")
        v = modrinth_best_version(project_id, None, "fabric")
        if not v:
            raise RuntimeError(tr("「{0}」沒有 Fabric 版本（目前只支援 Fabric 模組包）", proj.get('title')))
        f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
        mr = os.path.join(DIRS["cache"], "pack.mrpack")
        download(f["url"], mr, job, tr("下載模組包"))
        return self.install_mrpack(job, mr, name or proj.get("title"), ram_mb, eula,
                                   {"title": proj.get("title"), "slug": proj.get("slug"), "version": v.get("version_number")})

    def install_mrpack(self, job, mr, name, ram_mb=6144, eula=False, info=None):
        """用 .mrpack 檔建立伺服器（Modrinth 下載的或使用者自己的）。"""
        with zipfile.ZipFile(mr) as z:
            idx = json.loads(z.read("modrinth.index.json").decode("utf-8"))
            deps = idx.get("dependencies", {})
            mc = deps.get("minecraft")
            if not mc or "fabric-loader" not in deps:
                raise RuntimeError(tr("這個模組包不是 Fabric 的，目前只支援 Fabric"))
            info = info or {"title": idx.get("name"), "slug": "", "version": idx.get("versionId")}
            name = slug(name or idx.get("name") or "modpack")
            self.create(job, name, "fabric", mc, ram_mb, eula=eula, loader_version=deps.get("fabric-loader"))
            sdir = self.path(name)
            try:
                files = [x for x in idx.get("files", []) if (x.get("env") or {}).get("server") != "unsupported"]
                mod_idx = {}
                for i, x in enumerate(files):
                    rel = x["path"].replace("\\", "/")
                    dst = os.path.normpath(os.path.join(sdir, rel))
                    if not dst.startswith(os.path.abspath(sdir) + os.sep):
                        continue  # 防止路徑跳出伺服器資料夾
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    job.update(tr("下載模組 {0}/{1}：{2}", i + 1, len(files), os.path.basename(rel)), (i + 1) * 100 / max(1, len(files)))
                    download(x["downloads"][0], dst)
                    want = (x.get("hashes") or {}).get("sha1")
                    if want and sha1_file(dst) != want:
                        raise RuntimeError(tr("{0} 下載不完整，請再試一次", os.path.basename(rel)))
                    m = re.search(r"cdn\.modrinth\.com/data/([A-Za-z0-9]+)/", x["downloads"][0])
                    if m and rel.startswith("mods/"):
                        mod_idx[m.group(1)] = {"file": os.path.basename(rel), "title": os.path.splitext(os.path.basename(rel))[0]}
                job.update(tr("套用模組包設定檔…"))
                for prefix in ("overrides/", "server-overrides/"):
                    for n in z.namelist():
                        if n.startswith(prefix) and not n.endswith("/"):
                            rel = n[len(prefix):]
                            dst = os.path.normpath(os.path.join(sdir, rel))
                            if not dst.startswith(os.path.abspath(sdir) + os.sep):
                                continue
                            os.makedirs(os.path.dirname(dst), exist_ok=True)
                            with z.open(n) as src, open(dst, "wb") as out:
                                shutil.copyfileobj(src, out)
                if mod_idx:
                    write_json(os.path.join(sdir, "mods", MOD_INDEX), mod_idx)
                m = self.meta(name)
                m.update(modpack=info)
                self.save_meta(name, m)
            except Exception:
                shutil.rmtree(sdir, ignore_errors=True)
                raise
        return name

    # ---- 玩家管理
    def _pfile(self, name, fn):
        return os.path.join(self.path(name), fn)

    def players_info(self, name):
        r = lambda fn: read_json(self._pfile(name, fn), []) or []
        p = self.procs.get(name)
        online = sorted(p.players) if p and p.alive() else []
        known = {}
        for u in r("usercache.json"):
            known[u.get("name", "").lower()] = u.get("name")
        return {"online": online,
                "ops": [o.get("name") for o in r("ops.json")],
                "whitelist": [o.get("name") for o in r("whitelist.json")],
                "banned": [{"name": o.get("name"), "reason": o.get("reason", "")} for o in r("banned-players.json")],
                "known": sorted(known.values(), key=str.lower),
                "whitelist_on": read_props(self.props_path(name)).get("white-list") == "true",
                "running": self.status(name) == "running"}

    def player_action(self, name, action, player, reason=""):
        player = player.strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{1,16}", player):
            raise RuntimeError(tr("玩家名稱只能有英文、數字、底線，最多 16 個字"))
        cmds = {"op": f"op {player}", "deop": f"deop {player}", "kick": f"kick {player} {reason or tr("被管理員踢出")}",
                "ban": f"ban {player} {reason or tr("被管理員封鎖")}", "pardon": f"pardon {player}",
                "whitelist_add": f"whitelist add {player}", "whitelist_remove": f"whitelist remove {player}"}
        if action not in cmds:
            raise RuntimeError(tr("未知動作"))
        if self.status(name) == "running":
            self.command(name, cmds[action])
            return "sent"
        if action == "kick":
            raise RuntimeError(tr("伺服器沒開，不能踢人"))
        # 伺服器沒開：直接改 json 檔
        files = {"op": "ops.json", "deop": "ops.json", "ban": "banned-players.json", "pardon": "banned-players.json",
                 "whitelist_add": "whitelist.json", "whitelist_remove": "whitelist.json"}
        path = self._pfile(name, files[action])
        data = read_json(path, []) or []
        data = [d for d in data if d.get("name", "").lower() != player.lower()]
        if action in ("op", "ban", "whitelist_add"):
            uid, real = self._lookup_uuid(name, player)
            entry = {"uuid": uid, "name": real}
            if action == "op":
                entry.update(level=4, bypassesPlayerLimit=False)
            if action == "ban":
                entry.update(created=dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z"),
                             source=tr(APP_NAME), expires="forever", reason=reason or tr("被管理員封鎖"))
            data.append(entry)
        write_json(path, data)
        return "saved"

    # ---- 預設 OP 名單（建立新伺服器時自動套用）
    def default_ops(self):
        return self.cfg.get("default_ops") or []

    def add_default_op(self, player):
        player = (player or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{1,16}", player):
            raise RuntimeError(tr("玩家名稱只能有英文、數字、底線，最多 16 個字"))
        ops = [o for o in self.default_ops() if o["name"].lower() != player.lower()]
        uid, real = self._mojang_uuid(player)
        self.cfg.set("default_ops", ops + [{"uuid": uid, "name": real}])
        return self.default_ops()

    def remove_default_op(self, player):
        self.cfg.set("default_ops", [o for o in self.default_ops() if o["name"].lower() != player.lower()])
        return self.default_ops()

    def save_ops_as_default(self, name):
        """把這台伺服器目前的 OP 存成預設名單。"""
        online = read_props(self.props_path(name)).get("online-mode", "true") != "false"
        ops = []
        for o in read_json(self._pfile(name, "ops.json"), []) or []:
            if online:
                ops.append({"uuid": o["uuid"], "name": o["name"]})
            else:                       # 離線模式的 UUID 不是正版的，要重新查
                uid, real = self._mojang_uuid(o["name"])
                ops.append({"uuid": uid, "name": real})
        if not ops:
            raise RuntimeError(tr("這台伺服器目前沒有 OP"))
        self.cfg.set("default_ops", ops)
        return ops

    def apply_default_ops(self, name):
        """把預設名單加進伺服器（只加不刪），回傳這次新加的人。"""
        have = {o.get("name", "").lower() for o in read_json(self._pfile(name, "ops.json"), []) or []}
        todo = [o for o in self.default_ops() if o["name"].lower() not in have]
        if not todo:
            return []
        st = self.status(name)
        if st == "running":
            for o in todo:
                self.command(name, f"op {o['name']}")
        elif st != "stopped":
            raise RuntimeError(tr("伺服器正在啟動或關閉，等一下再試"))
        else:
            online = read_props(self.props_path(name)).get("online-mode", "true") != "false"
            data = read_json(self._pfile(name, "ops.json"), []) or []
            for o in todo:
                uid = o["uuid"] if online else self._lookup_uuid(name, o["name"])[0]
                data.append({"uuid": uid, "name": o["name"], "level": 4, "bypassesPlayerLimit": False})
            write_json(self._pfile(name, "ops.json"), data)
        return [o["name"] for o in todo]

    def seed_default_ops(self):
        """第一次使用：把「每一台伺服器都是 OP」的人放進預設名單。"""
        if self.cfg.get("default_ops") is not None:
            return
        lists = [read_json(self._pfile(s["name"], "ops.json"), []) or [] for s in self.list()
                 if read_props(self.props_path(s["name"])).get("online-mode", "true") != "false"]
        common = [o for o in (lists[0] if lists else [])
                  if all(any(x.get("uuid") == o.get("uuid") for x in l) for l in lists)]
        self.cfg.set("default_ops", [{"uuid": o["uuid"], "name": o["name"]} for o in common])

    def _lookup_uuid(self, name, player):
        for u in read_json(self._pfile(name, "usercache.json"), []) or []:
            if u.get("name", "").lower() == player.lower():
                return u["uuid"], u["name"]
        if read_props(self.props_path(name)).get("online-mode", "true") == "false":
            h = hashlib.md5(("OfflinePlayer:" + player).encode()).digest()
            b = bytearray(h)
            b[6] = (b[6] & 0x0F) | 0x30
            b[8] = (b[8] & 0x3F) | 0x80
            return str(uuid.UUID(bytes=bytes(b))), player
        return self._mojang_uuid(player)

    @staticmethod
    def _mojang_uuid(player):
        try:
            j = http_json(f"https://api.mojang.com/users/profiles/minecraft/{player}")
        except Exception:
            raise RuntimeError(tr("找不到正版玩家「{0}」，請確認名稱", player))
        raw = j["id"]
        return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}", j["name"]

    # ---- 升級版本
    def upgrade_targets(self, name):
        m = self.meta(name)
        order = [v["id"] for v in self.versions.list(False)["versions"]]  # 新 -> 舊
        if m["mc_version"] not in order:
            return {"current": m["mc_version"], "newer": order[:10]}
        i = order.index(m["mc_version"])
        newer = order[:i]
        t = m.get("type")
        if t in PLUGIN_TYPES:
            try:
                sup = set(self.versions.paper_versions() if t == "paper" else self.versions.purpur_versions())
                newer = [v for v in newer if v in sup]
            except Exception:
                pass
        return {"current": m["mc_version"], "newer": newer}

    def upgrade(self, job, name, new_mc):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("升級前請先關掉伺服器"))
        m = self.meta(name)
        old = m["mc_version"]
        if new_mc not in self.upgrade_targets(name)["newer"]:
            raise RuntimeError(tr("只能升級到比較新的版本（Minecraft 地圖不能降版）"))
        sdir = self.path(name)
        report = {"from": old, "to": new_mc, "updated_mods": [], "disabled_mods": []}
        lvl = self.level_dir(name)
        if os.path.exists(os.path.join(lvl, "level.dat")):
            job.update(tr("先備份地圖…"))
            self._backup(job, name, tr("{0}（升級到 {1} 前的備份）", name, new_mc))
        info = self.versions.info(new_mc)
        jar = os.path.join(sdir, "server.jar")
        t = m.get("type")
        fetched = self._fetch_jar(job, t, new_mc, jar)
        m.update(loader=fetched["loader"], build=fetched.get("build"), channel=fetched.get("channel"))
        van = os.path.join(sdir, "server.vanilla.jar")
        if os.path.exists(van):
            os.remove(van)
        what = "mods" if t == "fabric" else "plugins" if t in PLUGIN_TYPES else None
        if what:
            # 模組 / 插件更新
            d = self._dir_for(name, what)
            idx_path = os.path.join(d, MOD_INDEX)
            idx = read_json(idx_path) or {}
            off = os.path.join(sdir, tr("{0}-停用（沒有新版）", what))
            for pid, ent in list(idx.items()):
                job.update(tr("更新 {0}…", ent.get('title')))
                cur_file = os.path.join(d, ent["file"])
                v = None
                try:
                    v = modrinth_best_version(pid, new_mc, loaders_for(t))
                except Exception:
                    pass
                if v:
                    f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
                    if f["filename"] != ent["file"]:
                        download(f["url"], os.path.join(d, f["filename"]), job, tr("下載 {0}", ent.get('title')))
                        if os.path.exists(cur_file):
                            os.remove(cur_file)
                    idx[pid] = {**ent, "file": f["filename"], "version": v.get("version_number")}
                    report["updated_mods"].append(ent.get("title"))
                else:
                    os.makedirs(off, exist_ok=True)
                    if os.path.exists(cur_file):
                        shutil.move(cur_file, os.path.join(off, ent["file"]))
                    idx.pop(pid)
                    report["disabled_mods"].append(ent.get("title"))
            if idx or os.path.exists(idx_path):
                write_json(idx_path, idx)
            manual = [a["name"] for a in self.list_addons(name, what) if not a.get("title") and a["name"].endswith(".jar")]
            report["manual_mods"] = manual
        new_java = java_for(info["java"])
        ensure_java(new_java, job)
        m.update(mc_version=new_mc, java=new_java, upgraded_at=now_str())
        self.save_meta(name, m)
        self.client_pack_refresh(name)
        return report

    # ---- 換伺服器種類（原版 / Fabric / Paper / Purpur）
    def convert(self, job, name, to):
        if self.status(name) != "stopped":
            raise RuntimeError(tr("請先關掉伺服器"))
        m = self.meta(name)
        mc = m["mc_version"]
        sdir = self.path(name)
        jar = os.path.join(sdir, "server.jar")
        frm = m.get("type")
        if to == frm:
            return name
        if to not in TYPE_NAMES:
            raise RuntimeError(tr("未知類型"))
        if not self.versions.server_supported(to, mc):
            raise RuntimeError(tr("{0} 還不支援 {1}", tr(TYPE_NAMES[to]), mc))
        lvl = self.level_dir(name)
        if os.path.exists(os.path.join(lvl, "level.dat")):
            job.update(tr("先備份地圖…"))
            self._backup(job, name, tr("{0}（換成 {1} 前的備份）", name, tr(TYPE_NAMES[to])))
        if frm in PLUGIN_TYPES and to not in PLUGIN_TYPES:
            job.update(tr("整理地圖資料夾（地獄、終界搬回 world）…"))
            self._merge_split_world(name)
        van = os.path.join(sdir, "server.vanilla.jar")
        if to == "vanilla" and os.path.exists(van):
            os.replace(van, jar)
            fetched = {"loader": None, "build": None, "channel": "STABLE"}
        else:
            fetched = self._fetch_jar(job, to, mc, jar)
            if os.path.exists(van):
                os.remove(van)
        if to == "fabric":
            os.makedirs(os.path.join(sdir, "mods"), exist_ok=True)
        if to in PLUGIN_TYPES:
            os.makedirs(os.path.join(sdir, "plugins"), exist_ok=True)
        m.update(type=to, loader=fetched["loader"], build=fetched.get("build"), channel=fetched.get("channel"),
                 converted_at=now_str())
        m.pop("gamerule_style", None)
        self.save_meta(name, m)
        return name


# ---------------------------------------------------------------- Modrinth
MODRINTH = "https://api.modrinth.com/v2"
CHUNKY_ID = "fALzjamp"
MOD_INDEX = ".mcst-index.json"


def modrinth_search(query, kind, mc=None, offset=0, server_type=None):
    """kind: mod（Fabric、伺服器能用的）、plugin（Paper/Purpur）、modpack 或 datapack"""
    facets = []
    if kind == "plugin":
        facets += [["project_type:plugin"], [f"categories:{x}" for x in loaders_for(server_type or "paper")]]
    elif kind == "mod":
        facets += [["project_type:mod"], ["categories:fabric"], ["server_side:required", "server_side:optional"]]
    elif kind == "modpack":
        facets += [["project_type:modpack"], ["categories:fabric"], ["server_side:required", "server_side:optional"]]
    else:
        facets += [["categories:datapack"]]
    if mc:
        facets.append([f"versions:{mc}"])
    q = urllib.parse.urlencode({"query": query or "", "limit": 20, "offset": int(offset),
                                "index": "relevance" if query else "downloads", "facets": json.dumps(facets)})
    res = http_json(f"{MODRINTH}/search?{q}")
    return {"total": res.get("total_hits", 0), "hits": [
        {"id": h["project_id"], "slug": h.get("slug"), "title": h.get("title"), "desc": h.get("description"),
         "downloads": h.get("downloads", 0), "icon": h.get("icon_url"), "author": h.get("author"),
         "client_side": h.get("client_side"), "server_side": h.get("server_side")} for h in res.get("hits", [])]}


def loaders_for(kind):
    return {"fabric": ["fabric"], "paper": ["paper", "spigot", "bukkit"],
            "purpur": ["purpur", "paper", "spigot", "bukkit"]}.get(kind, [kind])


def modrinth_best_version(pid, mc, loader):
    params = {"loaders": json.dumps(loader if isinstance(loader, list) else [loader])}
    if mc:
        params["game_versions"] = json.dumps([mc])
    vs = http_json(f"{MODRINTH}/project/{pid}/version?" + urllib.parse.urlencode(params))
    if not vs:
        return None
    rel = [v for v in vs if v.get("version_type") == "release"]
    return (rel or vs)[0]


def modrinth_datapack_to_library(job, packs, pid, mc=None):
    proj = http_json(f"{MODRINTH}/project/{pid}")
    v = modrinth_best_version(pid, mc, "datapack")
    if not v:
        raise RuntimeError(tr("「{0}」沒有{1}資料包版本", proj.get('title'), (' ' + mc + tr(" 的")) if mc else ''))
    f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
    tmpdir = tempfile.mkdtemp(dir=DIRS["cache"])
    try:
        path = os.path.join(tmpdir, slug(proj.get("title") or f["filename"]) + ".zip")
        download(f["url"], path, job, tr("下載 {0}", proj.get('title')))
        new_id = packs.add(path)
        info_p = os.path.join(DIRS["datapacks"], new_id, "info.json")
        info = read_json(info_p)
        info.update(label=proj.get("title"), source=tr("Modrinth：{0} {1}", proj.get('slug'), v.get('version_number')),
                    game_versions=v.get("game_versions", [])[-6:])
        if proj.get("description") and not info.get("description"):
            info["description"] = proj["description"]
        write_json(info_p, info)
        return proj.get("title")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 材質包
def resource_pack_sha1(job, url):
    tmp = os.path.join(DIRS["cache"], "rp_check.zip")
    download(url, tmp, job, tr("下載材質包以計算 SHA1"))
    try:
        with zipfile.ZipFile(tmp) as z:
            if not any(n.endswith("pack.mcmeta") for n in z.namelist()):
                raise RuntimeError(tr("這個連結下載到的檔案不是材質包（找不到 pack.mcmeta）"))
        return sha1_file(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------- 材質包自動變成連結（Tailscale Funnel）
FUNNEL_PATH = "/packs"
PACK_PORT = 25580
_pack_server = {"srv": None}
INFO = {"enabled": lambda: False, "provider": None, "html": ""}


def start_pack_server():
    """在 127.0.0.1 開一個只提供 resourcepacks 資料夾檔案的小型 HTTP 伺服器（不列目錄）。"""
    if _pack_server["srv"]:
        return PACK_PORT
    import http.server

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=DIRS["resourcepacks"], **kw)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html", "/info.json"):
                if not INFO["enabled"]():
                    return self.send_error(404)
                if path == "/info.json":
                    body = json.dumps(INFO["provider"](), ensure_ascii=False).encode("utf-8")
                    ctype = "application/json; charset=utf-8"
                else:
                    body = INFO["html"].encode("utf-8")
                    ctype = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            # Funnel 可能會、也可能不會去掉 /packs 前綴，兩種都接受
            if not (path.startswith(FUNNEL_PATH + "/") or re.fullmatch(r"/(rp-[0-9a-f]{10}\.zip|pack-[0-9a-f]{10}\.mrpack)", path)):
                return self.send_error(404)
            return super().do_GET()

        def translate_path(self, path):
            if path.startswith(FUNNEL_PATH + "/"):
                path = path[len(FUNNEL_PATH):]
            return super().translate_path(path)

        def list_directory(self, path):
            self.send_error(404)
            return None

        def log_message(self, *a):
            pass

    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", PACK_PORT), H)
    except OSError:
        return PACK_PORT   # 已經有開服工具在提供（同一個資料夾），不用再開
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _pack_server["srv"] = srv
    return PACK_PORT


def _ts(*args, timeout=10):
    r = subprocess.run([TAILSCALE_EXE, *args], capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def funnel_status():
    if not os.path.exists(TAILSCALE_EXE):
        return {"installed": False, "on": False}
    try:
        dns = json.loads(_ts("status", "--json")).get("Self", {}).get("DNSName", "").rstrip(".")
    except Exception:
        dns = ""
    try:
        st = _ts("funnel", "status")
    except Exception:
        st = ""
    on = "Funnel on" in st and FUNNEL_PATH in st and str(PACK_PORT) in st
    root_on = "Funnel on" in st and bool(re.search(r"\|-- / +proxy http://127\.0\.0\.1:" + str(PACK_PORT), st))
    return {"installed": True, "on": on, "root_on": root_on, "dns": dns,
            "base": f"https://{dns}{FUNNEL_PATH}/" if dns else None,
            "site": f"https://{dns}/" if dns else None}


def funnel_setup(mount=FUNNEL_PATH):
    """開啟 Funnel（mount 是公開網址的路徑）；如果 tailnet 還沒允許，回傳要使用者點的網址。"""
    st = funnel_status()
    if not st["installed"]:
        raise RuntimeError(tr("這台電腦還沒裝 Tailscale"))
    start_pack_server()
    key = "on" if mount == FUNNEL_PATH else "root_on"
    if st[key]:
        return {"ok": True, "base": st["base"], "site": st["site"]}
    out_path = os.path.join(DIRS["cache"], "funnel.out")
    with open(out_path, "w", encoding="utf-8") as f:
        proc = subprocess.Popen([TAILSCALE_EXE, "funnel", "--bg", "--set-path", mount,
                                 f"http://127.0.0.1:{PACK_PORT}"],
                                stdout=f, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
    for _ in range(20):
        time.sleep(0.5)
        txt = open(out_path, encoding="utf-8", errors="ignore").read()
        m = re.search(r"https://login\.tailscale\.com/\S+", txt)
        if m:
            return {"ok": False, "enable_url": m.group(0)}
        if proc.poll() is not None:
            break
    st = funnel_status()
    if st[key]:
        return {"ok": True, "base": st["base"], "site": st["site"]}
    raise RuntimeError(tr("Funnel 沒有成功開啟：") + open(out_path, encoding="utf-8", errors="ignore").read()[-300:])


def host_resource_pack(job, src):
    """把本機的材質包放進 resourcepacks 資料夾，回傳公開網址和 SHA1。"""
    job.update(tr("檢查材質包…"))
    with tempfile.TemporaryDirectory(dir=DIRS["cache"]) as tmp:
        if os.path.isfile(src):
            try:
                with zipfile.ZipFile(src) as z:
                    z.extractall(tmp)
            except zipfile.BadZipFile:
                raise RuntimeError(tr("這不是 zip 檔"))
            base = tmp
        else:
            base = src
        root = _find_pack_root(base)
        if not root:
            raise RuntimeError(tr("找不到 pack.mcmeta，不像是材質包"))
        if not os.path.isdir(os.path.join(root, "assets")):
            raise RuntimeError(tr("沒有 assets 資料夾，可能是資料包而不是材質包"))
        out = os.path.join(DIRS["cache"], "rp_build.zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for dp, _, fns in os.walk(root):
                for fn in fns:
                    full = os.path.join(dp, fn)
                    z.write(full, os.path.relpath(full, root))
    sha = sha1_file(out)
    name = f"rp-{sha[:10]}.zip"
    os.replace(out, os.path.join(DIRS["resourcepacks"], name))
    job.update(tr("開啟公開連結…"))
    f = funnel_setup()
    if not f.get("ok"):
        return {"need_enable": f["enable_url"], "file": name, "sha1": sha}
    return {"url": f["base"] + name, "sha1": sha, "file": name}


# ---------------------------------------------------------------- 連線
def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith(("127.", "169.254.", "172.")) or ip.startswith("172.16."):
                ips.add(ip)
    except Exception:
        pass
    primary = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        primary = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    ordered = ([primary] if primary else []) + sorted(i for i in ips if i != primary and not i.startswith("100."))
    return ordered


def tailscale_status():
    if not os.path.exists(TAILSCALE_EXE):
        return {"installed": False}
    try:
        out = subprocess.run([TAILSCALE_EXE, "ip", "-4"], capture_output=True, text=True, timeout=8,
                             creationflags=CREATE_NO_WINDOW)
        ip = out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else None
        st = subprocess.run([TAILSCALE_EXE, "status", "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                            creationflags=CREATE_NO_WINDOW)
        name = None
        if st.returncode == 0:
            try:
                name = json.loads(st.stdout).get("Self", {}).get("DNSName", "").rstrip(".") or None
            except Exception:
                pass
        return {"installed": True, "ip": ip, "dns": name, "running": ip is not None}
    except Exception as e:
        return {"installed": True, "ip": None, "running": False, "error": str(e)}


# playit v2：真正連線的是背景服務 playitd；預設的 named pipe 是給系統服務用的，
# 一般權限會被拒絕，所以用自己的 pipe 名稱，CLI 和 daemon 都指定同一個。
PLAYIT_REL = "https://github.com/playit-cloud/playit-agent/releases/latest/download/"
PLAYIT_PIPE = r"\\.\pipe\playitd-mcst"
PLAYIT_DATA = os.path.join(DIRS["tools"], "playit-data")
PLAYIT_SECRET = os.path.join(PLAYIT_DATA, "playit.toml")


def _playit_exe(kind):
    name = {"cli": "playit-windows-x86_64-signed.exe", "daemon": "playitd-windows-x86_64-signed.exe"}[kind]
    return os.path.join(DIRS["tools"], name)


def playit_path():
    return _playit_exe("daemon")


def ensure_playit(job=None):
    os.makedirs(PLAYIT_DATA, exist_ok=True)
    for kind in ("cli", "daemon"):
        p = _playit_exe(kind)
        if not os.path.exists(p):
            download(PLAYIT_REL + os.path.basename(p), p, job, tr("下載 playit.gg"))
    return True


def _playit_cli(*args, timeout=10):
    r = subprocess.run([_playit_exe("cli"), "--socket-path", PLAYIT_PIPE, *args], capture_output=True,
                       timeout=timeout, creationflags=CREATE_NO_WINDOW)
    return (r.stdout + r.stderr).decode("utf-8", "replace")


def playit_status():
    """回傳 {installed, running, claimed, phase, raw}"""
    if not (os.path.exists(_playit_exe("cli")) and os.path.exists(_playit_exe("daemon"))):
        return {"installed": False, "running": False, "claimed": False}
    try:
        out = _playit_cli("status", timeout=8)
    except Exception as e:
        return {"installed": True, "running": False, "claimed": os.path.exists(PLAYIT_SECRET), "raw": str(e)}
    running = "Phase:" in out
    phase = (re.search(r"Phase:\s*(.+)", out) or [None, ""])[1].strip()
    claimed = bool(re.search(r"Secret configured:\s*true", out)) or (not running and os.path.exists(PLAYIT_SECRET))
    return {"installed": True, "running": running, "claimed": claimed, "phase": phase, "raw": out[-1500:]}


def playit_start_daemon(job=None):
    ensure_playit(job)
    if playit_status().get("running"):
        return True
    log = os.path.join(PLAYIT_DATA, "playitd.log")
    subprocess.Popen([_playit_exe("daemon"), "--secret-path", PLAYIT_SECRET, "--log-path", log,
                      "--socket-path", PLAYIT_PIPE], cwd=PLAYIT_DATA, creationflags=CREATE_NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    for _ in range(20):
        time.sleep(0.5)
        if playit_status().get("running"):
            return True
    raise RuntimeError(tr("playit 背景服務沒有成功啟動"))


_claim = {"proc": None, "url": None}


def playit_begin_claim(job=None):
    """開始綁定帳號，回傳要在瀏覽器打開的網址。"""
    playit_start_daemon(job)
    if playit_status().get("claimed"):
        return None
    out_path = os.path.join(PLAYIT_DATA, "setup.out")
    if _claim["proc"] is None or _claim["proc"].poll() is not None:
        f = open(out_path, "w", encoding="utf-8")
        _claim["proc"] = subprocess.Popen([_playit_exe("cli"), "--socket-path", PLAYIT_PIPE, "--stdout", "setup"],
                                          stdout=f, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
    for _ in range(30):
        time.sleep(0.5)
        try:
            m = re.search(r"https://playit\.gg/claim/\w+", open(out_path, encoding="utf-8", errors="ignore").read())
        except OSError:
            m = None
        if m:
            _claim["url"] = m.group(0)
            return _claim["url"]
    raise RuntimeError(tr("拿不到 playit 的綁定網址"))


def playit_stop_daemon():
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/IM", "playitd-windows-x86_64-signed.exe"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)


def playit_running():
    return playit_status().get("running", False)


def public_ip():
    try:
        req = urllib.request.Request("https://api.ipify.org", headers=UA)
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read().decode().strip()
    except Exception:
        return None
