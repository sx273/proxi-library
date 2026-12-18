"""Explicit library roots and write destinations."""

import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path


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

    def identity(self):
        if self.root == Path("/music") and not mounted(self.root):
            raise StorageUnavailable("Il volume predefinito /music non è montato.")
        stamp = fingerprint(self.root)
        marker = self.root / ".proxi-volume-id"
        if self.marker_required or marker.exists():
            try:
                if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 256:
                    raise StorageUnavailable("Identificativo del volume non valido.")
                if marker.read_text(encoding="utf-8").strip() != self.id:
                    raise StorageUnavailable("Identificativo del volume non valido.")
            except (OSError, UnicodeError) as exc:
                raise StorageUnavailable("Identificativo del volume non disponibile.") from exc
        return stamp

    def free(self):
        self.identity()
        return shutil.disk_usage(self.root).free

    def create_directory(self, path, expected):
        """Create only relative to the verified volume, even during an unmount."""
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
                if os.fstat(child).st_dev != expected[0]:
                    raise StorageUnavailable("La sottocartella è su un altro volume.")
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
