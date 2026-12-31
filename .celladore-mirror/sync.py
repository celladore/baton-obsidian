"""Prepare a reviewable source-only mirror patch from an approved public release."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

HOST = "obsidian"
CANONICAL = "https://github.com/celladore/celladore-plugins.git"
RELEASE_API = "https://api.github.com/repos/celladore/celladore-plugins/releases/tags/"
SUBTREE = f"plugins/baton/providers/{HOST}"
MANIFEST = "gemini-extension.json" if HOST == "gemini" else "manifest.json"
ID_FIELD = "name" if HOST == "gemini" else "id"
PLUGIN_ID = "baton" if HOST == "gemini" else "celladore-baton"
META = ".celladore-mirror/"
PROVENANCE = META + "provenance.json"
LOCAL_FILES = {PROVENANCE, META + "sync.py", META + "test_sync.py", META + "SYNC.md"}
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
VERSION_RE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
TAG_RE = re.compile(r"baton-v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?\Z")


class SyncError(RuntimeError):
    pass


def git(repo, *args, stdin=None):
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "credential.helper=",
         "-c", "core.autocrlf=false", *args],
        input=stdin, capture_output=True, env=env,
    )
    if result.returncode:
        raise SyncError(f"git {args[0]} failed ({result.returncode}): "
                        + result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def git_text(repo, *args):
    return git(repo, *args).decode("utf-8").strip()


def version_tuple(value):
    if not isinstance(value, str) or not VERSION_RE.fullmatch(value):
        raise SyncError("Expected a numeric x.y.z version")
    return tuple(map(int, value.split(".")))


def validate_target(tag, commit, tree, version):
    if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
        raise SyncError("Use an explicit Baton canonical release tag, never main")
    if not isinstance(commit, str) or not SHA_RE.fullmatch(commit):
        raise SyncError("Expected full lowercase 40-hex canonical commit")
    if not isinstance(tree, str) or not SHA_RE.fullmatch(tree):
        raise SyncError("Expected full lowercase 40-hex canonical provider tree")
    version_tuple(version)


def encode_provenance(p):
    return (json.dumps(p, indent=2, sort_keys=True) + "\n").encode("utf-8")


def load_provenance(repo):
    p = json.loads(git(repo, "show", f"HEAD:{PROVENANCE}"))
    required = {"canonical", "host", "subtree", "release_tag", "commit", "tree",
                "version", "license_blob"}
    if set(p) != required or p["canonical"] != CANONICAL or p["host"] != HOST \
            or p["subtree"] != SUBTREE:
        raise SyncError("Unexpected repository-local provenance")
    validate_target(p["release_tag"], p["commit"], p["tree"], p["version"])
    if not isinstance(p["license_blob"], str) or not SHA_RE.fullmatch(p["license_blob"]):
        raise SyncError("Invalid recorded license blob")
    return p


def published_release(tag):
    """A real non-draft canonical release is required; no credentials are sent."""
    url = RELEASE_API + urllib.parse.quote(tag, safe="")
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                             "User-Agent": "Celladore-Baton-mirror"})
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            body = json.load(response)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise SyncError(f"Unable to verify public canonical release {tag}: {exc}") from exc
    if body.get("tag_name") != tag or body.get("draft") is not False:
        raise SyncError(f"Canonical release {tag} is not published")


def entries(repo, tree, *, source):
    """List exact mode/type/blob/path records. No checkout, symlinks, or submodules."""
    result = {}
    for record in git(repo, "ls-tree", "-r", "-z", tree).split(b"\0"):
        if not record:
            continue
        header, path_bytes = record.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split(" ")
        path = path_bytes.decode("utf-8", "strict")
        parts = PurePosixPath(path).parts
        if (not parts or path.startswith("/") or "\\" in path or
                any(p.casefold() in {".", "..", ".git"} for p in parts)):
            raise SyncError(f"Unsafe source path: {path!r}")
        if mode not in {"100644", "100755"} or kind != "blob":
            raise SyncError(f"Non-regular tracked source path: {path}")
        if path.casefold().startswith(META.casefold()) or path.casefold() == META[:-1].casefold():
            if source or path not in LOCAL_FILES:
                raise SyncError(f"Reserved repository-local management path: {path}")
            continue
        if path.casefold() in {p.casefold() for p in result}:
            raise SyncError(f"Case-conflicting source path: {path}")
        result[path] = (mode, kind, oid)
    return result


def read_manifest(repo, tree):
    m = json.loads(git(repo, "show", f"{tree}:{MANIFEST}"))
    if m.get(ID_FIELD) != PLUGIN_ID:
        raise SyncError("Unexpected host manifest identity")
    version_tuple(m.get("version"))
    return m["version"]


def verify_release(repo, remote, tag, commit, tree, version, license_blob, release_lookup):
    validate_target(tag, commit, tree, version)
    release_lookup(tag)
    git(repo, "fetch", "--no-tags", "--depth=1", remote, f"refs/tags/{tag}")
    actual_commit = git_text(repo, "rev-parse", "FETCH_HEAD^{commit}")
    if actual_commit != commit:
        raise SyncError(f"Canonical release tag moved or commit mismatch: {actual_commit}")
    actual_tree = git_text(repo, "rev-parse", f"{actual_commit}:{SUBTREE}")
    if actual_tree != tree or git_text(repo, "cat-file", "-t", actual_tree) != "tree":
        raise SyncError(f"Canonical provider tree mismatch: {actual_tree}")
    files = entries(repo, actual_tree, source=True)
    if files.get("LICENSE", ("", "", ""))[2] != license_blob:
        raise SyncError("License changed; separate owner approval is required")
    if read_manifest(repo, actual_tree) != version:
        raise SyncError("Canonical manifest version mismatch")
    return files


def with_provenance(repo, tree, provenance_bytes):
    git(repo, "read-tree", tree)
    oid = git(repo, "hash-object", "-w", "--stdin", stdin=provenance_bytes).decode().strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"100644,{oid},{PROVENANCE}")
    return git_text(repo, "write-tree")


def prepare(repo, target=None, *, remote=CANONICAL, release_lookup=published_release):
    """Return a deterministic binary Git patch or None, without editing the checkout."""
    repo = Path(repo).resolve()
    if Path(git_text(repo, "rev-parse", "--show-toplevel")).resolve() != repo:
        raise SyncError("Run from the dedicated derived repository root")
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
        raise SyncError("Derived checkout must be clean before a drift check or update")
    base = load_provenance(repo)
    if target is None:
        target = (base["release_tag"], base["commit"], base["tree"], base["version"])
    validate_target(*target)
    with tempfile.TemporaryDirectory(prefix="baton-mirror-") as path:
        clone = Path(path)
        git(clone, "init", "--quiet")
        old = (base["release_tag"], base["commit"], base["tree"], base["version"])
        old_files = verify_release(clone, remote, *old, base["license_blob"], release_lookup)
        if entries(repo, "HEAD", source=False) != old_files:
            raise SyncError("Derived tracked source drifted from its pinned canonical tree")
        if read_manifest(repo, "HEAD") != base["version"]:
            raise SyncError("Derived manifest version drift")
        if target == old:
            return None
        new_files = verify_release(clone, remote, *target, base["license_blob"], release_lookup)
        if new_files == old_files:
            return None  # No source change: do not bump provenance for unrelated releases.
        tag, commit, tree, version = target
        if version_tuple(version) <= version_tuple(base["version"]):
            raise SyncError("Changed provider source must have a newer manifest version")
        new = dict(base, release_tag=tag, commit=commit, tree=tree, version=version)
        old_root = with_provenance(clone, base["tree"], git(repo, "show", f"HEAD:{PROVENANCE}"))
        new_root = with_provenance(clone, tree, encode_provenance(new))
        return git(clone, "-c", "diff.algorithm=myers", "diff", "--binary", "--full-index",
                   "--no-color", "--no-renames", "--no-ext-diff", "--no-textconv",
                   "--src-prefix=a/", "--dst-prefix=b/", old_root, new_root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag")
    parser.add_argument("--commit")
    parser.add_argument("--tree")
    parser.add_argument("--version")
    parser.add_argument("--output", type=Path, help="New patch file outside the repository")
    args = parser.parse_args()
    target = (args.tag, args.commit, args.tree, args.version)
    if any(target) and not all(target):
        parser.error("--tag, --commit, --tree and --version must be provided together")
    if args.output and not all(target):
        parser.error("--output requires explicit target release inputs")
    repo = Path(__file__).resolve().parent.parent
    try:
        output = args.output.resolve() if args.output else None
        if output and output.is_relative_to(repo):
            raise SyncError("Write the review patch outside the derived checkout")
        if output and output.exists():
            raise SyncError("Refusing to overwrite an existing patch file")
        patch = prepare(repo, target if all(target) else None)
        if patch is None:
            print("Pinned source matches; no provider source change. No patch written.")
            return
        if not output:
            print("Verified provider update available. Supply --output to prepare a review patch.")
            return
        with output.open("xb") as handle:
            handle.write(patch)
        print(f"Prepared {output}; review and apply manually. Nothing was published.")
    except (SyncError, OSError, ValueError) as exc:
        parser.exit(1, f"Mirror stopped: {exc}\n")


if __name__ == "__main__":
    main()
