"""The identity record written beside each rendered video.

A video's title, caption and place in the daily rotation come from this record,
never from a cursor in state.json, so a video is always posted under the passage
it actually contains.
"""

import json
import os


def passage_ref(passage):
    """Format surah:ayah, or surah:ayah-ayah_end for a range."""
    surah, ayah, ayah_end = passage["surah"], passage["ayah"], passage["ayah_end"]
    return f"{surah}:{ayah}" if ayah == ayah_end else f"{surah}:{ayah}-{ayah_end}"


def record_path(video_path):
    return os.path.splitext(video_path)[0] + ".json"


def write_record(video_path, record):
    with open(record_path(video_path), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, ensure_ascii=False)
        f.write("\n")


def read_record(video_path):
    """Read the record beside a video; raise FileNotFoundError with the fix if absent."""
    path = record_path(video_path)
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"{os.path.basename(path)} is missing beside the video, so its passage cannot be "
            "known. Regenerate the video."
        )
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)
