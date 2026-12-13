"""Magic-byte sniff seam: pure store.sniff behavior (no DB)."""

from nagame.store import sniff


def test_sniff_avi_riff_header() -> None:
    """RIFF....AVI<space> header sniffs as previewable video/x-msvideo (#29)."""
    header = b"RIFF" + b"\x24\x00\x00\x00" + b"AVI " + b"LIST" + b"\x00" * 32
    sniffed = sniff(header, "clip.dat")
    assert (sniffed.ext, sniffed.mime, sniffed.kind, sniffed.previewable) == (
        "avi",
        "video/x-msvideo",
        "video",
        True,
    )
    # RIFF/WEBP and other RIFF forms keep their existing typing.
    assert sniff(b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 16).ext == "webp"
    assert sniff(b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 16, "x.wav").kind != "video"
