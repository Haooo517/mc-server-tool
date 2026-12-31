<img src="docs/logo.svg" width="96" alt="">

# Blocky

[繁體中文](README.md) | English

Blocky (麥服, formerly MC Server Tool) runs Minecraft Java servers on Windows. Pick a version, press Start, and Java is downloaded for you. Worlds and mods are managed in the same window.

![Console](docs/screenshot.en.png)

I host servers for my friends and kept getting stuck on the same things: which Java this version needs, redoing server.properties every time, and where that old world went. Then my home internet changed, the router no longer let me forward ports, and friends couldn't join at all. This tool is what came out of fixing those one by one.

It runs on 64-bit Windows, in English and Traditional Chinese. Bedrock Edition, Forge and NeoForge aren't supported.

## Install

Download `MC-Server-Tool.exe` from [Releases](../../releases), put it in a folder of its own and open it. The first time, it asks where to keep your servers. The default is a `MinecraftServers` folder next to the exe, so don't run it straight from Downloads. Leave a few GB free, because worlds grow as you play.

The exe isn't code signed, so Windows warns you the first time. Press "More info", then "Run anyway". If you'd rather not, you can [build it yourself](#build-it-yourself).

When a new version is out, a notice appears at the bottom left. Click it and the tool downloads the update, checks its checksum, replaces itself and opens again. Version 1.0.0 doesn't have this yet, so download the new exe by hand once.

## Your first server

1. Press "＋ New server" at the top right and pick a type and version.
2. 4 GB of memory is usually enough. Give modpacks 6 GB or more.
3. Create a new world, or import a `.zip` or a whole world folder.
4. Accept the [Minecraft EULA](https://aka.ms/MinecraftEULA), press "Create", then "▶ Start".

Windows Firewall asks for permission on the first start. Press "Allow". If you don't, you can join but your friends can't.

### Which type to pick

| Type | Pick it when | Do friends install anything? |
|---|---|---|
| Vanilla | You want the original game | No |
| Fabric | You want mods, such as new blocks and mobs | Depends on the mod, and the tool tells you |
| Paper | Many players cause lag, or you want plugins | No |
| Purpur | Like Paper, with more gameplay settings | No |

You can switch types later. The world and settings stay, and a backup is made first.

## Let friends join

People on the same Wi-Fi use the local address on the "Connect" page. For everyone else there are two ways. Neither needs router setup, and you can use both at once.

**playit.gg**: friends install nothing, but traffic goes through a relay and can lag now and then.

1. On the "Connect" page, press "Start playit". Approve it in the browser page that opens.
2. On the playit website, add a Minecraft Java tunnel with local address `127.0.0.1` and port `25565`.
3. Paste the address it gives you back into the tool, then send it to your friends.

**Tailscale**: your computers connect directly, so lag is usually lower. The catch is that everyone has to install it.

1. You and your friends install [Tailscale](https://tailscale.com/download) and sign in.
2. In the Tailscale admin console, share this computer with your friends. They have to accept.
3. In Minecraft, they enter the Tailscale address shown on the "Connect" page.

## What else it does

### Worlds

Save worlds you've played to the "World library", then use them for a new server or switch back later. The world is backed up before you change it, upgrade, or convert the server.

While a server runs, it's backed up every 30 minutes and the last 5 backups are kept. You can change this in "Advanced". If nobody played, no backup is made, so you don't collect identical copies.

Deleted servers and saves go to the Recycle Bin. Old automatic backups are the exception and are deleted for good.

### Mods, plugins and modpacks

Search [Modrinth](https://modrinth.com) inside the tool. It only lists what works with your version and installs required mods too. You can also create a server from a Fabric modpack, or add `.jar` files yourself.

On Fabric servers each mod is marked "Required", "Optional" or "Server only" for your friends. The ones they need can be packed into one `.mrpack` that they import in Modrinth App or Prism Launcher, with your server address included. Mods that aren't from Modrinth can't go in the pack, so send those yourself.

To give friends a download link you need Tailscale with Funnel turned on. The tool walks you through it.

### Drag in files, paste links

Drag `.jar` files, worlds, datapacks, resource packs or `.mrpack` files into the window. The tool works out what they are, checks the version, asks where they should go, and gets missing required mods from Modrinth.

If a map comes with a list of mods, press "Install from links" and paste the whole thing. Modrinth and CurseForge links both work, and the tool picks a version they all support and builds the server. Some CurseForge authors don't allow downloads by other tools. Those are listed for you to download yourself, then you drag them in.

### Copy a server

Want to try a mod without risking your server? Copy the whole thing in "Advanced", with or without the world.

### Discord notifications

Paste a channel webhook in "Defaults" to get a message when a server starts, someone joins, a server crashes, or a backup fails. You choose which ones.

### When a server won't start

After a crash, the tool reads the log and explains the common causes in plain words, such as too little memory, an old Java, a port in use, or a mod conflict, and tells you which tab to fix it in. If it doesn't recognize the cause, it shows the lines that matter.

### Smaller things

- Manage OPs, the whitelist and bans with buttons, even while the server is off
- Default settings and a default OP list for every new server
- Switch game rules without remembering commands
- Pre-generate the map with Chunky for less lag while exploring
- Use a file on your computer as the server resource pack
- Memory, CPU, TPS and play time per player
- Restart after a crash, stop when nobody is online, start with Windows

### Change the language

Use the menu at the bottom left. It switches right away and running servers aren't affected. The first time, the tool follows your Windows language. The friends page and the phone remote change too.

### Control it from your phone

Install Tailscale on your phone, sign in with the same account as your computer, and scan the QR code on the "Connect" page. You can start and stop servers, read the console and send commands.

This is on by default, but it only listens on your Tailscale address and doesn't start without Tailscale. The link contains a password, so don't share it. If it leaks, press "New link" and the old one stops working.

### A page for your friends

You can publish a web page that shows whether the server is up, who's online, how to join and which mods are needed. It can't control anything. It's off by default, and once it's on, anyone with the link can see it. You can hide a server in its "Advanced" tab.

## Common questions

**A friend can't join**
Go to "Connect" and press "Check". It goes through the server, the firewall, Tailscale, playit, the whitelist and recent failed attempts, and tells you where it gets stuck. To check by hand: the console should say `Done`, the firewall should be allowed, and your friend needs the same Minecraft version and all the required mods. With Tailscale, make sure they accepted your share.

**I closed the window and the server is still running**
That's on purpose. The tool goes to the tray at the bottom right. To quit, right-click the icon and choose "Quit". It saves and stops your servers first.

**Can I upgrade a world and go back later?**
No, Minecraft doesn't allow it. The backup from before the upgrade is in the world library, so use that to create a server on the old version.

**How do I move to another computer?**
Quit the tool completely, then move the exe and `MinecraftServers` together. Your Tailscale address belongs to the computer, so send friends the new one.

## Where files are kept

```
MinecraftServers\
  servers\        one folder per server, laid out like any other server
  worlds\         world library
  datapacks\      datapack library
  resourcepacks\  resource packs and install packs for friends
  java\           downloaded Java versions
  tools\          playit
  data\           settings of the tool
  cache\          temporary downloads
```

Server folders are ordinary servers. If you stop using this tool, you can run them on your own.

`data` and `tools` hold the phone remote password and your playit key. Take them out before giving the folder to anyone.

## Build it yourself

You need Windows and Python 3.13.

```powershell
git clone https://github.com/Haooo517/mc-server-tool.git
cd mc-server-tool
powershell -ExecutionPolicy Bypass -File build.ps1
```

The exe ends up in `dist\MC-Server-Tool.exe`. To just run it, use `pip install -r requirements.txt` and then `python app.py`.

| File | What's in it |
|---|---|
| `app.py` | Window, tray and phone remote. Everything the interface calls comes in here |
| `backend.py` | Downloads, starting and stopping, worlds, mods, backups |
| `extras.py` | Dragged files, links, connection check, copying, Discord, updates |
| `i18n.py`, `lang/en.json` | Interface language and the English text |
| `check_lang.py` | Finds sentences without a translation. Runs before every build |
| `version.py` | Version number and update source |
| `ui/index.html` | Main interface |
| `ui/remote.html`, `ui/info.html` | Phone remote, friends page |
| `selftest.py` | Creates and runs a real server from start to finish. It downloads files and accepts the EULA for you |

The interface uses [pywebview](https://pywebview.flowrl.com/) without a front-end framework, so you can edit the HTML and reopen the tool.

### Translations

The source text in the code is Traditional Chinese, and `lang/en.json` maps each sentence to English. To fix a translation, edit that file. To add a language, translate a copy of it and add a line to `LANGS` in `i18n.py`. `python check_lang.py` lists anything that's missing.

### Releasing

Change the number in `version.py`, then push a tag with the same number, such as `v1.2.0`. GitHub Actions builds the exe and adds it to Releases.

## Report a problem

Open an [Issue](../../issues) in English or Chinese. Include the Minecraft version, the server type and the last 20 to 30 lines of the console. Check them for IP addresses and friends' names first.

## License

[MIT](LICENSE). Change it and use it however you like.

This tool isn't affiliated with Mojang or Microsoft, and the repo contains no Minecraft files. The server, Java (Eclipse Temurin), mods and playit are downloaded from their official sources when you ask for them.
