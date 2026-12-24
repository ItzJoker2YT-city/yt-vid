"""MP3 header inspection and streaming download helpers."""

from __future__ import annotations

from pathlib import Path

import requests

REFERER = "https://www.halmblog.com/"


def head_mp3(session: requests.Session, mp3_url: str, timeout: float) -> dict[str, str]:
    """HEAD a resolved MP3 URL to verify accessibility and size."""
    response = session.head(mp3_url, timeout=timeout, headers={"Referer": REFERER})
    response.raise_for_status()
    return {
        "status": str(response.status_code),
        "content-type": response.headers.get("content-type", ""),
        "content-length": response.headers.get("content-length", ""),
    }


def download_mp3(
    session: requests.Session,
    mp3_url: str,
    destination: str | Path,
    timeout: float,
) -> Path:
    """Stream a direct MP3 URL to disk."""
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    with session.get(
        mp3_url, stream=True, timeout=timeout, headers={"Referer": REFERER}
    ) as response:
        response.raise_for_status()
        with target.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=65536):
                handle.write(chunk)
    return target
