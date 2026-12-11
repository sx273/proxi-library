"""Validate the downloaded audio stream before publishing a Dolby Atmos track."""

import json
import re
import subprocess
from pathlib import Path


def _run(*args: str) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=300)
    except FileNotFoundError as exc:
        raise ValueError(f"Validatore mancante: {args[0]}") from exc
    if proc.returncode or (args[0] != "mediainfo" and proc.stderr.strip()):
        raise ValueError(f"{args[0]}: {proc.stderr.strip()[:400] or 'file illeggibile'}")
    return proc.stdout


def validate_atmos_file(src: Path) -> Path:
    """Return a verified audio-only ISO-BMFF file, preserving native MP4 bytes."""
    probe = json.loads(_run(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_format",
        "-show_streams", "-of", "json", str(src),
    ))
    streams = probe.get("streams", [])
    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if len(audio) != 1:
        raise ValueError(f"Atteso un solo flusso audio, trovati {len(audio)}")
    stream = audio[0]
    codec = stream.get("codec_name") or stream.get("codec_tag_string", "sconosciuto")
    if codec in ("ac4", "ac-4") or stream.get("codec_tag_string") == "ac-4":
        raise ValueError("AC-4 rilevato")
    if codec != "eac3":
        raise ValueError(f"Codec non conforme: {codec}")
    channels = int(stream.get("channels") or 0)
    if channels <= 2:
        raise ValueError(f"E-AC-3: {channels} canali, multicanale non confermato")
    if any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams):
        raise ValueError("Il file contiene una traccia video")

    media = json.loads(_run("mediainfo", "--ParseSpeed=1", "--Output=JSON", str(src)))
    tracks = media.get("media", {}).get("track", [])
    if any(t.get("IsTruncated", "").lower() == "yes" for t in tracks):
        raise ValueError("File troncato")
    info = next((t for t in tracks if t.get("@type") == "Audio"), {})
    technical = " ".join(str(info.get(k, "")) for k in (
        "Format", "Format_Profile", "Format_AdditionalFeatures", "Format_Commercial_IfAny",
    )) + " " + str(stream.get("profile", ""))
    if not re.search(r"\b(?:JOC|Dolby Atmos)\b", technical, re.I):
        if info.get("Format") == "E-AC-3" and info.get("Format_Commercial_IfAny") == "Dolby Digital Plus":
            raise ValueError("E-AC-3 Dolby Digital Plus senza JOC rilevato")
        raise ValueError("E-AC-3: informazioni JOC non determinabili")

    fmt = probe.get("format", {})
    if fmt.get("format_name") == "eac3":
        output = src.with_suffix(".m4a")
        _run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", "-i", str(src),
             "-map", "0", "-map_metadata", "0", "-c", "copy", "-f", "mp4", str(output))
        return validate_atmos_file(output)
    brand = str(fmt.get("tags", {}).get("major_brand", "")).strip().lower()
    mp4_brand = re.fullmatch(r"isom|iso[0-9]|mp4[12]|m4[ab]|dash|cmf[as]", brand)
    if not (
        "mp4" in fmt.get("format_name", "").split(",")
        and src.suffix.lower() in (".m4a", ".mp4")
        and (mp4_brand or any(t.get("@type") == "General" and t.get("Format") == "MPEG-4" for t in tracks))
        and stream.get("codec_tag_string") == "ec-3"
    ):
        raise ValueError("E-AC-3 JOC: contenitore o estensione non conforme")
    if float(stream.get("duration") or 0) <= 0:
        raise ValueError("Durata audio non valida")
    # Decode to a null sink to detect corrupt packets, without writing encoded audio.
    _run("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
         "-protocol_whitelist", "file", "-i", str(src), "-map", "0:a:0", "-f", "null", "-")
    return src
