"""Publish validated audio and lyrics without clobbering existing files."""

import errno
import fcntl
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from app.services import library_intelligence as library


def title_variant(title):
    suffix = re.search(r"(?:\s*[-–—]\s*|\s*[([])([^()\[\]]+)[])]?\s*$", title)
    if suffix:
        label = library.normalized(suffix[1])
        if library.VARIANT.search(label) or re.search(r"\bjam\b", label):
            return library.recording_variant(label)
    return ""


def recording_identity(track, album):
    item = library.describe(track)
    return {
        "isrc": item["isrc"], "recording": item["recording"], "catalog": item["catalog"],
        "variant": title_variant(track["title"]) or library.recording_variant(item["version"]),
        "album_variant": title_variant(Path(album).name),
        "title": item["title"], "artist": item["artist"], "duration": item["duration"],
        "position": [str(album), item["disc"] or 1, item["track"] or track.get("number", 0)],
    }


def same_recording(left, right):
    if any(left[key] != right[key] for key in ("variant", "album_variant", "title")):
        return False
    if any(left[key] and right[key] and left[key] != right[key] for key in ("isrc", "recording")):
        return False
    if left["duration"] and right["duration"]:
        if abs(left["duration"] - right["duration"]) > max(3000, left["duration"] * .02):
            return False
    if any(left[key] and left[key] == right[key] for key in ("isrc", "recording", "catalog")):
        return True
    def edition(position):
        parts = position[0].split("/")
        if len(parts) >= 2:
            artist = library.normalized(parts[-2])
            alias = library.artist_identity(artist)
            if alias != artist or alias in library.ARTIST_ALIASES.values():
                parts[-2] = alias
        return parts, position[1:]

    return bool(left["artist"] and library.artist_identity(left["artist"]) == library.artist_identity(right["artist"])
                and edition(left["position"]) == edition(right["position"]))


def _fingerprint(path):
    stat = path.stat()
    return [stat.st_ino, stat.st_size, stat.st_mtime_ns]


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_journal(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    _sync_dir(path.parent)


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def _same_link(src, dst):
    try:
        return not dst.is_symlink() and src.samefile(dst)
    except FileNotFoundError:
        return False


def _install(src, dst):
    try:
        os.link(src, dst)
    except FileExistsError:
        if not _same_link(src, dst):
            raise


class Publication:
    """One lock and one recoverable publication transaction per destination."""

    def __init__(self, root, guard=None):
        self.root = root.resolve()
        self.guard = guard or (lambda: None)
        self.state = self.root / ".proxi-publication"
        self.pending = self.state / "pending.json"
        self.receipts = self.state / "receipts.json"

    def _path(self, relative):
        path = self.root / relative
        if not path.parent.resolve().is_relative_to(self.root):
            raise ValueError("Percorso di pubblicazione esterno alla destinazione")
        return path

    @contextmanager
    def _locked(self):
        self.guard()
        self.state.mkdir(parents=True, exist_ok=True)
        if self.state.is_symlink():
            raise ValueError("Directory di pubblicazione non valida")
        with (self.state / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.guard()
            receipts = _read_json(self.receipts, [])
            if transaction := _read_json(self.pending, None):
                self._commit(transaction, receipts, recovering=True)
            yield receipts

    def _pairs(self, transaction):
        stage = self._path(transaction["stage"])
        for entry in transaction["entries"]:
            destination = self._path(entry["path"])
            if entry["lyrics"]:
                yield stage / f'{entry["slot"]}.lrc', destination.with_suffix(".lrc")
            yield stage / str(entry["slot"]), destination

    def _commit(self, transaction, receipts, *, recovering=False):
        stage = self._path(transaction["stage"])
        pairs = list(self._pairs(transaction))
        try:
            for src, dst in pairs:
                self.guard()
                _install(src, dst)
            _sync_dir(stage.parent)
        except OSError as exc:
            # Leave the journal for recovery if the original volume disappeared.
            self.guard()
            # Remove only links owned by this transaction.
            for src, dst in reversed(pairs):
                if _same_link(src, dst):
                    dst.unlink()
            _sync_dir(stage.parent)
            self._clear_pending(stage)
            if not recovering or not isinstance(exc, FileExistsError):
                raise
            return
        self.guard()
        additions = [{"path": entry["path"], "identity": entry["identity"],
                      "stamp": _fingerprint(stage / str(entry["slot"]))}
                     for entry in transaction["entries"] if entry["identity"]]
        known = {entry["path"] for entry in additions}
        if additions:
            receipts[:] = [entry for entry in receipts if entry["path"] not in known] + additions
            write_journal(self.receipts, receipts)
        self._clear_pending(stage)

    def _clear_pending(self, stage):
        self.pending.unlink()
        _sync_dir(self.state)
        shutil.rmtree(stage)

    def recover(self):
        if self.pending.exists():
            with self._locked():
                pass

    def _find(self, receipts, identity, suffix):
        if identity:
            for entry in receipts:
                path = self._path(entry["path"])
                if (path.suffix == suffix and same_recording(identity, entry["identity"])
                        and not path.is_symlink()):
                    try:
                        if _fingerprint(path) == entry["stamp"]:
                            return path
                    except FileNotFoundError:
                        continue
        return None

    def _legacy_files(self, target, suffix, receipts):
        """Recognize readable, tagged files already present in this album."""
        album = target.relative_to(self.root)
        known = {self._path(entry["path"]): entry["stamp"] for entry in receipts}
        format_name = "flac" if suffix == ".flac" else "atmos"
        for path in sorted(target.glob("*")):
            if (path.suffix.lower() != suffix or path.is_symlink()
                    or not path.is_file() or path.name.startswith(".")):
                continue
            try:
                if path in known and _fingerprint(path) == known[path]:
                    continue
            except FileNotFoundError:
                continue
            tags, state = library.inspect_audio(path)
            if state == "ok" and tags.get("format") == format_name and tags.get("title"):
                yield path, recording_identity(tags, album)

    def existing(self, identities, suffix, target):
        self.guard()
        if not target.resolve().is_relative_to(self.root):
            raise ValueError("Cartella album esterna alla destinazione")
        if self.state.exists():
            with self._locked() as receipts:
                return self._existing(identities, suffix, target, receipts)
        return self._existing(identities, suffix, target, [])

    def _existing(self, identities, suffix, target, receipts):
        matches = {}
        legacy = None
        for key, identity in identities.items():
            path = self._find(receipts, identity, suffix)
            if path is None:
                if legacy is None:
                    legacy = list(self._legacy_files(target, suffix, receipts))
                path = next((path for path, tags in legacy if same_recording(identity, tags)), None)
            if path is not None:
                matches[key] = path
        return matches

    def publish(self, files, target, suffix, filename, clean_lyrics, begin_commit, check_cancelled):
        """Files contain (validated path, recording identity) in selection order."""
        with self._locked() as receipts:
            target.mkdir(parents=True, exist_ok=True)
            if not target.resolve().is_relative_to(self.root):
                raise ValueError("Cartella album esterna alla destinazione")
            for abandoned in target.glob(".proxi-audio-*"):
                if abandoned.is_dir() and not abandoned.is_symlink():
                    shutil.rmtree(abandoned)
            stage = Path(tempfile.mkdtemp(prefix=".proxi-audio-", dir=target))
            transaction = {"stage": str(stage.relative_to(self.root)), "entries": []}
            entries = transaction["entries"]
            existing_files = self._existing({slot: identity for slot, (_, identity) in enumerate(files)
                                             if identity}, suffix, target, receipts)
            reserved = set()
            saved = []
            try:
                for slot, (src, identity) in enumerate(files):
                    if check_cancelled is not None:
                        check_cancelled()
                    existing = existing_files.get(slot)
                    if existing is None and identity:
                        existing = next((self._path(entry["path"]) for entry in entries
                                         if entry["identity"] and same_recording(identity, entry["identity"])), None)
                    if existing is not None:
                        saved.append(str(existing))
                        continue
                    stem = filename(src)
                    destination = target / (stem + suffix)
                    number = 0
                    while (destination in reserved or destination.with_suffix(".lrc") in reserved
                           or any(os.path.lexists(destination.with_suffix(extension))
                                  for extension in (".flac", ".m4a", ".lrc"))):
                        number += 1
                        destination = target / f"{stem} ({number}){suffix}"
                    reserved.update((destination, destination.with_suffix(".lrc")))
                    staged = stage / str(slot)
                    try:
                        os.link(src.resolve(strict=True), staged)
                    except OSError as exc:
                        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES,
                                             errno.EMLINK, errno.ENOTSUP, errno.ENOSYS):
                            raise
                        shutil.copy2(src, staged)
                    lrc = src.with_suffix(".lrc")
                    lyrics = lrc.is_file() and not lrc.is_symlink()
                    if lyrics:
                        staged_lyrics = staged.with_suffix(".lrc")
                        shutil.copyfile(lrc, staged_lyrics)
                        clean_lyrics(staged_lyrics)
                    entries.append({"slot": slot, "path": str(destination.relative_to(self.root)),
                                    "identity": identity, "lyrics": lyrics})
                    saved.append(str(destination))
                if begin_commit is not None:
                    begin_commit()
                if entries:
                    for staged in stage.iterdir():
                        with staged.open("rb") as file:
                            os.fsync(file.fileno())
                    _sync_dir(stage)
                    _sync_dir(target)
                    write_journal(self.pending, transaction)
                    self._commit(transaction, receipts)
                return list(dict.fromkeys(saved))
            finally:
                self.guard()
                if stage.exists() and not self.pending.exists():
                    shutil.rmtree(stage)
