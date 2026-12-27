"""MC 開服工具 - 視窗程式進入點（pywebview）"""
import hmac
import http.server
import json
import os
import secrets
import socket
import subprocess
import time
import urllib.parse
import sys
import threading
import webbrowser

import webview

import backend as B
import extras as X
import i18n
from i18n import tr, tr_all
from version import VERSION


def resource(rel):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


REMOTE_PORT = 25570   # 在防火牆「私人網路」規則允許的 25565-25575 範圍內


class RemoteServer:
    """手機遠端控制：只綁在 Tailscale IP 上，而且要帶正確的 token。"""

    def __init__(self, api):
        self.api = api
        self.srv = None
        self.ip = None
        self.lock = threading.Lock()

    def token(self):
        t = self.api._cfg.get("remote_token")
        if not t:
            t = secrets.token_urlsafe(18)
            self.api._cfg.set("remote_token", t)
        return t

    def url(self):
        return f"http://{self.ip}:{REMOTE_PORT}/?t={self.token()}" if self.srv else None

    def ensure(self):
        with self.lock:
            want = self.api._cfg.get("remote_enabled", True)
            if not want:
                self.stop()
                return
            ip = B.tailscale_status().get("ip")
            if self.srv and ip == self.ip:
                return
            self.stop()
            if not ip:
                return
            self.srv = http.server.ThreadingHTTPServer((ip, REMOTE_PORT), self._handler())
            self.ip = ip
            threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        if self.srv:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            except Exception:
                pass
        self.srv = None

    def loop(self):
        while True:
            try:
                self.ensure()
            except Exception:
                pass
            time.sleep(30)

    def _handler(self):
        rs = self
        sm = self.api._servers
        raw_page = open(resource("ui/remote.html"), encoding="utf-8").read()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json; charset=utf-8"):
                if not isinstance(body, bytes):
                    body = (json.dumps(body, ensure_ascii=False) if ctype.startswith("application/json") else body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _auth(self, q):
                t = (q.get("t") or [""])[0] or self.headers.get("X-Token", "")
                return hmac.compare_digest(t, rs.token())

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if not self._auth(q):
                    return self._send(403, tr("<h3>連結無效（密碼不對）。請在開服工具的「連線」分頁重新掃 QR code。</h3>"),
                                      "text/html; charset=utf-8")
                try:
                    if u.path == "/":
                        return self._send(200, i18n.localize_html(raw_page), "text/html; charset=utf-8")
                    if u.path == "/api/servers":
                        return self._send(200, sm.list())
                    if u.path == "/api/log":
                        return self._send(200, sm.log(q["name"][0], int((q.get("since") or ["0"])[0])))
                    return self._send(404, {"error": "not found"})
                except Exception as e:
                    return self._send(400, {"error": str(e)})

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if not self._auth(q):
                    return self._send(403, {"error": "forbidden"})
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(n) or b"{}")
                    name = body.get("name")
                    if u.path == "/api/start":
                        rs.api._jobs.start(tr("啟動 {0}", name), sm.start, name)
                        return self._send(200, {"ok": True})
                    if u.path == "/api/stop":
                        threading.Thread(target=sm.stop, args=(name,), daemon=True).start()
                        return self._send(200, {"ok": True})
                    if u.path == "/api/cmd":
                        sm.command(name, body.get("cmd", ""))
                        return self._send(200, {"ok": True})
                    return self._send(404, {"error": "not found"})
                except Exception as e:
                    return self._send(400, {"error": str(e)})
        return H


class Api:
    def __init__(self):
        self._cfg = B.Config()
        self._versions = B.Versions()
        self._library = B.WorldLibrary()
        self._packs = B.DatapackLibrary()
        self._servers = B.ServerManager(self._cfg, self._versions, self._library, self._packs)
        self._jobs = B.Jobs()
        self._extras = X.Extras(self._cfg, self._servers, self._library, self._packs)
        self._quit = None
        self._on_lang = None
        self._remote = RemoteServer(self)
        self._window = None

    # ------------------------------------------------ 通用
    def _ok(self, data=None):
        return {"ok": True, "data": data}

    def _wrap(self, fn, *a, **kw):
        try:
            return self._ok(fn(*a, **kw))
        except Exception as e:
            return {"ok": False, "error": str(e) or e.__class__.__name__}

    def info(self):
        return self._ok({"root": B.ROOT, "app": tr(B.APP_NAME), "prop_fields": tr_all(B.PROP_FIELDS),
                         "lang": i18n.get_lang(), "langs": i18n.LANGS,
                         "config": self._cfg.data, "javas": B.installed_javas(), "version": VERSION,
                         "needs_setup": not self._cfg.get("setup_done") and not self._servers.list()})

    def set_language(self, lang):
        """換語言。回傳要改開的頁面，介面自己重新載入，伺服器不受影響。"""
        def go():
            if lang not in i18n.LANGS:
                raise RuntimeError(tr("未知設定"))
            i18n.set_lang(lang)
            self._cfg.set("language", lang)
            page = os.path.basename(ui_page())
            if self._on_lang:
                self._on_lang()
            return page
        return self._wrap(go)

    def job(self, jid):
        return self._ok(self._jobs.get(jid))

    def active_jobs(self):
        return self._ok(self._jobs.active())

    def open_folder(self, kind, name=None):
        def go():
            if kind == "server":
                p = self._servers.path(name)
            elif kind == "pack":
                p = os.path.join(B.DIRS["datapacks"], name)
            elif kind == "root":
                p = B.ROOT
            else:
                p = B.DIRS[kind]
            os.startfile(p)
        return self._wrap(go)

    def open_url(self, url):
        webbrowser.open(url)
        return self._ok()

    def pick_files(self, kind="any", multiple=True, folder=False):
        types = {
            "zip": (tr("壓縮檔 (*.zip)"), tr("所有檔案 (*.*)")),
            "jar": (tr("模組 (*.jar)"), tr("所有檔案 (*.*)")),
            "datapack": (tr("資料包 (*.zip)"), tr("所有檔案 (*.*)")),
            "any": (tr("所有檔案 (*.*)"),),
            "drop": (tr("模組地圖資料包 (*.jar;*.zip;*.mrpack)"), tr("所有檔案 (*.*)")),
        }[kind]
        FD = getattr(webview, "FileDialog", None)
        if folder:
            mode = FD.FOLDER if FD else webview.FOLDER_DIALOG
            res = self._window.create_file_dialog(mode)
        else:
            mode = FD.OPEN if FD else webview.OPEN_DIALOG
            res = self._window.create_file_dialog(mode, allow_multiple=multiple, file_types=types)
        return self._ok(list(res) if res else [])

    def save_file(self, default_name):
        FD = getattr(webview, "FileDialog", None)
        mode = FD.SAVE if FD else webview.SAVE_DIALOG
        res = self._window.create_file_dialog(mode, save_filename=default_name, file_types=(tr("壓縮檔 (*.zip)"),))
        if isinstance(res, (list, tuple)):
            res = res[0] if res else None
        return self._ok(res)

    # ------------------------------------------------ 設定
    def set_config(self, key, value):
        return self._wrap(self._cfg.set, key, value)

    # ------------------------------------------------ 版本
    def list_versions(self, snapshots=False):
        return self._wrap(self._versions.list, snapshots)

    def fabric_supported(self, mc):
        return self._ok(self._versions.fabric_supported(mc))

    def java_needed(self, mc):
        return self._wrap(lambda: B.java_for(self._versions.info(mc)["java"]))

    # ------------------------------------------------ 伺服器
    def list_servers(self):
        return self._wrap(self._servers.list)

    def create_server(self, opts):
        if opts.get("eula"):
            self._cfg.set("eula_accepted", True)
        jid = self._jobs.start(tr("建立伺服器 {0}", opts.get('name')), self._servers.create,
                              opts["name"], opts["kind"], opts["mc"], opts.get("ram_mb", 4096),
                              opts.get("world_mode", "new"), opts.get("world_ref"), opts.get("seed", ""),
                              opts.get("props"), bool(opts.get("eula")), opts.get("datapacks") or [])
        return self._ok(jid)

    def accept_eula(self, name):
        def go():
            with open(os.path.join(self._servers.path(name), "eula.txt"), "w", encoding="utf-8") as f:
                f.write(tr("# 使用者在工具裡勾選同意 https://aka.ms/MinecraftEULA\neula=true\n"))
            self._cfg.set("eula_accepted", True)
        return self._wrap(go)

    def start_server(self, name):
        return self._ok(self._jobs.start(tr("啟動 {0}", name), self._servers.start, name))

    def stop_server(self, name):
        threading.Thread(target=self._servers.stop, args=(name,), daemon=True).start()
        return self._ok()

    def kill_server(self, name):
        return self._wrap(self._servers.kill, name)

    def command(self, name, cmd):
        return self._wrap(self._servers.command, name, cmd)

    def server_log(self, name, since=0):
        return self._wrap(self._servers.log, name, since)

    def get_props(self, name):
        return self._wrap(self._servers.get_props, name)

    def set_props(self, name, props):
        return self._wrap(self._servers.set_props, name, props)

    def update_server(self, name, changes):
        return self._wrap(self._servers.update_meta, name, changes)

    def server_meta(self, name):
        return self._wrap(self._servers.meta, name)

    def rename_server(self, name, new):
        return self._wrap(self._servers.rename, name, new)

    def delete_server(self, name):
        return self._wrap(self._servers.delete, name)

    def apply_defaults_to(self, name):
        return self._wrap(self._servers.set_props, name, self._cfg.get("default_props"))

    # ------------------------------------------------ 預設 OP
    def default_ops(self):
        return self._wrap(self._servers.default_ops)

    def add_default_op(self, player):
        return self._wrap(self._servers.add_default_op, player)

    def remove_default_op(self, player):
        return self._wrap(self._servers.remove_default_op, player)

    def apply_default_ops(self, name):
        return self._wrap(self._servers.apply_default_ops, name)

    def save_ops_as_default(self, name):
        return self._wrap(self._servers.save_ops_as_default, name)

    # ------------------------------------------------ 拖檔案、貼連結
    def analyze_files(self, paths, server=None):
        return self._ok(self._jobs.start(tr("檢查檔案"), lambda job: self._extras.analyze(paths, server)))

    def apply_files(self, server, items):
        return self._ok(self._jobs.start(tr("安裝檔案"), self._extras.apply, server, items))

    def resolve_links(self, text, mc=None, kind=None):
        return self._ok(self._jobs.start(tr("讀取模組連結"), self._extras.resolve_links, text, mc, kind))

    def install_links(self, opts):
        if opts.get("eula"):
            self._cfg.set("eula_accepted", True)
        return self._ok(self._jobs.start(tr("安裝連結裡的模組"), self._extras.install_links, opts["text"], opts.get("mc"), opts.get("kind"),
                                         opts.get("server"), opts.get("name"), opts.get("ram_mb", 4096), bool(opts.get("eula"))))

    def pending_mods(self, name):
        return self._wrap(self._extras.pending, name)

    def dismiss_pending(self, name, url):
        return self._wrap(self._extras.dismiss_pending, name, url)

    def install_missing(self, name):
        def run(job):
            r = self._extras.install_missing(job, name)
            self._servers.client_pack_refresh(name)
            return r
        return self._ok(self._jobs.start(tr("補齊前置模組"), run))

    # ------------------------------------------------ 複製伺服器
    def clone_server(self, name, new, with_world=True):
        return self._ok(self._jobs.start(tr("複製 {0}", name), self._extras.clone, name, new, bool(with_world)))

    # ------------------------------------------------ 連線檢查
    def check_connection(self, name, friend=None):
        return self._ok(self._jobs.start(tr("連線檢查"), self._extras.check_connection, name, friend))

    def player_routes(self, name):
        return self._wrap(self._extras.player_routes, name)

    def add_firewall_rule(self):
        return self._ok(self._jobs.start(tr("加防火牆規則"), lambda job: X.add_firewall_rule()))

    # ------------------------------------------------ Discord
    def discord_settings(self):
        return self._wrap(self._extras.notifier.settings)

    def save_discord(self, url=None, events=None):
        return self._wrap(self._extras.notifier.save, url, events)

    def test_discord(self):
        return self._wrap(self._extras.notifier.send, tr("✅ 開服工具的通知設定成功，之後伺服器有動靜會在這裡告訴你"))

    # ------------------------------------------------ 更新
    def check_update(self):
        return self._wrap(X.check_update)

    def install_update(self):
        def run(job):
            if not getattr(sys, "frozen", False):
                raise RuntimeError(tr("要用打包好的 exe 才能自動更新"))
            if self._jobs.active_count(exclude=job):
                raise RuntimeError(tr("還有其他工作在進行，做完再更新"))
            u = X.download_update(job)
            job.update(tr("安全關閉伺服器，準備重開…"))
            self._servers.stop_all()
            X.launch_swap(u["path"], sys.executable)
            threading.Timer(1.5, self._quit).start()
            return u["version"]
        return self._ok(self._jobs.start(tr("更新開服工具"), run))

    # ------------------------------------------------ 第一次使用
    def setup_info(self):
        def go():
            total = None
            try:
                import psutil
                total = round(psutil.virtual_memory().total / 1048576)
            except Exception:
                pass
            free = round(B.shutil.disk_usage(B.ROOT).free / 1073741824)
            return {"root": B.ROOT, "ram_total": total, "free_gb": free, "tailscale": os.path.exists(B.TAILSCALE_EXE),
                    "suggest_ram": max(2048, min(6144, (total // 4) // 512 * 512)) if total else 4096}
        return self._wrap(go)

    def setup_root(self, path):
        def go():
            if self._servers.list():
                raise RuntimeError(tr("已經有伺服器了，不能換資料夾"))
            B.set_root(path)
            lang = self._cfg.get("language")
            self._cfg.__init__()      # 重新讀新資料夾裡的設定
            if lang:
                self._cfg.set("language", lang)
            return B.ROOT
        return self._wrap(go)

    def finish_setup(self, opts):
        def go():
            if not opts.get("eula"):
                raise RuntimeError(tr("要同意 Minecraft EULA 才能開服"))
            self._cfg.set("eula_accepted", True)
            self._cfg.set("default_ram_mb", int(opts.get("ram_mb") or 4096))
            if opts.get("mode") in ("playit", "tailscale", "lan"):
                self._cfg.set("connection_mode", opts["mode"])
            if (opts.get("player") or "").strip():
                self._servers.add_default_op(opts["player"])
            self._cfg.set("setup_done", True)
        return self._wrap(go)

    # ------------------------------------------------ 地圖
    def list_worlds(self):
        return self._wrap(self._library.list)

    def save_world(self, name, label):
        return self._ok(self._jobs.start(tr("存檔 {0}", name), self._servers.save_world, name, label))

    def replace_world(self, name, wid=None, file_path=None):
        return self._ok(self._jobs.start(tr("更換 {0} 的地圖", name), self._servers.replace_world, name, wid, file_path))

    def import_world(self, path, label=""):
        def run(job):
            if os.path.isfile(path):
                return self._library.add_from_zip(path, label, job)
            return self._library.add_from_folder(path, label or os.path.basename(path.rstrip("\\/")),
                                                tr("匯入：{0}", path), job)
        return self._ok(self._jobs.start(tr("匯入地圖"), run))

    def rename_world(self, wid, label):
        return self._wrap(self._library.rename, wid, label)

    def delete_world(self, wid):
        return self._wrap(self._library.delete, wid)

    def export_world(self, wid, dest):
        return self._wrap(self._library.export, wid, dest)

    def regenerate_world(self, name, backup=True, random_seed=True):
        return self._ok(self._jobs.start(tr("幫 {0} 換新地圖", name), self._servers.regenerate_world, name,
                                         bool(backup), bool(random_seed)))

    # ------------------------------------------------ Modrinth / 轉換
    def modrinth_search(self, query, kind, mc=None, offset=0, server_type=None):
        return self._wrap(B.modrinth_search, query, kind, mc, offset, server_type)

    def install_plugin(self, name, project_id):
        return self._ok(self._jobs.start(tr("安裝插件"), self._servers.install_plugin, name, project_id))

    def server_supported(self, kind, mc):
        def go():
            ok = self._versions.server_supported(kind, mc)
            ch = "STABLE"
            if ok and kind in B.PLUGIN_TYPES:
                try:
                    ch = self._versions.build_info(kind, mc).get("channel", "STABLE")
                except Exception:
                    pass
            return {"ok": ok, "channel": ch}
        return self._wrap(go)

    def install_mod(self, name, project_id):
        return self._ok(self._jobs.start(tr("安裝模組"), self._servers.install_mod, name, project_id))

    def modrinth_pack(self, project_id, mc=None):
        return self._ok(self._jobs.start(tr("下載資料包"), B.modrinth_datapack_to_library, self._packs, project_id, mc))

    def convert_server(self, name, to):
        return self._ok(self._jobs.start(tr("轉換伺服器"), self._servers.convert, name, to))

    # ------------------------------------------------ 玩家 / 升級 / 自動化
    def players_info(self, name):
        return self._wrap(self._servers.players_info, name)

    def player_action(self, name, action, player, reason=""):
        return self._wrap(self._servers.player_action, name, action, player, reason)

    def upgrade_targets(self, name):
        return self._wrap(self._servers.upgrade_targets, name)

    def upgrade_server(self, name, new_mc):
        return self._ok(self._jobs.start(tr("升級 {0}", name), self._servers.upgrade, name, new_mc))

    def get_automation(self, name):
        return self._wrap(self._servers.automation, name)

    def set_automation(self, name, changes):
        return self._wrap(self._servers.set_automation, name, changes)

    def backup_now(self, name):
        def run(job):
            a = self._servers.automation(name)
            self._servers.auto_backup(name, a["backup_keep"])
            return True
        return self._ok(self._jobs.start(tr("備份地圖"), run))

    # ------------------------------------------------ 遊戲規則 / 當機原因 / 預先生成 / 遊玩時間
    def gamerules(self, name):
        return self._wrap(self._servers.gamerules, name)

    def set_gamerule(self, name, key, value):
        return self._wrap(self._servers.set_gamerule, name, key, value)

    def diagnose(self, name):
        return self._wrap(self._servers.diagnose, name)

    def pregen_status(self, name):
        return self._wrap(self._servers.pregen_status, name)

    def pregen_install(self, name):
        return self._ok(self._jobs.start(tr("安裝 Chunky"), self._servers.pregen_install, name))

    def pregen_cmd(self, name, action, radius=1000):
        return self._wrap(self._servers.pregen_cmd, name, action, radius)

    def playtime(self, name):
        return self._wrap(self._servers.playtime, name)

    # ------------------------------------------------ 程式設定（系統匣 / 開機啟動）
    def app_settings(self):
        return self._ok({"close_to_tray": self._cfg.get("close_to_tray", True),
                         "autostart": os.path.exists(startup_link()),
                         "info_show_playtime": self._cfg.get("info_show_playtime", False)})

    def set_app_setting(self, key, value):
        def go():
            if key == "autostart":
                set_autostart(bool(value))
            elif key in ("close_to_tray", "info_show_playtime"):
                self._cfg.set(key, bool(value))
            else:
                raise RuntimeError(tr("未知設定"))
        return self._wrap(go)

    # ------------------------------------------------ 朋友安裝包
    def classify_mods(self, name):
        def go():
            self._servers.classify_mods(name)
            return self._servers.list_addons(name, "mods")
        return self._wrap(go)

    def build_client_pack(self, name):
        return self._ok(self._jobs.start(tr("產生朋友安裝包"), self._servers.build_client_pack, name))

    def client_pack_info(self, name):
        return self._wrap(lambda: self._servers.meta(name).get("client_pack"))

    # ------------------------------------------------ 模組包
    def install_modpack(self, project_id, name="", ram_mb=6144, eula=False):
        if eula:
            self._cfg.set("eula_accepted", True)
        return self._ok(self._jobs.start(tr("安裝模組包"), self._servers.install_modpack, name, project_id, int(ram_mb), bool(eula)))

    # ------------------------------------------------ 手機遠端 / 資訊頁
    def remote_info(self):
        def go():
            rs = self._remote
            url = rs.url()
            qr = None
            if url:
                try:
                    import segno
                    qr = segno.make(url, error="m").svg_data_uri(scale=5, border=2, dark="#000", light="#fff")
                except Exception:
                    qr = None
            return {"enabled": self._cfg.get("remote_enabled", True), "url": url, "qr": qr,
                    "tailscale": B.tailscale_status().get("running", False)}
        return self._wrap(go)

    def set_remote(self, enabled):
        def go():
            self._cfg.set("remote_enabled", bool(enabled))
            self._remote.ensure()
        return self._wrap(go)

    def reset_remote_token(self):
        def go():
            self._cfg.set("remote_token", secrets.token_urlsafe(18))
        return self._wrap(go)

    def info_page_status(self):
        def go():
            st = B.funnel_status()
            return {"enabled": self._cfg.get("info_page", False), "url": st.get("site"),
                    "funnel_root": st.get("root_on", False), "tailscale": st.get("installed", False)}
        return self._wrap(go)

    def set_info_page(self, enabled):
        def go():
            if enabled:
                r = B.funnel_setup("/")
                if r.get("enable_url"):
                    webbrowser.open(r["enable_url"])
                    return {"need_enable": True}
            self._cfg.set("info_page", bool(enabled))
            return {"ok": True}
        return self._wrap(go)

    def set_server_public(self, name, public):
        def go():
            m = self._servers.meta(name)
            m["public"] = bool(public)
            self._servers.save_meta(name, m)
        return self._wrap(go)

    def info_data(self):
        """給朋友資訊頁用的公開資料：不包含任何可以控制伺服器的東西。"""
        servers = []
        for s in self._servers.list():
            if s.get("public") is False:
                continue
            props = self._servers.get_props(s["name"])
            mods = []
            if s.get("type") == "fabric":
                idx = B.read_json(os.path.join(self._servers.path(s["name"]), "mods", B.MOD_INDEX)) or {}
                nm = self._servers.needs_map(idx)
                for pid, v in idx.items():
                    need = nm[pid]
                    if need != "no":   # 只在伺服器跑的模組不列給朋友看
                        mods.append({"title": v.get("title"), "url": f"https://modrinth.com/project/{pid}", "need": need})
                mods.sort(key=lambda x: ({"required": 0, "optional": 1}.get(x["need"], 2), (x["title"] or "").lower()))
            cp = s.get("client_pack") or {}
            servers.append({"name": s["name"], "type": s.get("type"), "mc_version": s.get("mc_version"),
                            "status": s["status"], "players": s.get("players", []),
                            "max_players": props.get("max-players"), "motd": props.get("motd"),
                            "port": s.get("port"), "modpack": (s.get("modpack") or {}).get("title"),
                            "mods": mods, "resource_pack": bool(props.get("resource-pack")),
                            "client_pack": ({"url": cp.get("url"), "count": cp.get("count"), "built_at": cp.get("built_at")}
                                            if cp.get("url") else None),
                            "whitelist": props.get("white-list") == "true",
                            "playtime": ([{"name": x["name"], "hours": round(x["seconds"] / 3600, 1)}
                                          for x in self._servers.playtime(s["name"])[:10]]
                                         if self._cfg.get("info_show_playtime", False) else [])})
        return {"servers": servers, "playit": self._cfg.get("playit_address", ""),
                "updated": time.strftime("%H:%M:%S")}

    # ------------------------------------------------ 資料包庫
    def list_packs(self):
        return self._wrap(self._packs.list)

    def import_packs(self, paths):
        def go():
            ok, bad = [], []
            for p in paths:
                try:
                    self._packs.add(p)
                    ok.append(os.path.basename(p.rstrip("\\/")))
                except Exception as e:
                    bad.append(str(e))
            return {"ok": ok, "errors": bad}
        return self._wrap(go)

    def rename_pack(self, pid, label):
        return self._wrap(self._packs.rename, pid, label)

    def delete_pack(self, pid):
        return self._wrap(self._packs.delete, pid)

    def install_packs(self, name, ids):
        return self._wrap(self._servers.install_packs, name, ids)

    # ------------------------------------------------ 資料包 / 模組 / 材質包
    def list_addons(self, name, what):
        return self._wrap(self._servers.list_addons, name, what)

    def add_addons(self, name, what, paths):
        return self._wrap(self._servers.add_addons, name, what, paths)

    def remove_addon(self, name, what, fn):
        return self._wrap(self._servers.remove_addon, name, what, fn)

    def host_resource_pack(self, path):
        return self._ok(self._jobs.start(tr("把材質包變成連結"), B.host_resource_pack, path))

    def funnel_status(self):
        return self._wrap(B.funnel_status)

    def funnel_setup(self):
        def go():
            r = B.funnel_setup()
            if r.get("enable_url"):
                webbrowser.open(r["enable_url"])
            return r
        return self._wrap(go)

    def resource_pack_sha1(self, url):
        return self._ok(self._jobs.start(tr("計算材質包 SHA1"), B.resource_pack_sha1, url))

    # ------------------------------------------------ 連線
    def connection_info(self):
        def go():
            ps = B.playit_status()
            return {"lan": B.lan_ips(), "tailscale": B.tailscale_status(),
                    "playit_installed": ps.get("installed", False),
                    "playit_running": ps.get("running", False),
                    "playit_claimed": ps.get("claimed", False),
                    "playit_address": self._cfg.get("playit_address", ""),
                    "mode": self._cfg.get("connection_mode", "playit")}
        return self._wrap(go)

    def public_ip(self):
        return self._ok(B.public_ip())

    def launch_playit(self):
        """啟動 playit 背景服務；還沒綁定帳號的話打開綁定網址。"""
        def run(job):
            job.update(tr("啟動 playit 背景服務…"))
            url = B.playit_begin_claim(job)
            if url:
                webbrowser.open(url)
                return {"claim_url": url}
            return {"claim_url": None}
        return self._ok(self._jobs.start(tr("開啟 playit.gg"), run))

    def stop_playit(self):
        return self._wrap(B.playit_stop_daemon)

    def launch_tailscale(self):
        def go():
            gui = r"C:\Program Files\Tailscale\tailscale-ipn.exe"
            if os.path.exists(gui):
                subprocess.Popen([gui])
                return True
            webbrowser.open("https://tailscale.com/download/windows")
            return False
        return self._wrap(go)


def startup_link():
    return os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup", "MC開服工具.lnk")


def set_autostart(on):
    lnk = startup_link()
    if not on:
        if os.path.exists(lnk):
            os.remove(lnk)
        return
    exe = sys.executable if getattr(sys, "frozen", False) else None
    if not exe:
        raise RuntimeError(tr("要用打包好的 MC開服工具.exe 才能設定開機啟動"))
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
          f"$s.TargetPath='{exe}';$s.Arguments='--minimized';$s.WorkingDirectory='{os.path.dirname(exe)}';"
          f"$s.IconLocation='{exe}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=B.CREATE_NO_WINDOW)
    if not os.path.exists(lnk):
        raise RuntimeError(tr("建立開機啟動捷徑失敗"))


INSTANCE_PORT = int(os.environ.get("MCST_INSTANCE_PORT") or 25599)


def other_instance_running():
    """如果已經有一個開服工具在跑，叫它把視窗叫出來，然後回傳 True。"""
    try:
        with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=1) as c:
            c.sendall(b"show")
        return True
    except OSError:
        return False


def ui_page():
    """目前語言的主介面。英文版從中文版即時產生，放在同一個資料夾。"""
    src = resource("ui/index.html")
    lang = i18n.get_lang()
    if lang == "zh-TW":
        return src
    dst = resource(f"ui/index.{lang}.html")
    with open(src, encoding="utf-8") as f, open(dst, "w", encoding="utf-8") as o:
        o.write(i18n.localize_html(f.read()))
    return dst


def main():
    if other_instance_running():
        return
    minimized = "--minimized" in sys.argv
    api = Api()
    i18n.set_lang(api._cfg.get("language"))
    window = webview.create_window(tr(B.APP_NAME), ui_page(), js_api=api, hidden=minimized,
                                   width=1240, height=820, min_size=(980, 640), background_color="#15171c")
    api._window = window
    state = {"quitting": False, "tray": None, "notified": False}

    # ---- 只允許開一個：之後再打開會把原本的視窗叫出來
    def instance_listener():
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", INSTANCE_PORT))
        srv.listen(2)
        while True:
            c, _ = srv.accept()
            try:
                if c.recv(16) == b"show":
                    window.show()
                    window.restore()
            except Exception:
                pass
            finally:
                c.close()
    threading.Thread(target=instance_listener, daemon=True).start()

    # ---- 系統匣
    def quit_all(*_):
        state["quitting"] = True
        try:
            api._servers.stop_all()
        finally:
            if state["tray"]:
                state["tray"].stop()
            window.destroy()
    api._quit = quit_all

    # ---- 把檔案拖進視窗：瀏覽器只給檔名，完整路徑要從 pywebview 拿
    def on_drop(e):
        files = (e.get("dataTransfer") or {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
        window.evaluate_js(f"onFilesDropped({json.dumps(paths, ensure_ascii=False)}, {len(files)})")

    def on_loaded():
        try:
            from webview.dom import DOMEventHandler
            window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
            drop_ok = True
        except Exception:
            drop_ok = False
        out = os.environ.get("MCST_SELFTEST")      # 打包後的自我測試：確認介面和後端都有起來，寫結果後結束
        if out:
            def probe():
                time.sleep(4)
                r = window.evaluate_js("JSON.stringify({v:S.info&&S.info.version,setup:document.querySelector('#mSetup').classList.contains('on'),"
                                       "title:document.querySelector('.brand').innerText,toasts:document.querySelector('#toasts').innerText})")
                state["probe"] = state.get("probe", []) + [{"lang": i18n.get_lang(), "ui": r, "drop": drop_ok, "root": B.ROOT}]
                if len(state["probe"]) == 1:       # 換一種語言再看一次
                    window.evaluate_js(f"setLang({json.dumps('zh-TW' if i18n.get_lang() == 'en' else 'en')})")
                    return
                with open(out, "w", encoding="utf-8") as f:
                    json.dump(state["probe"], f, ensure_ascii=False)
                quit_all()
            threading.Thread(target=probe, daemon=True).start()
    window.events.loaded += on_loaded

    def start_tray():
        try:
            import pystray
            from PIL import Image
            img = Image.open(resource("icon.ico"))
            menu = pystray.Menu(
                pystray.MenuItem(lambda _: tr("打開 MC 開服工具"), lambda *_: (window.show(), window.restore()), default=True),
                pystray.MenuItem(lambda _: tr("結束（會先安全關服）"), quit_all))
            icon = pystray.Icon("mcst", img, tr(B.APP_NAME), menu)
            state["tray"] = icon
            icon.run()
        except Exception:
            state["tray"] = None
    threading.Thread(target=start_tray, daemon=True).start()

    def on_closing():
        if not state["quitting"] and api._cfg.get("close_to_tray", True) and state["tray"]:
            window.hide()
            if not state["notified"]:
                state["notified"] = True
                try:
                    state["tray"].notify(tr("工具縮到右下角了，伺服器會繼續執行。要完全結束請在圖示上按右鍵 → 結束。"), tr(B.APP_NAME))
                except Exception:
                    pass
            return False
        if state["quitting"]:
            return True
        running = [s["name"] for s in api._servers.list() if s["status"] != "stopped"]
        if not running:
            return True
        ok = window.create_confirmation_dialog(
            tr("還有伺服器在執行"), tr("關閉程式會先安全地關掉：") + tr("、").join(running) + tr("\n確定要關閉嗎？"))
        if not ok:
            return False
        api._servers.stop_all()
        if state["tray"]:
            state["tray"].stop()
        return True

    window.events.closing += on_closing

    # ---- 工具啟動時自動開服
    def autostart_servers():
        time.sleep(3)
        for srv in api._servers.list():
            try:
                if api._servers.automation(srv["name"]).get("start_with_tool") and srv["status"] == "stopped":
                    api._jobs.start(tr("自動開服 {0}", srv['name']), api._servers.start, srv["name"])
            except Exception:
                pass
    threading.Thread(target=autostart_servers, daemon=True).start()

    try:
        api._servers.seed_default_ops()
    except Exception:
        pass
    B.INFO["enabled"] = lambda: bool(api._cfg.get("info_page", False))
    B.INFO["provider"] = api.info_data

    def on_lang():
        with open(resource("ui/info.html"), encoding="utf-8") as f:
            B.INFO["html"] = i18n.localize_html(f.read())
        window.set_title(tr(B.APP_NAME))
        if state["tray"]:
            state["tray"].title = tr(B.APP_NAME)
            state["tray"].update_menu()
    api._on_lang = on_lang
    try:
        with open(resource("ui/info.html"), encoding="utf-8") as f:
            B.INFO["html"] = i18n.localize_html(f.read())
    except Exception:
        pass
    try:
        B.start_pack_server()   # 材質包下載 + 朋友資訊頁（Tailscale Funnel 會轉到這裡）
    except Exception:
        pass
    threading.Thread(target=api._remote.loop, daemon=True).start()

    def autostart_playit():
        # 已經綁定過帳號的話，開工具時就把 playit 背景服務一起開好
        try:
            if os.path.exists(B.PLAYIT_SECRET):
                B.playit_start_daemon()
        except Exception:
            pass
    threading.Thread(target=autostart_playit, daemon=True).start()
    webview.start(debug=bool(os.environ.get("MCST_DEBUG")))


if __name__ == "__main__":
    main()
