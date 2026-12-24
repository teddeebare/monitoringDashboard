"""The Files page: browse, upload, download and tidy folders on the dashboard's
own machine.

Which folders can be reached is set in files.local.json beside this file (or
the path in WYRMWATCH_FILES_CONFIG), on the server only; nothing in the web
interface can change it. Without that file the page reaches nothing.

    {"max_upload_mb": 4096,
     "roots": [{"name": "Media", "path": "/media"},
               {"name": "Downloads", "path": "/srv/downloads", "write": true}]}

A folder is read-only unless it says "write": true. Everything is done as the
dashboard's own user, so the usual file permissions apply as well.

A path from the browser is a root's name plus a relative path, never an
absolute one. It is resolved (symlinks followed) and refused unless it still
lies inside the root. Deleting moves into a .wyrm-trash folder. Inside that, or
inside a NAS share's #recycle bin, deleting is for good. Nothing is ever
overwritten.
"""

import errno
import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
from typing import Callable, List, Optional, Tuple

from envvars import env

APP_DIR = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TRASH = ".wyrm-trash"
# Folders whose contents are already thrown away: deleting inside them is for good.
BINS = (TRASH, "#recycle")
CHUNK = 1 << 20
LIST_MAX = 2000
NAME_MAX_BYTES = 255
DEFAULT_MAX_UPLOAD_MB = 4096


class FileError(Exception):
    """A refusal to show the user; `status` is the HTTP status it becomes."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def config_path() -> str:
    return env("FILES_CONFIG") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "files.local.json")


def load_config(path: Optional[str] = None) -> dict:
    """{"roots": [...], "max_upload": bytes, "error": str}. Read on every
    request, so an edit on the server applies at once."""
    path = path or config_path()
    config = {"roots": [], "max_upload": DEFAULT_MAX_UPLOAD_MB * 1024 * 1024, "error": ""}
    if not os.path.exists(path):
        return config
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        limit = data.get("max_upload_mb", DEFAULT_MAX_UPLOAD_MB)
        if isinstance(limit, int) and limit > 0:
            config["max_upload"] = limit * 1024 * 1024
        seen = set()
        for entry in data.get("roots") or []:
            name, folder = entry.get("name"), entry.get("path")
            if not (isinstance(name, str) and name and isinstance(folder, str) and os.path.isabs(folder)):
                config["error"] = "every root needs a name and an absolute path"
                continue
            if name in seen:
                config["error"] = f"two roots are called {name}"
                continue
            seen.add(name)
            config["roots"].append({"name": name, "path": folder, "write": entry.get("write") is True})
    except (OSError, ValueError, AttributeError, TypeError) as e:
        return {**config, "roots": [], "error": f"files.local.json could not be read: {e}"}
    return config


def find_root(config: dict, name: str) -> dict:
    for root in config["roots"]:
        if root["name"] == name:
            return root
    raise FileError("No such folder", 404)


def _inside(path: str, base: str) -> bool:
    try:
        return os.path.commonpath([path, base]) == base
    except ValueError:      # different drives, or a mix of absolute and relative
        return False


def _parts(relative: str) -> List[str]:
    if not isinstance(relative, str) or "\x00" in relative:
        raise FileError("That is not a path")
    parts = [p for p in relative.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise FileError("That is not a path")
    return parts


def check_name(name: str) -> str:
    """A single new file or folder name."""
    if (not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name
            or any(ord(c) < 32 for c in name)):
        raise FileError("That name cannot be used")
    try:
        if len(name.encode("utf-8")) > NAME_MAX_BYTES:
            raise FileError("That name is too long")
    except UnicodeError:
        raise FileError("That name cannot be used") from None
    return name


def resolve(root: dict, relative: str) -> str:
    """The real path of `relative` inside the root, symlinks followed."""
    base = os.path.realpath(root["path"])
    if not os.path.isdir(base):
        raise FileError(f"{root['name']} is not there on the server (not mounted?)", 404)
    target = os.path.realpath(os.path.join(base, *_parts(relative)))
    if not _inside(target, base):
        raise FileError("That leads outside the folder", 403)
    if _inside(target, APP_DIR):
        raise FileError("The dashboard's own files cannot be opened here", 403)
    return target


def resolve_entry(root: dict, relative: str) -> str:
    """Like resolve, but the last name is taken as it is, so renaming or
    deleting a symlink acts on the link and not on what it points to."""
    parts = _parts(relative)
    if not parts:
        raise FileError("The folder itself cannot be changed", 403)
    path = os.path.join(resolve(root, "/".join(parts[:-1])), parts[-1])
    if not os.path.lexists(path):
        raise FileError("It is not there any more", 404)
    if not os.path.islink(path) and (_inside(path, APP_DIR) or _inside(APP_DIR, path)):
        raise FileError("The dashboard's own files cannot be changed here", 403)
    return path


def _writable(root: dict):
    if not root["write"]:
        raise FileError(f"{root['name']} is read-only", 403)


MOUNT_TABLE = "/proc/self/mounts"


def mount_points() -> List[str]:
    """Every mounted disk and share, from the kernel's list; [] where there is none."""
    try:
        with open(MOUNT_TABLE, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    points = []
    for line in lines:
        fields = line.split(" ")
        if len(fields) > 1:
            # The kernel writes a space, tab, newline and backslash as octal escapes.
            points.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1]))
    return points


def _movable(path: str):
    """Refuses a mounted disk or share, and any folder with one somewhere inside:
    moving that to the trash and emptying it would erase what is on the share."""
    if os.path.islink(path):
        return
    if os.path.ismount(path):
        raise FileError("That is a mounted disk or share; it cannot be moved or deleted", 403)
    if any(point != path and _inside(point, path) for point in mount_points()):
        raise FileError("A disk or share is mounted inside that folder; it cannot be moved or deleted", 403)


def _os_error(e: OSError) -> FileError:
    reasons = {errno.EACCES: ("The dashboard's user is not allowed to do that", 403),
               errno.EPERM: ("The dashboard's user is not allowed to do that", 403),
               errno.EROFS: ("That disk is read-only", 403),
               errno.ENOSPC: ("The disk is full", 507),
               errno.EDQUOT: ("The disk quota is used up", 507),
               errno.ENOENT: ("It is not there any more", 404),
               errno.EEXIST: ("Something with that name is already there", 409),
               errno.ENOTEMPTY: ("That folder is not empty", 409),
               errno.EXDEV: ("That is on another disk; copy it over the network share instead", 409),
               errno.ENOTDIR: ("That is not a folder", 400)}
    message, status = reasons.get(e.errno, (f"The server could not do that ({e.strerror or e})", 500))
    return FileError(message, status)


def listing(root: dict, relative: str) -> dict:
    folder = resolve(root, relative)
    base = os.path.realpath(root["path"])
    entries, truncated = [], False
    try:
        with os.scandir(folder) as found:
            for item in found:
                if len(entries) >= LIST_MAX:
                    truncated = True
                    break
                try:
                    info = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                name = item.name
                usable = True
                try:
                    name.encode("utf-8")
                except UnicodeError:
                    # Not valid UTF-8 on disk: shown, but it cannot be named back.
                    name, usable = name.encode("utf-8", "replace").decode("utf-8"), False
                entry = {"name": name, "size": info.st_size, "modified": info.st_mtime, "usable": usable}
                if stat.S_ISLNK(info.st_mode):
                    target = os.path.realpath(item.path)
                    inside = _inside(target, base) and not _inside(target, APP_DIR)
                    entry["type"] = "link"
                    entry["to_folder"] = inside and os.path.isdir(target)
                    entry["to_file"] = inside and os.path.isfile(target)
                elif stat.S_ISDIR(info.st_mode):
                    entry["type"] = "folder"
                elif stat.S_ISREG(info.st_mode):
                    entry["type"] = "file"
                else:
                    entry["type"] = "other"
                entries.append(entry)
    except OSError as e:
        raise _os_error(e) from None
    entries.sort(key=lambda e: (not (e["type"] == "folder" or e.get("to_folder")), e["name"].lower()))
    parts = _parts(relative)
    return {"path": "/".join(parts), "write": root["write"], "entries": entries, "truncated": truncated,
            "in_bin": _in_bin(base, folder)}


def file_for_download(root: dict, relative: str) -> str:
    path = resolve(root, relative)
    if not os.path.isfile(path):
        raise FileError("Only files can be downloaded", 404)
    return path


def _chmod(path: str, mode: int):
    """Best effort: a network share may not let permissions be set."""
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _new_folder_mode(parent: str) -> int:
    # Keep the parent's set-group-ID bit: shared folders rely on it.
    return 0o775 | (os.stat(parent).st_mode & stat.S_ISGID)


def make_folder(root: dict, relative: str, name: str) -> str:
    _writable(root)
    parent = resolve(root, relative)
    path = os.path.join(parent, check_name(name))
    try:
        os.mkdir(path)
        _chmod(path, _new_folder_mode(parent))
    except OSError as e:
        raise _os_error(e) from None
    return path


def _rename_no_overwrite(source: str, destination: str):
    if os.path.lexists(destination):
        raise FileError("Something with that name is already there", 409)
    try:
        os.rename(source, destination)
    except OSError as e:
        raise _os_error(e) from None


def rename(root: dict, relative: str, new_name: str) -> str:
    _writable(root)
    source = resolve_entry(root, relative)
    _movable(source)
    destination = os.path.join(os.path.dirname(source), check_name(new_name))
    _rename_no_overwrite(source, destination)
    return destination


def _trash_home(root: dict, path: str) -> str:
    """The highest folder inside the root on the same disk as `path`: moving
    into a trash folder there is a rename, never a copy."""
    base = os.path.realpath(root["path"])
    device = os.lstat(path).st_dev
    home = os.path.dirname(path)
    while home != base:
        parent = os.path.dirname(home)
        if os.stat(parent).st_dev != device:
            break
        home = parent
    return home


def _in_bin(base: str, path: str) -> bool:
    """Whether `path` (already resolved) is a recycle bin or inside one. Judged
    by where it really is, so a link cannot pose as a bin."""
    return any(part in BINS for part in os.path.relpath(path, base).split(os.sep))


def _remove(path: str):
    """For good. rmtree does not follow links out of the folder."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def is_for_good(root: dict, relative: str) -> bool:
    """Whether deleting this would be permanent."""
    path = resolve_entry(root, relative)
    return _in_bin(os.path.realpath(root["path"]), path)


def delete(root: dict, relative: str, now: Optional[float] = None) -> Tuple[str, bool]:
    """(where it went, deleted for good). For good only inside a bin. A bin
    folder itself is emptied and kept."""
    _writable(root)
    path = resolve_entry(root, relative)
    if os.path.basename(path) in BINS and os.path.isdir(path) and not os.path.islink(path):
        empty(root, relative)
        return "", True
    _movable(path)
    try:
        if is_for_good(root, relative):
            _remove(path)
            return "", True
        trash = os.path.join(_trash_home(root, path), TRASH)
        batch = os.path.join(trash, time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now)) + "_"
                             + secrets.token_hex(3))
        for folder in (trash, batch):
            if os.path.islink(folder):
                raise FileError("The trash folder is a link; nothing was deleted", 403)
            if not os.path.isdir(folder):
                os.mkdir(folder)
                _chmod(folder, _new_folder_mode(os.path.dirname(folder)))
        destination = os.path.join(batch, os.path.basename(path))
        os.rename(path, destination)
        return destination, False
    except OSError as e:
        raise _os_error(e) from None


def bin_folder(root: dict, relative: str) -> str:
    """A folder that may be emptied: a recycle bin, or one inside a bin."""
    _writable(root)
    folder = resolve(root, relative)
    if not os.path.isdir(folder) or not _in_bin(os.path.realpath(root["path"]), folder):
        raise FileError("Only a recycle bin can be emptied", 403)
    return folder


def empty(root: dict, relative: str, progress: Optional[Callable[[int, int], None]] = None) -> int:
    """Delete everything in a bin, for good. One item that cannot be deleted
    does not stop the rest; how many went is returned."""
    folder = bin_folder(root, relative)
    try:
        names = os.listdir(folder)
    except OSError as e:
        raise _os_error(e) from None
    removed, failures = 0, []
    for number, name in enumerate(names, 1):
        path = os.path.join(folder, name)
        try:
            _movable(path)
            _remove(path)
            removed += 1
        except FileError as e:
            failures.append(str(e))
        except OSError as e:
            failures.append(str(_os_error(e)))
        if progress:
            progress(number, len(names))
    if failures:
        raise FileError(f"Deleted {removed} of {len(names)}; {len(failures)} could not be deleted: "
                        f"{failures[0]}", 409)
    return removed


def _survey(path: str) -> int:
    """Bytes in a tree to be copied. Refuses pipes, sockets and devices, which
    cannot be copied and may never finish being read."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return 0
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    if not stat.S_ISDIR(info.st_mode):
        raise FileError(f"{os.path.basename(path)} is not an ordinary file; it cannot be copied")
    with os.scandir(path) as found:
        names = [item.path for item in found]
    return sum(_survey(name) for name in names)


def _copy_tree(source: str, destination: str, copied: Callable[[int], None]):
    info = os.lstat(source)
    if stat.S_ISLNK(info.st_mode):
        os.symlink(os.readlink(source), destination)
        return
    if stat.S_ISDIR(info.st_mode):
        os.mkdir(destination)
        with os.scandir(source) as found:
            names = [item.name for item in found]
        for name in names:
            _copy_tree(os.path.join(source, name), os.path.join(destination, name), copied)
        _chmod(destination, _new_folder_mode(os.path.dirname(destination)))
    else:
        with open(source, "rb") as src, open(destination, "xb") as dst:
            for chunk in iter(lambda: src.read(CHUNK), b""):
                dst.write(chunk)
                copied(len(chunk))
        _chmod(destination, 0o664)
    try:
        os.utime(destination, (info.st_atime, info.st_mtime))   # keep the file's date
    except OSError:
        pass


def _copy_name(folder: str, name: str) -> str:
    """"film.mkv" -> "film (copy).mkv", "film (copy 2).mkv"..."""
    stem, ext = os.path.splitext(name)
    for n in range(1, 100):
        candidate = f"{stem} (copy{'' if n == 1 else f' {n}'}){ext}"
        if not os.path.lexists(os.path.join(folder, candidate)):
            return candidate
    raise FileError("There are too many copies of that already", 409)


def paste_plan(root: dict, paths: List[str], to_root: dict, into: str, cut: bool) -> Callable:
    """Check a paste and return work(progress) that does it. What can be refused
    is refused here, before anything is touched.

    Cutting on the same disk is a rename. Otherwise each item is copied under a
    hidden staging name and given its real name only when complete; only then,
    for a cut, is the original removed."""
    _writable(to_root)
    if cut:
        _writable(root)
    folder = resolve(to_root, into)
    if not os.path.isdir(folder):
        raise FileError("There is no such folder to paste into", 404)
    if not paths:
        raise FileError("Nothing was picked")
    wanted, taken = [], set()
    for relative in paths:
        source = resolve_entry(root, relative)
        name = os.path.basename(source)
        is_folder = os.path.isdir(source) and not os.path.islink(source)
        if cut:
            _movable(source)
        if is_folder and _inside(folder, source):
            raise FileError("A folder cannot be pasted into itself")
        destination = os.path.join(folder, name)
        if os.path.lexists(destination):
            if cut or os.path.dirname(source) != folder:
                raise FileError(f"{name} is already there", 409)
            destination = os.path.join(folder, _copy_name(folder, name))
        if destination in taken:
            raise FileError(f"Two of those are called {name}", 409)
        taken.add(destination)
        wanted.append((source, destination))

    def work(progress: Callable[[int, int], None] = lambda done, total: None):
        try:
            device = os.stat(folder).st_dev
            renames = {s for s, _ in wanted if cut and os.lstat(s).st_dev == device}
            total = sum(_survey(s) for s, _ in wanted if s not in renames)
            done = 0
            if total > shutil.disk_usage(folder).free:
                raise FileError("There is not enough room there", 507)

            def copied(n):
                nonlocal done
                done += n
                progress(done, total)

            for source, destination in wanted:
                if source in renames:
                    try:
                        if os.path.lexists(destination):
                            raise FileError(f"{os.path.basename(destination)} is already there", 409)
                        os.rename(source, destination)
                        continue
                    except OSError as e:
                        if e.errno != errno.EXDEV:      # two mounts of one disk: copy instead
                            raise
                        total += _survey(source)
                staging = os.path.join(folder, f".wyrm-copy-{secrets.token_hex(8)}.part")
                try:
                    _copy_tree(source, staging, copied)
                    if cut and _survey(staging) != _survey(source):
                        raise FileError(f"{os.path.basename(source)} changed while it was copied; "
                                        "the original was kept", 409)
                    _rename_no_overwrite(staging, destination)
                finally:
                    if os.path.lexists(staging):
                        _remove(staging)
                if cut:
                    _remove(source)
        except OSError as e:
            raise _os_error(e) from None

    return work


class Jobs:
    """Pastes and bin emptying run in the background: they can outlast the
    browser's patience for one request. Kept in memory, the latest few."""

    KEEP = 20
    RUNNING_MAX = 3

    def __init__(self):
        self._jobs = {}
        self._lock = threading.Lock()

    def start(self, label: str, work: Callable) -> dict:
        with self._lock:
            if sum(j["state"] == "running" for j in self._jobs.values()) >= self.RUNNING_MAX:
                raise FileError("Wait for the running jobs to finish first", 429)
            for old in [k for k, j in self._jobs.items() if j["state"] != "running"][:-self.KEEP]:
                del self._jobs[old]
            job = {"id": secrets.token_hex(8), "label": label, "state": "running",
                   "done": 0, "total": 0, "error": ""}
            self._jobs[job["id"]] = job
        started = dict(job)

        def progress(done, total):
            job["done"], job["total"] = done, total

        def run():
            try:
                work(progress)
                job["state"] = "done"
            except FileError as e:
                job["error"], job["state"] = str(e), "failed"
            except Exception as e:
                print(f"File job failed: {e}")
                job["error"], job["state"] = "The server could not finish that", "failed"

        threading.Thread(target=run, daemon=True).start()
        return started

    def get(self, job_id: str) -> Optional[dict]:
        job = self._jobs.get(job_id)
        return dict(job) if job else None


class Upload:
    """A file being received: written to a hidden part file beside its final
    place, then moved there only if nothing is in the way."""

    def __init__(self, root: dict, relative: str, name: str, max_bytes: int):
        _writable(root)
        folder = resolve(root, relative)
        if not os.path.isdir(folder):
            raise FileError("There is no such folder", 404)
        self.path = os.path.join(folder, check_name(name))
        if os.path.lexists(self.path):
            raise FileError("Something with that name is already there", 409)
        self.part = os.path.join(folder, f".wyrm-upload-{secrets.token_hex(8)}.part")
        self.max_bytes, self.size = max_bytes, 0
        try:
            self.file = open(self.part, "xb")
        except OSError as e:
            raise _os_error(e) from None

    def write(self, chunk: bytes):
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise FileError(f"The file is larger than the {self.max_bytes // (1024 * 1024)} MB limit", 413)
        try:
            self.file.write(chunk)
        except OSError as e:
            raise _os_error(e) from None

    def finish(self):
        try:
            self.file.close()
        except OSError as e:
            raise _os_error(e) from None
        _chmod(self.part, 0o664)
        _rename_no_overwrite(self.part, self.path)

    def discard(self):
        """Safe to call after finish, and after a failure."""
        try:
            self.file.close()
        except OSError:
            pass
        try:
            os.remove(self.part)
        except OSError:
            pass


class DownloadTickets:
    """A link the browser can open cannot carry the session in a header, so a
    download is opened with a single-use ticket that expires in a minute."""

    LIFETIME = 60
    MAX = 200

    def __init__(self):
        self._tickets = {}

    def issue(self, session: str, root: str, relative: str, now: float) -> str:
        for old in [t for t, v in self._tickets.items() if v[3] <= now]:
            del self._tickets[old]
        while len(self._tickets) >= self.MAX:
            del self._tickets[next(iter(self._tickets))]
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = (session, root, relative, now + self.LIFETIME)
        return ticket

    def redeem(self, ticket: Optional[str], now: float) -> Optional[Tuple[str, str, str]]:
        found = self._tickets.pop(ticket, None) if ticket else None
        if found is None or found[3] <= now:
            return None
        return found[:3]
