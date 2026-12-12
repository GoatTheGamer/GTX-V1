#!/usr/bin/env python3
"""GoatTheBot v1 self test.

This runs fully offline. It puts small fake `docker`, `ssh` and `qemu-img`
commands in front of PATH, then checks the real bot code:

  * the database is built, migrated and repaired (`no such table: vps`)
  * every VPS gets a random IPv4 in 78.23.0.x
  * a Docker VPS is created, stopped, started, restarted and deleted
  * a QEMU VPS is created and gives an sshx link
  * <create and <sshx work from Discord command code
  * cards show the IPv4 and never an `ssh root@...` line

Run:  .venv/bin/python selftest.py
"""
import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = Path(tempfile.mkdtemp(prefix="goatthebot-selftest-"))
BIN = WORK / "bin"
STATE = WORK / "state"
BIN.mkdir(parents=True, exist_ok=True)
STATE.mkdir(parents=True, exist_ok=True)

LINK = "https://sshx.io/s/SelfTest123#key456"

# ------------------------------------------------------------------ stubs
DOCKER_STUB = r'''#!/usr/bin/env python3
import os, sys, pathlib, shutil
state = pathlib.Path(os.environ["GOAT_SELFTEST_STATE"])
args = sys.argv[1:]
if not args:
    sys.exit(1)
cmd = args[0]

def folder(name):
    return state / "docker" / name

def status(name):
    p = folder(name) / "status"
    return p.read_text().strip() if p.exists() else ""

def set_status(name, value):
    folder(name).mkdir(parents=True, exist_ok=True)
    (folder(name) / "status").write_text(value)

if cmd == "info":
    fmt = args[args.index("--format") + 1] if "--format" in args else ""
    if "ContainersRunning" in fmt:
        print("27.1.0|0|0|SelfTest Docker")
    else:
        print("27.1.0")
elif cmd == "network":
    if args[1] == "inspect":
        sys.exit(0 if (state / "network").exists() else 1)
    (state / "network").write_text("ok")
elif cmd == "pull":
    pass
elif cmd == "run":
    name = args[args.index("--name") + 1]
    set_status(name, "running")
    print("container-" + name)
elif cmd in ("start", "restart"):
    name = args[-1]
    if not folder(name).exists():
        print("no such container", file=sys.stderr)
        sys.exit(1)
    set_status(name, "running")
elif cmd == "stop":
    name = args[-1]
    if not folder(name).exists():
        print("no such container", file=sys.stderr)
        sys.exit(1)
    set_status(name, "exited")
elif cmd == "rm":
    name = args[-1]
    shutil.rmtree(folder(name), ignore_errors=True)
elif cmd == "inspect":
    fmt = args[args.index("-f") + 1] if "-f" in args else ""
    name = args[-1]
    if not folder(name).exists():
        print("no such container", file=sys.stderr)
        sys.exit(1)
    running = "true" if status(name) == "running" else "false"
    if "|" in fmt:
        print(running + "|" + ("running" if running == "true" else "exited"))
    else:
        print(running)
elif cmd == "exec":
    script = args[-1]
    if "SSHX_STARTED" in script:
        print("SSHX_STARTED")
    elif "cat /tmp/sshx.log" in script:
        print("LINK_PLACEHOLDER")
    elif "SSHX_MISSING" in script:
        print("/usr/local/bin/sshx")
else:
    print("stub docker: unknown command " + cmd, file=sys.stderr)
'''

SSH_STUB = r'''#!/usr/bin/env python3
import sys
script = sys.argv[-1]
if script.strip() == "true":
    sys.exit(0)
if "SSHX_STARTED" in script:
    print("SSHX_STARTED")
elif "cat /tmp/sshx.log" in script:
    print("LINK_PLACEHOLDER")
elif "SSHX_MISSING" in script:
    print("/usr/local/bin/sshx")
sys.exit(0)
'''

QEMU_IMG_STUB = r'''#!/usr/bin/env python3
import sys, pathlib
args = sys.argv[1:]
if args and args[0] == "create":
    disk = pathlib.Path(args[-2])
    disk.parent.mkdir(parents=True, exist_ok=True)
    disk.write_bytes(b"qcow2")
sys.exit(0)
'''


def add_stub(name, body):
    path = BIN / name
    text = body.replace("LINK_PLACEHOLDER", LINK)
    path.write_text(text)
    path.chmod(0o755)


add_stub("docker", DOCKER_STUB)
add_stub("ssh", SSH_STUB)
add_stub("qemu-img", QEMU_IMG_STUB)

# ------------------------------------------------------------- environment
DB = WORK / "test.db"
os.environ.update({
    "TOKEN": "selftest-token",
    "OWNER_ID": "1",
    "DB_PATH": str(DB),
    "VPS_BACKEND": "docker",
    "NET_SUBNET": "78.23.0.0/24",
    "IP_RANGE_LOW": "4",
    "IP_RANGE_HIGH": "239",
    "SSHX_WAIT_SECONDS": "6",
    "SSHX_VERIFY_LINK": "0",
    "QEMU_DIR": str(WORK / "qemu"),
    "QEMU_KEY": str(WORK / "keys" / "vm_ed25519"),
    "QEMU_BINARY": str(BIN / "qemu-system-x86_64"),
    "QEMU_IMG": str(BIN / "qemu-img"),
    "GOAT_SELFTEST_STATE": str(STATE),
    "MAX_VPS_PER_USER": "5",
})
os.environ["PATH"] = str(BIN) + os.pathsep + os.environ["PATH"]
sys.path.insert(0, str(ROOT))

PASSED = []
FAILED = []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print("  ok   {0}".format(name))
    else:
        FAILED.append(name)
        print("  FAIL {0} {1}".format(name, detail))


def section(title):
    print("\n== {0}".format(title))


# --------------------------------------------------------------- imports
import config            # noqa: E402
import database            # noqa: E402
import node                # noqa: E402
import utils               # noqa: E402
from database import Database   # noqa: E402


def make_db(path, create=True):
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    return Database(path)


def row_values(index):
    return dict(
        owner_id=100 + index, owner_name="user{0}".format(index),
        label="test-{0}".format(index),
        container="goat-test{0}".format(index),
        password="pw-{0}".format(index), ram=512, cores=1, disk=5,
        port=22000 + index,
    )


# ------------------------------------------------------------- database
section("Database")
db = make_db(DB)
check("fresh database has a vps table", db.verify())
first = db.create_vps(**row_values(0), ip="78.23.0.10", backend="docker")
check("create_vps returns a row", first and first["status"] == "creating")
check("counts reads the row", db.counts()["total"] == 1)

broken = WORK / "broken.db"
broken.write_bytes(b"this is not a database at all")
broken_db = make_db(broken)
check("broken database file is recovered", broken_db.verify())
check("recovered database accepts rows",
      broken_db.create_vps(**row_values(1)) is not None)
check("broken file is kept as a backup",
      bool(list(WORK.glob("broken.db.broken-*"))))

old = WORK / "old.db"
conn = sqlite3.connect(old)
conn.executescript(
    "CREATE TABLE vps (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " owner_id INTEGER NOT NULL, owner_name TEXT NOT NULL DEFAULT '',"
    " label TEXT NOT NULL, container TEXT NOT NULL UNIQUE,"
    " ssh_user TEXT NOT NULL DEFAULT 'root', password TEXT NOT NULL,"
    " ram INTEGER NOT NULL, cores INTEGER NOT NULL, disk INTEGER NOT NULL,"
    " port INTEGER NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'creating',"
    " created_at TEXT NOT NULL, expires_at TEXT NOT NULL);"
    "INSERT INTO vps (owner_id, label, container, password, ram, cores,"
    " disk, port, created_at, expires_at) VALUES"
    " (9, 'old', 'goat-old', 'x', 256, 1, 1, 21000,"
    " '2026-01-01T00:00:00+00:00', '2027-01-01T00:00:00+00:00');")
conn.commit()
conn.close()
old_db = make_db(old, create=False)
old_row = old_db.get(1)
check("old row survives the migration", old_row is not None)
check("old row gains the ip column", old_row["ip"] == "")
check("old row gains the backend column", old_row["backend"] == "docker")

empty = WORK / "empty.db"
conn = sqlite3.connect(empty)
conn.execute("CREATE TABLE admins (user_id INTEGER PRIMARY KEY,"
             " added_by INTEGER NOT NULL, added_at TEXT NOT NULL)")
conn.commit()
conn.close()
empty_db = make_db(empty, create=False)
check("missing vps table is built", empty_db.verify())
check("missing vps table accepts rows",
      empty_db.create_vps(**row_values(2)) is not None)

# The bot may run while the database file is deleted or replaced. Every
# command must rebuild the table itself instead of failing.
gone = WORK / "gone.db"
gone_db = make_db(gone)
gone_row = gone_db.create_vps(**row_values(3))
Path(gone).unlink()
check("deleted database file is rebuilt on the next call",
      gone_db.counts()["total"] == 0)
check("rebuilt database accepts new rows",
      gone_db.create_vps(**row_values(4)) is not None)
check("the old file is not reported as a table error", gone_row is not None)

emptied = WORK / "emptied.db"
emptied_db = make_db(emptied)
emptied_db.create_vps(**row_values(5))
Path(emptied).write_bytes(b"")
check("emptied database file is rebuilt", emptied_db.verify())
check("emptied database accepts rows",
      emptied_db.create_vps(**row_values(6)) is not None)

# --------------------------------------------------------------- IPv4
section("IPv4 pool")
fresh = make_db(WORK / "ips.db")
prefix = node.ip_prefix()
check("pool prefix is 78.23.0.", prefix == "78.23.0.", prefix)
seen = []
for index in range(40):
    row = fresh.create_vps(**row_values(index))
    ip = node.random_ipv4(fresh)
    fresh.update(row["id"], ip=ip)
    seen.append(ip)
last_parts = {ip.rsplit(".", 1)[1] for ip in seen}
check("every address starts with 78.23.0.",
      all(ip.startswith("78.23.0.") for ip in seen), str(seen[:3]))
check("every address is unique", len(set(seen)) == len(seen))
check("the last part is random", len(last_parts) > 20, str(sorted(last_parts)[:6]))
check("the last part stays between 4 and 239",
      all(4 <= int(p) <= 239 for p in last_parts))
check("gateway .1 is never used", not any(ip.endswith(".1") for ip in seen))

# --------------------------------------------------------- sshx scripts
section("sshx scripts")
for label, script in (
        ("install", node.sshx_install_script()),
        ("start", node.sshx_start_script()),
        ("log", node.sshx_log_script())):
    code = subprocess.run(["sh", "-n", "-c", script],
                          capture_output=True).returncode
    check("the sshx {0} script is valid shell".format(label), code == 0)
check("sshx start detaches with setsid",
      "setsid" in node.sshx_start_script())
check("sshx installs itself when missing",
      "https://sshx.io/get" in node.sshx_install_script())
check("parse_sshx reads the link from a log line",
      node.parse_sshx("no link\n  Link:  " + LINK + "\n") == LINK,
      node.parse_sshx("  Link:  " + LINK))
check("parse_sshx ignores empty logs", node.parse_sshx("") == "")

# ---------------------------------------------------------- Docker VPS
section("Docker VPS lifecycle")


async def docker_cycle():
    from vps_manager import VPSManager

    manager = VPSManager(db)
    check("docker backend is available", await manager.available())
    row = await manager.create(
        owner_id=777, owner_name="owner", label="docker-1",
        ram=512, cores=1, disk=5)
    await asyncio.sleep(0.4)
    check("VPS row is running", row["status"] == "running", str(row["status"]))
    check("VPS got a 78.23.0.x address",
          str(row["ip"]).startswith("78.23.0."), str(row["ip"]))
    check("VPS uses the docker backend", row["backend"] == "docker")

    stopped = await manager.stop(row)
    check("stop sets status stopped", stopped["status"] == "stopped")
    try:
        await manager.sshx(stopped)
        blocked = False
    except RuntimeError as exc:
        blocked = "Start the VPS first" in str(exc)
    check("sshx on a stopped VPS says to start it", blocked)

    started = await manager.start(stopped)
    check("start sets status running", started["status"] == "running")

    link = await manager.sshx(started)
    check("<sshx returns an sshx.io link", link.startswith("https://sshx.io/s/"),
          link)
    stored = db.get(started["id"])
    check("the sshx link is stored", stored["sshx_url"] == link)

    restarted = await manager.restart(started)
    check("restart sets status running", restarted["status"] == "running")

    await manager.destroy(restarted)
    check("delete removes the row", db.get(restarted["id"]) is None)


asyncio.run(docker_cycle())

# ------------------------------------------------------ deploy command
section("Docker deploy command")
from docker_backend import DockerBackend   # noqa: E402

deploy_row = db.get(1)
deploy_backend = DockerBackend(db)
args = deploy_backend._run_args(deploy_row, 6144, 4, 80)
run_text = " ".join(args)
check("the VPS image is hopingboyz/debian13vm",
      args[-1] == "hopingboyz/debian13vm", args[-1])
check("no command replaces the image start", "sleep" not in args)
check("docker run keeps the restart policy", "unless-stopped" in args)
check("docker run sets RAM", "RAM=6144" in args)
check("docker run sets CPU", "CPU=4" in args)
check("docker run sets DISK", "DISK=80" in args)
check("docker run sets the root password", "ROOT_PASS=pw-0" in args)
check("docker run sets the VNC password", "VNC_PASS=pw-0" in args)
check("docker run sets the brand", "BRAND_NAME=Debian" in args)
check("docker run publishes 6080, 2222 and 8006",
      ":6080" in run_text and ":2222" in run_text and ":8006" in run_text)
check("docker run mounts the /vm volume", "_data:/vm" in run_text)
check("docker run uses the random IPv4", "--ip 78.23.0.10" in run_text)
check("docker run limits the memory", "6144m" in run_text)
check("docker run publishes three different host ports",
      len(set(str(db.get(1)["ports"]).split(","))) == 3,
      str(db.get(1)["ports"]))
second_args = deploy_backend._run_args(db.get(1), 6144, 4, 80)
check("the host ports stay the same on a restart", second_args == args)

# ------------------------------------------------------------ QEMU VPS
section("QEMU VPS lifecycle")


async def qemu_cycle():
    from vps_manager import VPSManager

    manager = VPSManager(db)
    qemu = manager.qemu

    async def available():
        return True

    async def noop(*args, **kwargs):
        return None

    async def wait_ssh(row):
        return True

    async def read_log(row):
        return "some text\n  Link:  " + LINK + "\n"

    qemu.available = available
    qemu.prepare = noop
    qemu._make_seed = noop
    qemu._boot = noop
    qemu._wait_ssh = wait_ssh
    qemu._install_sshx = noop
    qemu._read_log = read_log
    qemu.pid_alive = lambda row: True
    qemu.public_key = lambda: "ssh-ed25519 AAAA selftest"

    row = db.create_vps(owner_id=888, owner_name="kvm", label="kvm-1",
                        container="goat-kvm1", password="pw", ram=1024,
                        cores=2, disk=10, port=23001, ip="78.23.0.77",
                        backend="qemu")
    row = db.update(row["id"], status="creating")
    await qemu.provision(row)
    row = db.update(row["id"], status="running")

    args = qemu._boot_args(row)
    boot = " ".join(args)
    check("QEMU boots with -enable-kvm", "-enable-kvm" in args)
    check("QEMU uses the random IPv4", "dhcpstart=78.23.0.77" in boot)
    check("QEMU uses the VPS network", "net=78.23.0.0/24" in boot)

    user_data = qemu._user_data(row)
    check("cloud-init sets the public key", "ssh_authorized_keys" in user_data)
    check("cloud-init sets the root password", "root:pw" in user_data)

    link = await qemu.sshx(row)
    check("QEMU <sshx returns an sshx.io link",
          link.startswith("https://sshx.io/s/"), link)


asyncio.run(qemu_cycle())

# --------------------------------------------------------- embeds / cogs
section("Embeds and Discord commands")
row = db.get(1)
card = utils.vps_card(row)
text = " ".join(str(field.value) for field in card.fields)
check("VPS card shows the IPv4", "78.23.0." in text)
check("VPS card never shows an ssh command", "ssh root@" not in text)
sshx_card = utils.sshx_card(row, LINK)
ssh_text = " ".join(str(field.value) for field in sshx_card.fields)
check("sshx card holds the link", LINK in ssh_text)
check("version is 1", config.VERSION == "1", config.VERSION)

try:
    import discord
    from bot import GoatTheBot
except Exception as exc:  # pragma: no cover
    check("discord.py is installed", False, str(exc))
else:
    check("discord.py is installed", True)

    import bot as bot_module

    lock, problem = bot_module.take_instance_lock()
    check("the bot takes a single instance lock", lock is not None, problem)
    second_lock, _reason = bot_module.take_instance_lock()
    check("a second bot copy is refused", second_lock is None)

    class FakeMessage:
        def __init__(self):
            self.id = 123456789
            self.embed = None
            self.view = None

        async def edit(self, **kwargs):
            self.embed = kwargs.get("embed", self.embed)
            return self

    class FakeMember:
        id = 4242
        name = "tester"
        display_name = "tester"
        mention = "<@4242>"

        async def send(self, *args, **kwargs):
            return None

    class FakeCtx:
        def __init__(self, bot, author):
            self.bot = bot
            self.author = author
            self.message = FakeMessage()
            self.sent = []

        async def send(self, **kwargs):
            message = FakeMessage()
            message.embed = kwargs.get("embed")
            message.view = kwargs.get("view")
            self.sent.append(message)
            return message

    class FakeAuthor:
        id = 1
        mention = "<@1>"
        display_name = "owner"

        def __str__(self):
            return "owner#0001"

    async def command_flow():
        bot = GoatTheBot()
        from cogs import vps as vps_cog

        await bot.add_cog(vps_cog.VPS(bot))
        cog = bot.get_cog("VPS")
        check("<create exists", bot.get_command("create") is not None)
        check("<sshx exists", bot.get_command("sshx") is not None)
        check("<manage exists", bot.get_command("manage") is not None)

        ctx = FakeCtx(bot, FakeAuthor())
        await cog.create.callback(cog, ctx, FakeMember(), 512, 1, 6)
        check("<create answers with an embed", bool(ctx.sent))
        reply = ctx.sent[0].embed
        check("<create reports the IPv4",
              reply is not None and ("78.23.0." in reply.description or
                                     any("78.23.0." in str(f.value)
                                         for f in reply.fields)),
              reply.description if reply else "no embed")

        rows = bot.db.vps_of(FakeMember.id)
        check("<create wrote the VPS to the database", len(rows) == 1)
        check("created VPS is running", rows and rows[0]["status"] == "running")

        ctx2 = FakeCtx(bot, FakeAuthor())
        await cog.sshx.callback(cog, ctx2, FakeMember())
        check("<sshx answers", bool(ctx2.sent))
        final = ctx2.sent[-1].embed
        check("<sshx gives the sshx.io link",
              final is not None and "https://sshx.io/s/" in str(final.fields))

        # A double click must not make a second VPS.
        key = (FakeAuthor().id, FakeMember.id)
        cog._busy.add(key)
        try:
            ctx3 = FakeCtx(bot, FakeAuthor())
            await cog.create.callback(cog, ctx3, FakeMember(), 512, 1, 6)
        finally:
            cog._busy.discard(key)
        check("a second <create for the same user is refused",
              len(bot.db.vps_of(FakeMember.id)) == 1,
              str(len(bot.db.vps_of(FakeMember.id))))

    asyncio.run(command_flow())

# ---------------------------------------------------------------- result
print("\n{0} passed, {1} failed".format(len(PASSED), len(FAILED)))
if FAILED:
    for name in FAILED:
        print("  failed: {0}".format(name))
    sys.exit(1)
print("SELFTEST_OK")
