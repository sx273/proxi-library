"""Repair album tags on an explicitly selected indexed directory."""

import argparse
import hashlib
import json
import os
import shutil
import stat
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

import mutagen
from mutagen.flac import FLAC
from mutagen.mp4 import MP4

from app.services import library_intelligence as library
from app.services.album_tags import _key, _track_key, album_tag_field, apply_album_tags, normalize_artist_tags
from app.services.atmos_container import audio_packet_hash, dec3_configuration
from app.services.atmos_validation import _run
from app.services.audio_publication import Publication, _fingerprint, _sync_dir, write_journal
from app.services.library_storage import matches_identity


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _album_values(audio):
    return {key: [library.first(value) for value in values] for key, values in (audio.tags or {}).items()
            if album_tag_field(key, isinstance(audio, MP4))}


def _specific_tags(audio):
    return {key: values for key, values in (audio.tags or {}).items()
            if not album_tag_field(key, isinstance(audio, MP4))}


def _audio_identity(path):
    streams = json.loads(_run(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-select_streams", "a", "-show_streams", "-of", "json", str(path),
    ))["streams"]
    if len(streams) != 1 or streams[0]["codec_name"] not in {"flac", "alac", "eac3", "aac"}:
        raise ValueError(f"Flusso audio non supportato: {path}")
    codec = streams[0]["codec_name"]
    _run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
         "-protocol_whitelist", "file", "-i", str(path), "-map", "0:a:0", "-f", "null", "-")
    config = dec3_configuration(path) if codec == "eac3" else None
    packets = _run("ffprobe", "-v", "error", "-protocol_whitelist", "file",
                   "-select_streams", "a:0", "-show_packets", "-show_data_hash", "sha256",
                   "-show_entries", "packet=size,data_hash", "-of", "compact=p=0", str(path)) if config else ""
    return codec, audio_packet_hash(path), config, packets


def _storage_for(storages, path):
    storage = next((s for s in sorted(storages.values(), key=lambda s: -len(s.root.parts))
                    if path.is_relative_to(s.root)), None)
    if storage is None or not storage.writable or path.resolve(strict=True) != path:
        raise ValueError(f"Percorso fuori dai volumi scrivibili o con link simbolici: {path}")
    return storage


def _safe_file(path, device):
    info = path.lstat()
    if path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode) or info.st_dev != device:
        raise ValueError(f"File estraneo al volume indicato: {path}")
    return [info.st_ino, info.st_size, info.st_mtime_ns]


def _indexed_volume(index, db, storage, runtime):
    state = index._scan_states(db, storage.root).fetchone()
    volume, current = index.root_identity(storage.root)
    if state is None or current != runtime or not index._same_volume(state, volume):
        raise ValueError("Il volume deve essere già indicizzato con la stessa identità.")


def dry_run(index, storages, directory, *, artist_aliases=False):
    storage = _storage_for(storages, directory)
    volume, runtime = storage.snapshot()
    if (directory == storage.root and not artist_aliases) or not directory.is_dir():
        raise ValueError("Indicare una cartella album del volume.")
    report = {"version": 1, "id": uuid4().hex, "storage": storage.id, "volume": volume,
              "directory": str(directory), "files": [], "excluded": []}
    if artist_aliases:
        report["operation"] = "artist_aliases"
    with closing(index.connect()) as db:
        _indexed_volume(index, db, storage, runtime)
        editions = [(row["id"], json.loads(row["data"])) for row in
                    db.execute("SELECT id,data FROM album_editions")]
        rows = db.execute("SELECT path,data,size,mtime,dev,inode FROM files WHERE root=? AND status='ok'",
                          (str(storage.root),))
        for row in rows:
            path = Path(row["path"])
            if not path.is_relative_to(directory) or path.suffix.lower() not in {".flac", ".m4a"}:
                continue
            if not path.exists():
                report["excluded"].append({"path": str(path), "reason": "file assente"})
                continue
            stamp = _safe_file(path, runtime[0])
            tags = json.loads(row["data"])["tags"]
            if stamp != [row["inode"], row["size"], row["mtime"]]:
                report["excluded"].append({"path": str(path), "reason": "indice obsoleto"})
                continue
            if artist_aliases:
                audio = mutagen.File(path)
                if isinstance(audio, (FLAC, MP4)) and normalize_artist_tags(audio):
                    report["files"].append({"path": str(path), "sha256": _digest(path), "stamp": stamp,
                                            "certainty": "alias esplicito tha Supreme → thasup"})
                continue
            title = _track_key(tags.get("title") or "")
            isrc = _key(tags.get("isrc") or "")
            disc = library.positive(tags.get("disc_number")) or 1
            number = library.positive(tags.get("track_number"))
            album = _track_key(tags.get("album") or "")
            barcode = str(tags.get("barcode") or "")
            candidates = [(edition_id, record) for edition_id, record in editions
                          if _track_key(record["tags"].get("ALBUM") or "") == album
                          and (not barcode or not record["barcode"] or barcode.zfill(14) == record["barcode"])
                          and isrc and [disc, number, title, isrc] in record["layout"]]
            if len(candidates) != 1:
                report["excluded"].append({"path": str(path), "reason": "edizione assente o ambigua"})
                continue
            edition_id, record = candidates[0]
            before_hash = _digest(path)
            audio = mutagen.File(path)
            if not isinstance(audio, (FLAC, MP4)):
                report["excluded"].append({"path": str(path), "reason": "contenitore non supportato"})
                continue
            before = _album_values(audio)
            if apply_album_tags(audio, record["tags"], {}):
                report["files"].append({"path": str(path), "sha256": before_hash, "stamp": stamp,
                                        "edition": edition_id, "album": record["tags"].get("ALBUM"),
                                        "certainty": "album, posizione, titolo e ISRC concordanti",
                                        "before": before, "after": _album_values(audio), "tags": record["tags"]})
    if storage.snapshot() != (volume, runtime):
        raise ValueError("Il volume è cambiato durante la scansione.")
    return report


def apply(index, storages, report):
    directory = Path(report["directory"])
    storage = _storage_for(storages, directory)
    volume, runtime = storage.snapshot()
    artist_aliases = report.get("operation") == "artist_aliases"
    if report.get("operation") not in (None, "artist_aliases"):
        raise ValueError("Operazione del rapporto sconosciuta.")
    if (report["version"] != 1 or storage.id != report["storage"] or not matches_identity(report["volume"], volume)
            or (directory == storage.root and not artist_aliases) or UUID(report["id"]).hex != report["id"]):
        raise ValueError("Rapporto o identità del volume non validi.")
    if not report["files"]:
        return 0
    with closing(index.connect()) as db:
        _indexed_volume(index, db, storage, runtime)

    def guard():
        if storage.snapshot() != (volume, runtime):
            raise ValueError("Il volume è cambiato durante la riparazione.")

    publication = Publication(storage.root, guard)
    backup_dir = storage.root / ".proxi-album-repair" / report["id"]
    changed = 0
    with publication._locked() as receipts:
        storage.create_directory(backup_dir, runtime)
        for slot, entry in enumerate(report["files"]):
            guard()
            path = Path(entry["path"])
            if not path.is_relative_to(directory) or path.suffix.lower() not in {".flac", ".m4a"}:
                raise ValueError(f"File fuori dalla cartella del rapporto: {path}")
            stamp = _safe_file(path, runtime[0])
            backup = backup_dir / f"{slot}.original"
            staged = backup_dir / f"{slot}{path.suffix}"
            journal = backup_dir / f"{slot}.json"
            before = entry["sha256"]
            current = _digest(path)
            pending = json.loads(journal.read_text()) if journal.exists() else None
            if pending is not None and (pending["path"] != str(path) or pending["before"] != before):
                raise ValueError(f"Il rapporto è diverso da quello registrato: {path}")
            if pending is None:
                expected = entry.get("stamp")
                if expected is None and isinstance(report["volume"], list):
                    with closing(index.connect()) as db:
                        row = db.execute("SELECT inode,size,mtime FROM files WHERE root=? AND path=? AND status='ok'",
                                         (str(storage.root), str(path))).fetchone()
                    expected = list(row) if row is not None else None
                if current != before or stamp != expected:
                    raise ValueError(f"Il file è cambiato dopo il dry-run: {path}")
                if not backup.exists() or _digest(backup) != before:
                    shutil.copy2(path, staged)
                    if _digest(staged) != before:
                        raise ValueError(f"Copia di sicurezza incompleta: {path}")
                    with staged.open("rb") as stream:
                        os.fsync(stream.fileno())
                    os.replace(staged, backup)
                    _sync_dir(backup_dir)
                original = mutagen.File(backup)
                shutil.copy2(backup, staged)
                audio = mutagen.File(staged)
                if artist_aliases:
                    if not normalize_artist_tags(audio):
                        raise ValueError(f"Nessun alias applicabile: {path}")
                    expected_album, expected_specific = _album_values(audio), _specific_tags(audio)
                else:
                    if _album_values(audio) != entry["before"]:
                        raise ValueError(f"I tag originali differiscono dal rapporto: {path}")
                    apply_album_tags(audio, entry["tags"], {})
                    expected_album, expected_specific = entry["after"], _specific_tags(original)
                audio.save()
                verified = mutagen.File(staged)
                if (_album_values(verified) != expected_album or _specific_tags(verified) != expected_specific
                        or getattr(verified, "pictures", []) != getattr(original, "pictures", [])
                        or _audio_identity(backup) != _audio_identity(staged)):
                    raise ValueError(f"La verifica di integrità è fallita: {path}")
                with staged.open("rb") as stream:
                    os.fsync(stream.fileno())
                pending = {"path": str(path), "before": before, "after": _digest(staged),
                           "stamp": stamp, "after_stamp": _fingerprint(staged), "state": "prepared"}
                write_journal(journal, pending)
            if current == before:
                guard()
                if (_safe_file(path, runtime[0]) != pending["stamp"]
                        or _digest(path) != before or _digest(backup) != before
                        or _digest(staged) != pending["after"]):
                    raise ValueError(f"Impronta non più valida: {path}")
                os.replace(staged, path)
                _sync_dir(path.parent)
                _sync_dir(backup_dir)
                changed += 1
            elif (current != pending["after"] or stamp != pending.get("after_stamp", stamp)
                  or _digest(backup) != before):
                raise ValueError(f"Il file è cambiato dopo la preparazione: {path}")
            if pending["state"] == "complete":
                continue
            relative = str(path.relative_to(storage.root))
            for receipt in receipts:
                if receipt["path"] == relative and receipt["stamp"] == pending["stamp"]:
                    receipt["stamp"] = _fingerprint(path)
                    write_journal(publication.receipts, receipts)
            index.reconcile([path])
            with closing(index.connect()) as db:
                row = db.execute("SELECT size,mtime,dev,inode FROM files WHERE path=? AND status='ok'",
                                 (str(path),)).fetchone()
            if row is None or tuple(row) != index.signature(path.stat()):
                raise ValueError(f"Aggiornamento indice da riprendere: {path}")
            write_journal(journal, {**pending, "state": "complete"})
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--album-dir", type=Path, help="directory indicizzata da analizzare")
    mode.add_argument("--artist-aliases-dir", type=Path, help="directory o volume indicizzato da riparare")
    mode.add_argument("--apply", type=Path, metavar="REPORT", help="applica un rapporto già generato")
    args = parser.parse_args()
    from app.main import _library_index, _storages

    if args.apply:
        changed = apply(_library_index, _storages(), json.loads(args.apply.read_text(encoding="utf-8")))
        print(f"File aggiornati: {changed}")
    else:
        print(json.dumps(dry_run(_library_index, _storages(), (args.artist_aliases_dir or args.album_dir).absolute(),
                                 artist_aliases=bool(args.artist_aliases_dir)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
