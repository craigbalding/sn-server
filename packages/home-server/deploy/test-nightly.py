"""Portable update tests and a disposable launchd rehearsal on Tart."""
from contextlib import ExitStack
import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from unittest.mock import patch


def load(file):
    spec = importlib.util.spec_from_file_location(file.stem, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


here = Path(__file__).resolve().parent
update = load(here / "nightly-update.py")
smoke = load(here / "test-standalone.py")


def portable(root):
    root.mkdir()
    state = root.parent / "state"
    state.mkdir(mode=0o700)
    note = state / "note"
    note.write_text("before promotion")
    plist = root.parent / "service.plist"
    prior = plistlib.dumps(dict(Label="fixture", ProgramArguments=[
        str(root / "old" / update.DEPLOY / "start.sh"), str(state), "https://fixture.invalid", "3127"]))
    new = root / "new" / update.DEPLOY / "start.sh"
    plist.write_bytes(prior)

    def clone(*args):
        assert args[:2] == ("/bin/cp", "-cRp")
        shutil.copytree(*args[2:])

    def fail_health(gated=False):
        if gated:
            assert (state / update.HOLD).exists()
            note.write_text("trial migration")
            raise RuntimeError("simulated failure")

    with ExitStack() as stack:
        stack.enter_context(patch.object(update, "PLIST", plist))
        stack.enter_context(patch.object(update, "run", clone))
        window = stack.enter_context(patch.object(update, "in_window", return_value=False))
        for name in ("job", "start", "stop"):
            stack.enter_context(patch.object(update.Service, name, return_value="loaded"))
        verify = stack.enter_context(patch.object(update.Service, "verify", side_effect=fail_health))
        update.promote(root, prior, new, "abc")
        assert plist.read_bytes() == prior and not (root / "last-promotion").exists()
        window.return_value = True
        try:
            update.promote(root, prior, new, "abc")
        except RuntimeError as err:
            assert str(err) == "simulated failure"
        else:
            raise AssertionError("Expected failed health check")
        assert plist.read_bytes() == prior and note.read_text() == "before promotion"
        assert (root / "last-promotion/failed-state/note").read_text() == "trial migration"
        assert (root / "rejected").read_text() == "abc"
        verify.side_effect = None
        # Simulate the updater disappearing with a complete trial snapshot.
        def interrupt(gated=False):
            if gated:
                raise KeyboardInterrupt
        verify.side_effect = interrupt
        try:
            update.promote(root, prior, new, "def")
        except KeyboardInterrupt:
            pass
        assert (root / "transaction/phase").read_text() == "trial"
        update.recover(root)
        assert plist.read_bytes() == prior and not (state / update.HOLD).exists()
        verify.side_effect = None
        with patch.object(update, "recover", side_effect=KeyboardInterrupt):
            try:
                update.promote(root, prior, new, "fed")
            except KeyboardInterrupt:
                pass
        assert (root / "transaction/phase").read_text() == "accepted"
        (state / update.HOLD).unlink()
        note.write_text("accepted client write")
        update.recover(root)
        assert note.read_text() == "accepted client write"
        assert plistlib.loads(plist.read_bytes())["ProgramArguments"][0] == str(new)
        print("PASS window, failed trial, interrupted trial, committed release and retained writes")


def scheduler(root):
    root.mkdir()
    plist = root / "service.plist"
    args = ["/installed/start.sh", "/private/state", "https://fixture.invalid", "3127"]
    old, new = "a" * 40, "b" * 40
    def configure():
        plist.write_bytes(plistlib.dumps(dict(Label=update.LABEL, ProgramArguments=args)))
    configure()
    with ExitStack() as stack:
        stack.enter_context(patch.object(update, "ROOT", root))
        stack.enter_context(patch.object(update, "PLIST", plist))
        fetch = stack.enter_context(patch.object(update, "main_head", return_value=old))
        build = stack.enter_context(patch.object(update, "stage", return_value=Path("/tested/start.sh")))
        promote = stack.enter_context(patch.object(update, "promote"))
        window = stack.enter_context(patch.object(update, "in_window", return_value=False))
        update.tick()
        build.assert_called_once()
        promote.assert_not_called()
        window.return_value = True
        fetch.side_effect = [old, new]
        update.tick()
        promote.assert_not_called()
        fetch.side_effect = None
        update.tick()
        promote.assert_called_once_with(root, plist.read_bytes(), build.return_value, old)
        promote.reset_mock()
        build.reset_mock()
        args[0] = str(root / "releases" / old / update.DEPLOY / "start.sh")
        configure()
        update.tick()
        fetch.return_value = new
        (root / "rejected").write_text(new)
        update.tick()
        build.assert_not_called()
        promote.assert_not_called()
        print("PASS polling, changed main, eligible promotion, already live and rejected revision")


def tart(lab, fresh_install=False):
    if sys.platform != "darwin" or os.getuid() == 0:
        sys.exit("Run as the service user on the disposable Apple Silicon Tart VM.")
    repo = subprocess.check_output(["git", "-C", here, "rev-parse", "--show-toplevel"], text=True).strip()
    rev = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    if fresh_install:
        parent = update.TOOLS.parent
        if os.path.lexists(parent):
            sys.exit(f"Fresh-install test needs a disposable guest snapshot where {parent} is absent.")
        subprocess.run([here / "install-updater.sh", "--helpers-only"], check=True)
        info = parent.lstat()
        assert stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o755
        assert info.st_uid == 0 and info.st_gid == 0
        print("PASS fresh helper parent (root:wheel 0755)", flush=True)
    candidate = update.stage(lab, repo, rev)
    baseline = lab / "baseline"
    baseline.symlink_to(lab / "releases" / rev)
    state = lab / "fixture-state"
    state.mkdir(mode=0o700)
    root = lab / "update-test"
    root.mkdir()
    plist = lab / "service.plist"
    port = smoke.free_port()
    name = "org.standardnotes.update-rehearsal." + uuid.uuid4().hex
    with smoke.tls_proxy(lab, port) as (origin, _), ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, CURL_CA_BUNDLE=str(lab / "cert.pem")))
        stack.enter_context(patch.object(update, "PLIST", plist))
        config = plistlib.loads((here / "org.standardnotes.home-server.plist").read_bytes())
        config.update(Label=name, ProgramArguments=[str(baseline / update.DEPLOY / "start.sh"),
                      str(state), origin, str(port)], StandardOutPath=str(lab / "out"), StandardErrorPath=str(lab / "err"))
        prior = plistlib.dumps(config)
        plist.write_bytes(prior)
        job = update.Service(plist, config)
        job.start()
        stack.callback(job.stop)
        job.verify()
        secrets = (state / "secrets.json").read_bytes()
        with patch.object(update, "in_window", return_value=False):
            update.promote(root, prior, candidate, rev)
            assert plist.read_bytes() == prior and not (root / "transaction").exists()
        check = update.Service.verify
        def fail_after_start(service, gated=False):
            check(service, gated)
            if gated:
                (service.state / "rehearsal-only").touch()
                raise RuntimeError("intentional failed trial")
        with patch.object(update, "in_window", return_value=True):
            with patch.object(update.Service, "verify", fail_after_start):
                try:
                    update.promote(root, prior, candidate, rev)
                except RuntimeError as err:
                    assert str(err) == "intentional failed trial"
                else:
                    raise AssertionError("Expected rollback")
            assert plist.read_bytes() == prior and not (state / "rehearsal-only").exists()
            job.verify()
            update.promote(root, prior, candidate, rev)
            assert plistlib.loads(plist.read_bytes())["ProgramArguments"][0] == str(candidate)
        assert (state / "secrets.json").read_bytes() == secrets and not (state / update.HOLD).exists()
        print("PASS", rev, "scheduled build path, real launchd trial, rollback and promotion")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="sn-nightly-test-") as directory:
        lab = Path(directory).resolve()
        portable(lab / "portable")
        scheduler(lab / "scheduler")
        if sys.argv[1:] in (["--tart"], ["--tart-fresh"]):
            tart(lab, fresh_install=sys.argv[1] == "--tart-fresh")
