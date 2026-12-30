"""Explicit library roots and write destinations."""

import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path


DEFAULT_MUSIC_MOUNT = Path("/music")


class StorageUnavailable(OSError):
    pass


def fingerprint(path):
    try:
        info = path.stat()
        if path.resolve(strict=True) != path or not stat.S_ISDIR(info.st_mode):
            raise StorageUnavailable("Percorso di storage non valido.")
        return [info.st_dev, info.st_ino]
    except OSError as exc:
        raise StorageUnavailable("Volume non disponibile.") from exc


def matches_identity(saved, current, *, legacy_only=False):
    """Compare a volume record whose storage ID and root have already been verified."""
    if isinstance(saved, list):
        return (len(saved) == 2 and all(type(value) is int and value >= 0 for value in saved)
                and saved[1] == current["inode"])
    if legacy_only or not isinstance(saved, dict) or type(saved.get("inode")) is not int:
        return False
    if saved.get("marker") is None and current.get("marker") is not None:
        # An optional marker can be added later. Once recorded it must remain valid.
        return saved == {**current, "marker": None}
    return saved == current


def mounted(path):
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            return any(line.split()[4] == str(path) for line in mounts)
    except OSError:
        return os.path.ismount(path)


@dataclass(frozen=True)
class Storage:
    id: str
    root: Path
    writable: bool
    marker_required: bool = True

    def snapshot(self):
        if self.root == DEFAULT_MUSIC_MOUNT and not mounted(self.root):
            raise StorageUnavailable("Il volume predefinito /music non è montato.")
        stamp = fingerprint(self.root)
        marker = self.root / ".proxi-volume-id"
        marker_id = None
        try:
            with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                marker_stat = os.fstat(stream.fileno())
                if not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_size > 256:
                    raise StorageUnavailable("Identificativo del volume non valido.")
                content = stream.read(257)
                marker_id = content.decode("utf-8").strip()
                if len(content) > 256 or marker_id != self.id:
                    raise StorageUnavailable("Identificativo del volume non valido.")
        except FileNotFoundError as exc:
            if self.marker_required:
                raise StorageUnavailable("Identificativo del volume non disponibile.") from exc
        except (OSError, UnicodeError) as exc:
            raise StorageUnavailable("Identificativo del volume non disponibile.") from exc
        if fingerprint(self.root) != stamp:
            raise StorageUnavailable("Il volume montato è cambiato.")
        return {"id": self.id, "root": str(self.root), "inode": stamp[1], "marker": marker_id}, stamp

    def identity(self):
        return self.snapshot()[0]

    def free(self, expected=None):
        _, stamp = self.snapshot()
        try:
            free = shutil.disk_usage(self.root).free
        except OSError as exc:
            raise StorageUnavailable("Spazio libero del volume non disponibile.") from exc
        if (expected is not None and stamp != expected) or fingerprint(self.root) != stamp:
            raise StorageUnavailable("Il volume montato è cambiato.")
        return free

    def create_directory(self, path, expected):
        """Create only relative to the verified volume, even during an unmount."""
        if self.snapshot()[1] != expected:
            raise StorageUnavailable("Il volume montato è cambiato.")
        flags = os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(self.root, flags)
        try:
            state = os.fstat(descriptor)
            if [state.st_dev, state.st_ino] != expected:
                raise StorageUnavailable("Il volume montato è cambiato.")
            for part in path.relative_to(self.root).parts:
                try:
                    os.mkdir(part, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                state = os.fstat(child)
                if state.st_dev != expected[0]:
                    raise StorageUnavailable("La sottocartella è su un altro volume.")
            if self.snapshot()[1] != expected or fingerprint(path) != [state.st_dev, state.st_ino]:
                raise StorageUnavailable("La cartella del download è cambiata.")
            return [state.st_dev, state.st_ino]
        finally:
            os.close(descriptor)

    def destination(self, folder):
        path = (self.root / Path(folder).expanduser()).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("La cartella deve restare dentro il volume selezionato.")
        return path


def configured(primary, navidrome):
    rows = json.loads(os.environ.get("PROXI_LIBRARY_STORAGES", "[]"))
    result = {"music": Storage("music", primary, True, False)}
    if navidrome:
        root = Path(navidrome).expanduser().absolute()
        if root != primary:
            result["navidrome"] = Storage("navidrome", root, False, False)
    paths = {storage.root for storage in result.values()}
    for row in rows:
        key, root = row["id"], Path(row["path"])
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", key) or key in result:
            raise ValueError("ID di storage duplicato o non valido.")
        if not root.is_absolute() or ".." in root.parts or root in paths or root == Path("/"):
            raise ValueError("Radice di storage duplicata o non valida.")
        writable = row.get("writable", False)
        if not isinstance(writable, bool):
            raise ValueError("writable deve essere un booleano.")
        result[key] = Storage(key, root, writable)
        paths.add(root)
    return result
