#!/usr/bin/env python3
"""Compare two Git trees as data. Requires Python 3 and the system PyYAML package."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
import subprocess
import sys
from urllib.parse import quote
from urllib.request import urlopen
from zipfile import ZipFile

import yaml


HOOKS = {"preinstall", "install", "postinstall"}
NATIVE = {".node", ".dylib", ".so", ".dll", ".exe", ".wasm", ".a", ".gyp", ".gypi"}
BINARY_MAGIC = {b"\x7fELF", b"\0asm", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}
MANIFEST = re.compile(r"node_modules/(?:@[^/]+/)?[^/]+/package\.json")
NAME = re.compile(r"(?:@[a-zA-Z0-9_.-]+/)?[a-zA-Z0-9_.-]+")
VERSION = re.compile(r"(\d+)\.\d+\.\d+(?:[-+][\w.+-]+)?")
STABLE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
REVIEW, COOLDOWN = 2, 3


def git(*args):
    return subprocess.check_output(["git", *args])


def tree(ref):
    tree_id = git("rev-parse", "--verify", "--end-of-options", ref + "^{tree}").decode().strip()
    files = {}
    for entry in git("ls-tree", "-rz", tree_id).split(b"\0"):
        if entry:
            header, path = entry.split(b"\t", 1)
            files[path.decode()] = header.split()[2].decode()
    return files


def blob(oid):
    if int(git("cat-file", "-s", oid)) > 64 * 1024 * 1024:
        raise ValueError(f"Oversized Git object {oid}")
    return git("cat-file", "blob", oid)


def hooks(manifest):
    return {k: v for k, v in manifest.get("scripts", {}).items() if k in HOOKS}


def is_native(archive, member):
    if member.is_dir():
        return False
    if PurePosixPath(member.filename).suffix.lower() in NATIVE:
        return True
    with archive.open(member) as f:
        return f.read(4) in BINARY_MAGIC


@lru_cache(maxsize=None)
def package(oid):
    data = blob(oid)
    with ZipFile(BytesIO(data)) as archive:
        manifests = [i for i in archive.infolist() if MANIFEST.fullmatch(i.filename)]
        if len(manifests) != 1 or manifests[0].file_size > 1024 * 1024:
            raise ValueError(f"Unknown package archive layout {oid}")
        manifest = json.loads(archive.read(manifests[0]))
        name, version = manifest["name"], manifest["version"]
        if not NAME.fullmatch(name) or not VERSION.fullmatch(version):
            raise ValueError(f"Unknown package identity in {oid}")
        signals = [f"{hook} ({command[:200]})" for hook, command in sorted(hooks(manifest).items())]
        if "binary" in manifest or any(is_native(archive, i) for i in archive.infolist()):
            signals.append("native build or binary")
    return name, version, hashlib.sha512(data).hexdigest(), signals


def index(files):
    lock = yaml.safe_load(blob(files["yarn.lock"]))
    if lock.pop("__metadata")["version"] != 8:
        raise ValueError("Unsupported Yarn lockfile format")
    entries, descriptors = {}, {}
    for keys, entry in lock.items():
        loc = entry["resolution"]
        entries[loc] = entry
        for key in keys.split(", "):
            descriptors[key] = loc

    archives = defaultdict(set)
    signals = defaultdict(set)
    for path, oid in files.items():
        if path.startswith(".yarn/cache/") and path.endswith(".zip"):
            name, version, digest, markers = package(oid)
            archives[name, version].add(digest)
            signals[name].update(markers)

    # Follow the locked dependencies of hooks and native packages. A hook's text
    # can stay identical while a helper package that it loads changes.
    graph, edges = defaultdict(set), defaultdict(set)
    for loc, entry in entries.items():
        parent = loc[:loc.index("@", 1)]
        # A peer can supply code used by the hook at runtime. Include every
        # provider with that name when its concrete version is ambiguous.
        graph[parent].update(entry.get("peerDependencies", {}))
        for dep, spec in entry.get("dependencies", {}).items():
            target = descriptors[f"{dep}@{spec}"]
            name = target[:target.index("@", 1)]
            graph[parent].add(name)
            edges[parent, dep].add((name, entries[target]["version"]))
    sensitive = {name for name, why in signals.items() if why}
    pending = list(sensitive)
    while pending:
        for dep in graph[pending.pop()] - sensitive:
            sensitive.add(dep)
            pending.append(dep)
    return entries, archives, signals, sensitive, edges


@lru_cache(maxsize=None)
def publish_times(name):
    url = "https://registry.npmjs.org/" + quote(name, safe="")
    with urlopen(url, timeout=15) as response:
        return json.load(response)["time"]


def published(name, version):
    return datetime.fromisoformat(publish_times(name)[version].replace("Z", "+00:00"))


def version_bump_only(base, head):
    """Narrower than a clear security screen: only an actual dependency update."""
    changed = {p for p in base.keys() | head.keys() if base.get(p) != head.get(p)}
    if "yarn.lock" not in changed:
        return False
    for path in changed - {"yarn.lock", ".pnp.cjs"}:
        if re.fullmatch(r"\.yarn/cache/[^/]+\.zip", path):
            continue
        if not re.fullmatch(r"(?:packages/[^/]+/)?package\.json", path) or path not in base or path not in head:
            return False
        before, after = (json.loads(blob(files[path])) for files in (base, head))
        for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            if before.pop(field, {}).keys() != after.pop(field, {}).keys():
                return False
        if before != after:
            return False

    def npm_versions(files):
        versions = defaultdict(set)
        for entry in yaml.safe_load(blob(files["yarn.lock"])).values():
            name, sep, version = entry.get("resolution", "").partition("@npm:")
            if sep:
                versions[name].add(version)
        return versions

    old, new = npm_versions(base), npm_versions(head)
    bumped = False
    for name in old.keys() & new.keys():
        removed = old[name] - new[name]
        for version in new[name] - old[name]:
            target = STABLE.fullmatch(version)
            if not target:
                return False
            previous = [STABLE.fullmatch(v) for v in removed or old[name]]
            target_tuple = tuple(map(int, target.groups()))
            if not any(m and m[1] == target[1] and tuple(map(int, m.groups())) < target_tuple for m in previous):
                return False
            bumped = True
    return bumped


def inspect(base, head, lookup=published, now=None):
    now = now or datetime.now(timezone.utc)
    reasons, young = set(), set()
    changed = {p for p in base.keys() | head.keys() if base.get(p) != head.get(p)}
    if not changed:
        return reasons, young
    relevant = False
    manifests = {p for p in base.keys() | head.keys()
                 if p == "package.json" or re.fullmatch(r"packages/[^/]+/package\.json", p)}
    for p in changed | manifests:
        if p == "yarn.lock" or p.startswith(".yarn/cache/"):
            relevant = True
        elif p in manifests:
            old, new = (json.loads(blob(t[p])) if p in t else {} for t in (base, head))
            if hooks(old) or hooks(new):
                reasons.add(f"Review workspace install-hook inputs for {p}")
            fields = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                      "resolutions", "dependenciesMeta", "packageManager", "workspaces")
            if p in changed and any(old.get(k) != new.get(k) for k in fields):
                relevant = True
                if "yarn.lock" not in changed or any(old.get(k) != new.get(k) for k in
                                                     ("packageManager", "dependenciesMeta", "workspaces")):
                    reasons.add(f"Review dependency settings in {p}")
        elif p.startswith((".yarn/", ".github/workflows/")) or p in {
                ".yarnrc.yml", ".pnp.loader.mjs", ".github/dependabot.yml", "scripts/review-dependencies.py",
                "packages/home-server/deploy/test-build-account.sh", "packages/home-server/deploy/build-account.sb"}:
            reasons.add(f"Toolchain, policy or native build input changed: {p}")
        elif p == ".pnp.cjs":
            # Ignore only Yarn's literal JSON payload when the lock also changes.
            def loader(files):
                text = blob(files[p]).decode()
                m = re.search(r"(?m)^const RAW_RUNTIME_STATE =\n'([^']*)';$", text)
                if not m:
                    return text
                json.loads(m[1].replace("\\\n", ""))
                return text[:m.start()] + text[m.end():]
            if "yarn.lock" not in changed or p not in base or p not in head or loader(base) != loader(head):
                reasons.add("Yarn PnP loader changed")
    if not relevant:
        return reasons, young

    old, old_cache, old_signals, old_sensitive, old_edges = index(base)
    new, new_cache, new_signals, new_sensitive, new_edges = index(head)
    new_checksums = {e["checksum"].split("/")[-1] for e in new.values() if e.get("checksum")}
    affected = set()
    for loc in sorted(old.keys() | new.keys()):
        if old.get(loc) == new.get(loc):
            continue
        name, source = loc[:loc.index("@", 1)], loc[loc.index("@", 1) + 1:]
        affected.add(name)
        if source.startswith("workspace:"):
            continue
        if not source.startswith("npm:") or not NAME.fullmatch(name) or not VERSION.fullmatch(source[4:]):
            reasons.add(f"Changed non-registry or unfamiliar resolution: {loc}")
            continue
        if loc not in new:
            continue
        version = source[4:]
        checksum = new[loc].get("checksum")
        if not checksum or checksum.split("/")[-1] not in new_cache.get((name, version), set()):
            reasons.add(f"Cannot match {loc} to an inspected archive")
        if loc in old:
            if old[loc].get("checksum") != checksum:
                reasons.add(f"Checksum changed for existing version {loc}")
            continue
        try:
            eligible = lookup(name, version) + timedelta(days=7)
            if eligible > now:
                young.add(f"{name}@{version} reaches seven days at {eligible.isoformat()}")
        except (OSError, KeyError, ValueError, TypeError) as err:
            reasons.add(f"Publication time unavailable for {loc}: {type(err).__name__}")

    for key in old_cache.keys() | new_cache.keys():
        if old_cache.get(key) != new_cache.get(key):
            name, version = key
            affected.add(name)
            loc = f"{name}@npm:{version}"
            if old.get(loc) == new.get(loc) or (key in old_cache and key in new_cache):
                reasons.add(f"Archive changed without a registry version change: {name}@{version}")
            if loc in new and key not in new_cache:
                reasons.add(f"Missing package archive for {name}@{version}")
            added = new_cache.get(key, set()) - old_cache.get(key, set())
            if added - new_checksums:
                reasons.add(f"Unverified archive checksum for {name}@{version}")
    for edge in old_edges.keys() & new_edges.keys():
        before, after = old_edges[edge], new_edges[edge]
        if before != after:
            affected.add(edge[0])
            affected.update(n for n, _ in before | after)
            old_majors, new_majors = ({(n, v.split(".")[0]) for n, v in s} for s in (before, after))
            if old_majors != new_majors:
                reasons.add(f"Major or package identity changed: {edge[0]} → {edge[1]} "
                            f"({sorted(before)} → {sorted(after)})")
    for name in affected & (old_sensitive | new_sensitive):
        markers = old_signals.get(name, set()) | new_signals.get(name, set())
        versions = [sorted(v for n, v in cache if n == name) for cache in (old_cache, new_cache)]
        reasons.add(f"{name} {versions[0]} → {versions[1]}: "
                    f"{', '.join(sorted(markers)) or 'dependency of an install hook or native package'}")
    return reasons, young


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-bump-only", action="store_true", help="check the scope for unattended merge")
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()
    base, head = tree(args.base), tree(args.head)
    if args.version_bump_only:
        raw = git("diff-tree", "-r", "--raw", "--no-renames", "--no-commit-id", "-z", args.base, args.head)
        for header in raw.split(b"\0")[:-1:2]:
            before, after = header.lstrip(b":").split()[:2]
            if (before != after and b"000000" not in (before, after)) or any(
                    mode not in {b"100644", b"100755", b"000000"} for mode in (before, after)):
                sys.exit(REVIEW)
        sys.exit(0 if version_bump_only(base, head) else REVIEW)
    reasons, young = inspect(base, head)
    for line in sorted(reasons | young):
        print("-", ascii(line))
    print("Within seven-day cooldown" if young else "Operator review required" if reasons else "Dependency screen passed")
    sys.exit(COOLDOWN if young else REVIEW if reasons else 0)
