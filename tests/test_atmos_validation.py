"""Local probe fixtures exercise the production decisions without provider traffic."""
import json
from pathlib import Path

import pytest

from app.services import atmos_validation as av


@pytest.mark.parametrize("codec,channels,fields,expected", [
    ("eac3", 6, {"Format_AdditionalFeatures": "JOC"}, None),
    ("eac3", 6, {"Format_Commercial_IfAny": "Dolby Digital Plus"}, "senza JOC"),
    ("eac3", 6, {}, "non determinabili"),
    ("ac4", 6, {}, "AC-4"),
    ("aac", 2, {}, "Codec non conforme"),
    ("eac3", 2, {}, "2 canali"),
])
def test_local_probe_decisions(monkeypatch, tmp_path, codec, channels, fields, expected):
    path = tmp_path / "01.m4a"
    payload = b"fixture containing untouched audio and tags"
    path.write_bytes(payload)
    commands = []

    def inspect(*args):
        commands.append(args)
        if args[0] == "ffprobe":
            return json.dumps({"format": {"format_name": "mov,mp4,m4a"}, "streams": [{
                "codec_type": "audio", "codec_name": codec, "channels": channels,
                "codec_tag_string": "ec-3", "duration": "30",
            }]})
        if args[0] == "mediainfo":
            return json.dumps({"media": {"track": [
                {"@type": "General", "Format": "MPEG-4"},
                {"@type": "Audio", "Format": "E-AC-3", **fields},
            ]}})
        assert args[-3:] == ("-f", "null", "-")
        return ""

    monkeypatch.setattr(av, "_run", inspect)
    if expected:
        with pytest.raises(ValueError, match=expected):
            av.validate_atmos_file(path)
    else:
        assert av.validate_atmos_file(path) == path
        assert commands[-1][0] == "ffmpeg"
    assert path.read_bytes() == payload


def test_real_local_eac3_and_corrupt_file(tmp_path):
    import shutil
    import subprocess
    if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "mediainfo")):
        pytest.skip("Richiede gli strumenti inclusi nell'immagine Docker")
    audio = tmp_path / "plain.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=5.1",
                    "-t", "0.4", "-c:a", "eac3", "-f", "mp4", str(audio)], check=True)
    with pytest.raises(ValueError, match="senza JOC"):
        av.validate_atmos_file(audio)
    audio.write_bytes(audio.read_bytes()[:64])
    with pytest.raises(ValueError, match="ffprobe"):
        av.validate_atmos_file(audio)


def test_raw_joc_remux_uses_stream_copy_then_validates_m4a(monkeypatch, tmp_path):
    source = tmp_path / "01.ec3"
    source.write_bytes(b"synthetic packets")
    target = source.with_suffix(".m4a")
    remuxed = []

    def inspect(*args):
        path = Path(args[-1])
        if args[0] == "ffprobe":
            return json.dumps({"format": {"format_name": "eac3" if path == source else "mov,mp4"},
                               "streams": [{"codec_type": "audio", "codec_name": "eac3",
                                            "channels": 6, "codec_tag_string": "ec-3", "duration": "1"}]})
        if args[0] == "mediainfo":
            return json.dumps({"media": {"track": [
                {"@type": "General", "Format": "MPEG-4"},
                {"@type": "Audio", "Format_AdditionalFeatures": "JOC"}]}})
        if path == target:
            assert args[args.index("-c") + 1] == "copy"
            assert args[args.index("-map_metadata") + 1] == "0"
            target.write_bytes(source.read_bytes())
            remuxed.append(target)
        else:
            assert args[-3:] == ("-f", "null", "-")
        return ""

    monkeypatch.setattr(av, "_run", inspect)
    assert av.validate_atmos_file(source) == target
    assert remuxed == [target]
