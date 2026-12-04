"""Build merged main as sn-build. Promote a tested release in the mini's local window."""
import fcntl
import os
from pathlib import Path
import plistlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from urllib.parse import urlsplit


TOOLS = Path("/Library/PrivilegedHelperTools/org.standardnotes.home-server-update")
ROOT = Path.home() / "Library/Application Support/Standard Notes Home Server Updates"
LABEL = "org.standardnotes.home-server"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
DEPLOY = Path("packages/home-server/deploy")
REPO = "https://github.com/craigbalding/sn-server.git"
# These files run outside the build sandbox or define its trust boundary.
PINNED = ("test-build-account.sh", "test-standalone.py", "start.sh", "seatbelt-exec.sh",
          "home-server.sb", "build-account.sb", "worker", "nightly-update.py", "install-updater.sh")
HOLD = ".sn-promotion-pending"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    sync_dir(path.parent)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def in_window():
    return datetime.now().hour == 3


def main_head(mirror):
    if not mirror.exists():
        run("/usr/bin/git", "init", "--quiet", "--bare", mirror)
    git = ("/usr/bin/git", "-C", mirror, "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=")
    run(*git, "fetch", "--quiet", "--no-tags", "--depth=1", REPO,
        "+refs/heads/main:refs/heads/main", timeout=180)
    return run(*git, "rev-parse", "--verify", "refs/heads/main^{commit}", capture_output=True,
               text=True).stdout.strip()


def stage(root, mirror, rev):
    releases = root / "releases"
    releases.mkdir(exist_ok=True)
    dest = releases / rev
    for name in PINNED:
        data = run("/usr/bin/git", "-C", mirror, "show", f"{rev}:{DEPLOY}/{name}", capture_output=True).stdout
        if data != (TOOLS / name).read_bytes():
            raise RuntimeError(f"Review changes to {name} and reinstall the updater from the reviewed checkout.")
    if not dest.exists():
        partial = releases / "building"
        if partial.exists():
            shutil.rmtree(partial)
        run(TOOLS / "test-build-account.sh", "--unattended", mirror, rev, partial)
        partial.rename(dest)
    return dest / DEPLOY / "start.sh"


class Service:
    def __init__(self, path, config):
        self.plist = path
        self.domain = f"gui/{os.getuid()}"
        self.target = self.domain + "/" + config["Label"]
        argv = config["ProgramArguments"]
        if len(argv) != 4 or config.get("Program") is not None:
            raise ValueError("Expected the four Home Server launcher arguments from the macOS guide")
        launcher, state, self.origin, port = argv
        self.port = int(port)
        self.state = Path(state)
        if (not Path(launcher).is_absolute() or not launcher.endswith("/" + str(DEPLOY / "start.sh"))
                or not self.state.is_absolute() or self.state.resolve() != self.state):
            raise ValueError("Use absolute launcher and physical state paths from the guide")
        url = urlsplit(self.origin)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
            raise ValueError("Expected the HTTPS origin from the service plist")

    def job(self):
        p = subprocess.run(("/bin/launchctl", "print", self.target), capture_output=True, text=True)
        if p.returncode and "Could not find service" in p.stderr:
            return None
        p.check_returncode()
        return p.stdout

    def stop(self):
        job = self.job()
        if job is not None:
            pid = re.search(r"^\s*pid = (\d+)$", job, re.M)
            run("/bin/launchctl", "bootout", self.target)
            if pid:
                for _ in range(120):
                    try:
                        os.kill(int(pid[1]), 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError("Previous service process is still running")
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", self.port)) == 0:
                raise RuntimeError("The configured port is still occupied")

    def start(self):
        if self.job() is None:
            run("/bin/launchctl", "bootstrap", self.domain, self.plist)

    def verify(self, gated=False):
        for origin in (f"http://127.0.0.1:{self.port}", self.origin):
            checks = [("/healthcheck", b"OK\n200")]
            if gated:
                checks.append(("/", b"Promotion pending\n503"))
            for path, expected in checks:
                for _ in range(12):
                    p = subprocess.run(("/usr/bin/curl", "-q", "--silent", "--noproxy", "*", "--max-time", "3",
                                        "-w", "\n%{http_code}", origin + path), capture_output=True)
                    if p.returncode == 0 and p.stdout == expected:
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError(f"Health check failed at {origin + path} (expected {expected!r})")


def record(tx, phase):
    atomic(tx / "phase", phase.encode())


def discard_preparation(root, tx):
    scratch = root / "preparing"
    tx.rename(scratch)
    shutil.rmtree(scratch)


def finish(root, tx):
    previous = root / "last-promotion"
    if previous.exists():
        shutil.rmtree(previous)
    tx.rename(previous)


def recover(root):
    tx = root / "transaction"
    if not tx.exists():
        return
    old = (tx / "prior.plist").read_bytes()
    service = Service(PLIST, plistlib.loads(old))
    phase = (tx / "phase").read_text()
    if phase == "accepted":
        # The decision precedes admission of client writes. Never rewind after it.
        (service.state / HOLD).unlink(missing_ok=True)
        service.start()
        service.verify()
    else:
        if phase in ("trial", "rollback"):
            # A candidate may have migrated SQLite. Restore the stopped snapshot once.
            backup = tx / "snapshot"
            if not backup.is_dir():
                # Only a previously completed restore may have consumed the snapshot.
                restored = phase == "rollback" and (tx / "failed-state").is_dir() and service.state.is_dir()
                if not restored:
                    raise RuntimeError(f"Recovery snapshot missing at {backup}. Inspect the stopped-state backup.")
            record(tx, "rollback")
            if backup.is_dir():
                service.stop()
                PLIST.unlink(missing_ok=True)
                sync_dir(PLIST.parent)
                if service.state.exists():
                    service.state.rename(tx / "failed-state")
                backup.rename(service.state)
                sync_dir(tx)
                sync_dir(service.state.parent)
            atomic(root / "rejected", (tx / "revision").read_bytes())
        elif phase != "prepared":
            raise ValueError("Unexpected transaction phase " + phase)
        atomic(PLIST, old)
        service.start()
        service.verify()
        if phase == "prepared":
            discard_preparation(root, tx)
            return
    finish(root, tx)


def promote(root, original, candidate, rev):
    config = plistlib.loads(original)
    service = Service(PLIST, config)
    state = service.state
    if (state.stat().st_uid != os.getuid() or stat.S_IMODE(state.stat().st_mode) != 0o700
            or state.stat().st_dev != root.stat().st_dev or state == root or state in root.parents
            or root in state.parents or (state / HOLD).exists()):
        raise RuntimeError("Expected separate private live and updater directories on the same volume")
    if service.job() is None:
        raise RuntimeError("The service LaunchAgent must already be running")
    service.verify()
    if PLIST.read_bytes() != original or not in_window():
        return
    tx = root / "transaction"
    prep = root / "preparing"
    if prep.exists():
        shutil.rmtree(prep)
    prep.mkdir()
    atomic(prep / "prior.plist", original)
    atomic(prep / "revision", rev.encode())
    record(prep, "prepared")
    prep.rename(tx)
    sync_dir(root)
    try:
        if not in_window():
            discard_preparation(root, tx)
            return
        service.stop()
        # A new login must not load the old job against a partially migrated state.
        PLIST.unlink()
        sync_dir(PLIST.parent)
        run("/bin/cp", "-cRp", state, tx / "snapshot")
        if not in_window():
            recover(root)
            return
        # The snapshot is untouched. Recovery can now replace the entire live tree.
        record(tx, "trial")
        atomic(state / HOLD, b"")
        config["ProgramArguments"][0] = str(candidate)
        atomic(PLIST, plistlib.dumps(config))
        service.start()
        service.verify(gated=True)
        if not in_window():
            raise RuntimeError("Trial did not finish in the promotion window")
        record(tx, "accepted")
    except Exception:
        recover(root)
        raise
    recover(root)


def tick():
    recover(ROOT)  # Always recover first, including after a missed wake or a reboot.
    original = PLIST.read_bytes()
    config = plistlib.loads(original)
    if config["Label"] != LABEL:
        raise ValueError("Unexpected Home Server LaunchAgent label")
    mirror = ROOT / "source.git"
    rev = main_head(mirror)
    if not re.fullmatch("[0-9a-f]{40}", rev):
        raise ValueError("Expected a complete Git commit ID")
    live = Path(config["ProgramArguments"][0])
    releases = ROOT / "releases"
    previous = ROOT / "last-promotion/prior.plist"
    keep = {live, releases / rev / DEPLOY / "start.sh"}
    if previous.exists():
        keep.add(Path(plistlib.loads(previous.read_bytes())["ProgramArguments"][0]))
    if releases.exists():
        for directory in releases.iterdir():
            if re.fullmatch("[0-9a-f]{40}", directory.name) and directory / DEPLOY / "start.sh" not in keep:
                shutil.rmtree(directory)
    if live == releases / rev / DEPLOY / "start.sh":
        return
    rejected = ROOT / "rejected"
    if rejected.exists() and rejected.read_text() == rev:
        return
    candidate = stage(ROOT, mirror, rev)
    if in_window() and main_head(mirror) == rev:
        print("Starting live trial of", rev, flush=True)
        promote(ROOT, original, candidate, rev)


if __name__ == "__main__":
    if sys.platform != "darwin" or os.getuid() == 0:
        sys.exit("Run the updater as the Home Server user on macOS.")
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(0)
        tick()
