"""整個流程跑一次：建立、開服、下指令、存地圖、關服。會真的下載伺服器，並替你同意 Minecraft EULA。"""
import os, sys, tempfile, time
os.environ.setdefault("MCST_ROOT", os.path.join(tempfile.gettempdir(), "mc-server-tool-test"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend as B

kind = sys.argv[1] if len(sys.argv) > 1 else "vanilla"
cfg = B.Config(); vers = B.Versions(); lib = B.WorldLibrary()
sm = B.ServerManager(cfg, vers, lib)
mc = vers.list()["latest"]["release"]
name = f"_selftest_{kind}"
print("latest release:", mc, "java:", vers.info(mc)["java"], flush=True)
if kind == "fabric":
    print("fabric supported:", vers.fabric_supported(mc), flush=True)

class J:
    def update(self, m, p=None):
        print("  job:", m, flush=True)

if not os.path.exists(sm.path(name)):
    sm.create(J(), name, kind, mc, 2048, eula=True)
print("created:", sm.meta(name), flush=True)
sm.start(J(), name)
t = time.time(); seq = 0
while time.time() - t < 240:
    r = sm.log(name, seq)
    for s, l in r["lines"]:
        print("  |", l, flush=True)
    seq = r["seq"]
    if r["status"] == "running" or r["status"] == "stopped":
        break
    time.sleep(1)
print("STATUS:", sm.status(name), "after", round(time.time() - t), "s", flush=True)
if sm.status(name) == "running":
    sm.command(name, "list")
    time.sleep(1)
    wid = sm.save_world(J(), name, "selftest save")
    print("saved world id:", wid, lib.list()[0]["label"], lib.list()[0]["mc_version"], flush=True)
    lib.delete(wid)
sm.stop(name)
print("FINAL:", sm.status(name), flush=True)
for s, l in sm.log(name, seq)["lines"][-5:]:
    print("  |", l, flush=True)
