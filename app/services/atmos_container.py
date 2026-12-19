"""Signal the bitstream's Dolby Atmos complexity in an ISO-BMFF dec3 box."""

import json
import os
import shutil
import struct
import tempfile
from pathlib import Path

from app.services.atmos_validation import _run


def _header(data, offset, end):
    size, kind = struct.unpack_from(">I4s", data, offset)
    header = 8
    if size == 1:
        size = struct.unpack_from(">Q", data, offset + 8)[0]
        header = 16
    if size == 0:
        size = end - offset
    if size < header or offset + size > end:
        raise ValueError("Dimensione box MP4 non valida")
    return size, kind, header


def _box(kind, payload, header=8):
    size = len(payload) + header
    if header == 16 or size >= 2**32:
        return struct.pack(">I4sQ", 1, kind, len(payload) + 16) + payload
    return struct.pack(">I4s", size, kind) + payload


def _dec3(payload, complexity):
    if len(payload) < 2:
        raise ValueError("Box dec3 incompleto")
    pos = 2
    for _ in range((payload[1] & 7) + 1):
        if pos + 3 > len(payload):
            raise ValueError("Sottostream dec3 incompleto")
        dependent = (payload[pos + 2] >> 1) & 15
        pos += 4 if dependent else 3
    if pos > len(payload):
        raise ValueError("Canali dipendenti dec3 incompleti")
    extension = payload[pos:]
    if extension and extension[0] & 1:
        if len(extension) < 2:
            raise ValueError("Indice JOC dec3 incompleto")
        return payload[:pos + 1] + bytes([complexity]) + extension[2:]
    return payload[:pos] + bytes([(extension[0] if extension else 0) | 1, complexity]) + extension[1:]


_NEXT = {b"moov": b"trak", b"trak": b"mdia", b"mdia": b"minf",
         b"minf": b"stbl", b"stbl": b"stsd", b"stsd": b"ec-3"}


def _rewrite_boxes(data, parent, complexity, configurations=None):
    prefix = 0
    if parent == b"stsd":
        prefix = 8  # FullBox and entry_count
    elif parent == b"ec-3":
        version = struct.unpack_from(">H", data, 8)[0]
        prefix = {0: 28, 1: 44, 2: 64}.get(version)
        if prefix is None:
            raise ValueError("Versione campione ec-3 non supportata")
    if prefix > len(data):
        raise ValueError("Campione MP4 incompleto")
    result = bytearray(data[:prefix])
    count = 0
    offset = prefix
    while offset < len(data):
        size, kind, header = _header(data, offset, len(data))
        end = offset + size
        payload = data[offset + header:end]
        if parent in (b"ec-3", b"wave") and kind == b"dec3":
            if configurations is not None:
                configurations.append(payload)
                result.extend(data[offset:end])
            else:
                result.extend(_box(kind, _dec3(payload, complexity), header))
            count += 1
        elif kind == _NEXT.get(parent) or (parent == b"ec-3" and kind == b"wave"):
            rewritten, matches = _rewrite_boxes(payload, kind, complexity, configurations)
            result.extend(_box(kind, rewritten, header) if rewritten != payload else data[offset:end])
            count += matches
        else:
            result.extend(data[offset:end])
        offset = end
    return bytes(result), count


def _movie(path, complexity, configurations=None):
    end = path.stat().st_size
    with path.open("rb") as stream:
        offset = 0
        movie = None
        relocatable = True
        while offset < end:
            stream.seek(offset)
            header_bytes = stream.read(16)
            size, kind, header = _header(header_bytes, 0, end - offset)
            if kind in (b"moof", b"mfra", b"sidx") or header_bytes[:4] == bytes(4):
                relocatable = False
            if kind == b"moov":
                if movie is not None or size > 64 * 1024**2:
                    raise ValueError("Struttura moov non supportata")
                stream.seek(offset)
                original = stream.read(size)
                payload, count = _rewrite_boxes(original[header:], kind, complexity, configurations)
                if count != 1:
                    raise ValueError(f"Atteso un box dec3 E-AC-3, trovati {count}")
                movie = offset, original, _box(kind, payload, header)
            offset += size
    if movie is None:
        raise ValueError("Box moov mancante")
    return (*movie, end, relocatable)


def dec3_configuration(path):
    configurations = []
    _movie(path, None, configurations)
    return configurations[0]


def patch_dec3(path, complexity):
    """Edit a staging copy, keeping all chunk offsets and media bytes in place."""
    offset, original, updated, end, relocatable = _movie(path, complexity)
    if updated == original:
        return
    with path.open("r+b") as output:
        if len(updated) == len(original) or offset + len(original) == end:
            output.seek(offset)
            output.write(updated)
        else:
            if not relocatable:
                raise ValueError("Impossibile spostare moov con questa struttura MP4")
            # Leave padding where moov stood so stco/co64 and media never move.
            output.seek(offset + 4)
            output.write(b"free")
            output.seek(end)
            output.write(updated)


def _audio_copy(path, *output):
    return _run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                "-i", str(path), "-map", "0:a", "-c", "copy", *output)


def audio_packet_hash(path: Path) -> str:
    digest = _audio_copy(path, "-f", "streamhash", "-hash", "sha256", "-")
    if len(digest.splitlines()) != 1 or "SHA256=" not in digest:
        raise ValueError("Hash del flusso audio singolo assente")
    return digest


def finalize_container(path: Path, normalize=None, validate=None, *, prepare_tags=None, reference=None) -> Path:
    """Finalize a decoded source using its packet hash and final MP4 structure."""
    if reference is None and validate is None:
        raise ValueError("Validazione della sorgente Atmos mancante")
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        raw = Path(directory) / "stream.eac3"
        _audio_copy(path, "-f", "eac3", str(raw))
        audio = json.loads(_run("mediainfo", "--ParseSpeed=1", "--Full", "--Output=JSON", str(raw)))
        track = next((t for t in audio.get("media", {}).get("track", []) if t.get("@type") == "Audio"), {})
        index = str(track.get("ComplexityIndex") or track.get("extra", {}).get("ComplexityIndex", ""))
        if not index.isascii() or not index.isdecimal() or not 1 <= int(index) <= 255:
            raise ValueError("Indice di complessità JOC del flusso non determinabile")
        complexity = int(index)
        reference = reference if reference is not None else audio_packet_hash(path)
        save_tags = prepare_tags(path) if prepare_tags is not None else None
        if normalize is None and save_tags is None:
            _, original, expected, _, _ = _movie(path, complexity)
            if original == expected:
                return path

        candidate = Path(directory) / path.name
        shutil.copy2(path, candidate)
        if normalize is not None:
            normalize(candidate, strict=True)
        if save_tags is not None:
            save_tags(candidate)
        patch_dec3(candidate, complexity)
        if validate is not None:
            validate(candidate)
        _, original, expected, _, _ = _movie(candidate, complexity)
        if original != expected or audio_packet_hash(candidate) != reference:
            raise ValueError("Segnalazione JOC o integrità del flusso non valida dopo il tagging")
        os.replace(candidate, path)
    return path
