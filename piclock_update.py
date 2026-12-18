"""
PicLock updates from GitHub Releases.

check() asks GitHub for the latest release of REPO. If its tag (e.g. "v1.2")
is newer than the running version and it has a PicLock.exe asset, it returns
the details. download() fetches that exe next to the running one, checks its
size and SHA-256 (GitHub's asset digest, or a PicLock.exe.sha256 asset), and
install() swaps it in: the running exe is renamed to PicLock.exe.old (Windows
allows renaming a running exe), the new one takes its name, and PicLock
restarts. The .old file is deleted on the next start.

Only the built .exe updates itself; running from source never does.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request

REPO = "naumovskimm-stack/PicLock"
API = os.environ.get("PICLOCK_UPDATE_URL") or "https://api.github.com/repos/%s/releases/latest" % REPO
ASSET = "PicLock.exe"
TIMEOUT = 15


def _ver(s):
    """'v1.2.3' -> (1, 2, 3); anything unparsable -> ()."""
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)", s or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def newer(remote, local):
    a, b = _ver(remote), _ver(local)
    n = max(len(a), len(b))
    return bool(a) and a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def can_update():
    return bool(getattr(sys, "frozen", False)) or bool(os.environ.get("PICLOCK_UPDATE_URL"))


def exe_path():
    return os.path.abspath(sys.executable)


def _get(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"User-Agent": "PicLock-updater", "Accept": accept})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def check(current_version):
    """Latest release info if it's newer than current_version, else None."""
    with _get(API) as r:
        rel = json.load(r)
    if rel.get("draft") or rel.get("prerelease"):
        return None
    tag = rel.get("tag_name", "")
    if not newer(tag, current_version):
        return None
    assets = {a.get("name"): a for a in rel.get("assets", [])}
    exe = assets.get(ASSET)
    if not exe:
        return None
    sha = None
    dig = exe.get("digest") or ""
    if dig.startswith("sha256:"):
        sha = dig.split(":", 1)[1].lower()
    elif ASSET + ".sha256" in assets:
        with _get(assets[ASSET + ".sha256"]["browser_download_url"], "application/octet-stream") as r:
            sha = r.read().decode("ascii", "replace").split()[0].lower()
    return {"version": tag.lstrip("vV"), "tag": tag, "notes": (rel.get("body") or "").strip(),
            "url": exe["browser_download_url"], "size": exe.get("size"), "sha256": sha,
            "page": rel.get("html_url", "https://github.com/%s/releases" % REPO)}


def download(info, progress=None):
    """Download the new exe next to the running one; returns its path."""
    target = exe_path() + ".new"
    h = hashlib.sha256()
    got = 0
    with _get(info["url"], "application/octet-stream") as r, open(target, "wb") as f:
        total = info.get("size") or int(r.headers.get("Content-Length") or 0)
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    try:
        if info.get("size") and got != info["size"]:
            raise IOError("download incomplete (%d of %d bytes)" % (got, info["size"]))
        if info.get("sha256") and h.hexdigest() != info["sha256"]:
            raise IOError("download damaged (checksum doesn't match)")
        if not info.get("sha256"):
            raise IOError("release has no checksum; not installing it")
    except Exception:
        try:
            os.remove(target)
        except OSError:
            pass
        raise
    return target


def install(new_file):
    """Put the downloaded exe in place of the running one. Returns the path to
    start after this instance quits."""
    cur = exe_path()
    old = cur + ".old"
    try:
        os.remove(old)
    except OSError:
        pass
    os.replace(cur, old)            # the running exe can be renamed...
    try:
        os.replace(new_file, cur)   # ...and the new one takes its place
    except Exception:
        os.replace(old, cur)
        raise
    return cur


def restart(path):
    """Start the (new) exe as a fresh process."""
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # don't reuse this run's unpacked files
    for k in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL"):
        env.pop(k, None)
    subprocess.Popen([path], env=env, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def cleanup():
    """Delete the previous version left by an update (it was still running then)."""
    if not can_update():
        return
    for p in (exe_path() + ".old", exe_path() + ".new"):
        try:
            os.remove(p)
        except OSError:
            pass
