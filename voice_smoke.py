"""Transcribe a caller-supplied test clip without printing its contents."""
from __future__ import annotations

import argparse
from pathlib import Path

from media_service import transcribe_audio


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="A test clip you are authorized to process")
    args = parser.parse_args()
    if not args.audio.is_file():
        print("VOICE SMOKE FAILED: audio file not found")
        return 1
    result = transcribe_audio(str(args.audio))
    if not result.get("ok"):
        print("VOICE SMOKE FAILED: transcription unavailable")
        return 1
    print("VOICE SMOKE PASSED")
    print(f"- provider: {result.get('provider')}")
    print(f"- transcript_chars: {len(result.get('text') or '')}")
    if result.get("fallback_from"):
        print(f"- fallback_from: {result['fallback_from']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
