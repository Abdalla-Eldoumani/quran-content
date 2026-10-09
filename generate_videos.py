#!/usr/bin/env python3
"""
Quran Verse Video Generator

Generates short-form vertical videos (1080x1920) of Quran verses.
Arabic text appears in timed chunks (~5 words) synced to the recitation audio,
over scenic background videos from Pexels. A JSON record beside each video names
the passage it contains, the reciter actually heard, and the footage credit.
"""

import argparse
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

# Fix Windows console encoding for Arabic text output
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import requests

import overlay
from captions import build_caption, build_youtube_description, build_youtube_title
from video_record import passage_ref, read_record, write_record

# ── Constants ────────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(SCRIPT_DIR, "output")
VERSES_FILE = os.path.join(SCRIPT_DIR, "verses.json")
STATE_FILE = os.path.join(SCRIPT_DIR, "state.json")
LOG_FILE = os.path.join(OUTPUT_DIR, "generation.log")

ALQURAN_API_BASE = "https://api.alquran.cloud/v1"
PEXELS_API_BASE = "https://api.pexels.com"
TRANSLATION_EDITION = "en.sahih"

# Lead-in the planner budgets for. The rendered delay is shorter: it is derived
# from where the first word is spoken (see process_verse).
AUDIO_DELAY_S = 1.5
MIN_AUDIO_DELAY_S = 0.3  # minimum visual buffer before first word
WHISPER_MODEL_SIZE = os.environ.get("WHISPER_MODEL", "large-v3")
EXTRA_DURATION_S = 3.0
API_SLEEP_S = 2
WORDS_PER_CHUNK = 5
CHUNK_ANTICIPATION_S = 0.150  # show text 150ms before reciter speaks

FALLBACK_RECITER = "ar.alafasy"
FALLBACK_SCENERY = "ocean waves aerial"

# Instagram wants AAC at 128 kbps and the moov atom at the front of the file.
ENCODE_ARGS = [
    "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
]
BACKGROUND_FILTER = (
    "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30"
)


# ── Logging ──────────────────────────────────────────────────────────────────

_log_lines = []


def log(msg):
    """Print and buffer a log line."""
    print(msg)
    _log_lines.append(msg)


def save_log():
    """Write buffered log to output/generation.log."""
    try:
        with open(LOG_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(_log_lines) + "\n")
    except Exception:
        pass


# ── Verse loading ────────────────────────────────────────────────────────────

def load_verses():
    """Read and validate verses.json."""
    with open(VERSES_FILE, "r", encoding="utf-8") as f:
        verses = json.load(f)
    required_keys = {"surah", "ayah", "name", "reciter", "scenery_query"}
    for i, v in enumerate(verses):
        missing = required_keys - set(v.keys())
        if missing:
            raise ValueError(f"Verse {i} missing keys: {missing}")
        if "ayah_end" not in v:
            v["ayah_end"] = v["ayah"]
    return verses


def load_state():
    """Read state.json (shared with auto_post.py)."""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        state.setdefault("next_post_index", state.get("next_index", 0))
        return state
    return {"next_index": 0, "next_post_index": 0, "history": []}


def save_state(state):
    """Write state.json atomically."""
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


# ── API helpers ──────────────────────────────────────────────────────────────

def _fetch_ayah(surah, ayah):
    url = f"{ALQURAN_API_BASE}/ayah/{surah}:{ayah}/editions/quran-uthmani"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    return resp.json()["data"][0]


def _clean(text):
    """Drop the byte-order mark the text source puts on 1:1, and outer whitespace."""
    return text.replace("\ufeff", "").strip()


def _skeleton(word):
    """Base letters only: marks and tatweel dropped, alef wasla folded to alef."""
    letters = [c for c in word if unicodedata.category(c).startswith("L") and c != "\u0640"]
    return "".join("\u0627" if c == "\u0671" else c for c in letters)


def strip_basmala(text, basmala):
    """Drop a basmala the text source prepends to the first ayah of a surah.

    The recitation audio of those ayahs does not include it, so showing it would
    put words on screen that are never recited. The basmala is read from the
    same source's own 1:1, and words are compared by base letters because the
    source marks it slightly differently from one surah to the next.
    """
    words, lead = text.split(), basmala.split()
    if len(words) > len(lead) and [_skeleton(w) for w in words[:len(lead)]] == [_skeleton(w) for w in lead]:
        return " ".join(words[len(lead):])
    return text


def fetch_ayah_texts(surah, ayah_start, ayah_end):
    """Fetch the Arabic (Uthmani) text of each ayah in a range, as recited.

    Returns (texts, surah_name, surah_name_ar) with one string per ayah, so the
    recitation can be timed ayah by ayah.
    """
    texts = []
    surah_name = ""
    surah_name_ar = ""

    for ayah in range(ayah_start, ayah_end + 1):
        data = _fetch_ayah(surah, ayah)
        texts.append(_clean(data["text"]))
        if not surah_name:
            surah_name = data["surah"]["englishName"]
            surah_name_ar = data["surah"]["name"]
        if ayah < ayah_end:
            time.sleep(1)

    # Surah 1's first ayah is the basmala itself and surah 9 has none.
    if ayah_start == 1 and surah not in (1, 9):
        time.sleep(1)
        texts[0] = strip_basmala(texts[0], _clean(_fetch_ayah(1, 1)["text"]))

    if not any(texts):
        raise RuntimeError(f"no Arabic text returned for {surah}:{ayah_start}-{ayah_end}")
    return texts, surah_name, surah_name_ar


def fetch_translations(surah, ayah_start, ayah_end):
    """Fetch the en.sahih translation for each ayah in the range, verbatim.

    Returns (translations, credit) where translations maps ayah number to its
    text and credit is the edition name the API reports for it. Strips only
    surrounding whitespace; raises on any non-200 response or empty text so a
    planned reel never ships with a missing or partial translation.
    """
    translations = {}
    credit = None
    for ayah in range(ayah_start, ayah_end + 1):
        url = f"{ALQURAN_API_BASE}/ayah/{surah}:{ayah}/{TRANSLATION_EDITION}"
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
        data = resp.json()["data"]
        text = data["text"].strip()
        if not text:
            raise RuntimeError(f"empty {TRANSLATION_EDITION} translation for {surah}:{ayah}")
        translations[ayah] = text
        credit = data["edition"]["englishName"]
        if ayah < ayah_end:
            time.sleep(API_SLEEP_S)
    return translations, credit


def fetch_audio(surah, ayah_start, ayah_end, reciter, dest):
    """Download recitation audio for a verse range. Concatenates if multiple ayahs.

    Returns the per-ayah durations in seconds, ffprobed before concat, so plan
    mode can place translation boundaries exactly on each ayah's audio span.
    """
    audio_files = []
    per_ayah_durations = []
    tmpdir = tempfile.mkdtemp(prefix="quran_audio_")

    try:
        for ayah in range(ayah_start, ayah_end + 1):
            url = f"{ALQURAN_API_BASE}/ayah/{surah}:{ayah}/{reciter}"
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            audio_url = resp.json()["data"]["audio"]
            log(f"    Audio URL ({surah}:{ayah}): {audio_url}")
            time.sleep(API_SLEEP_S)

            audio_path = os.path.join(tmpdir, f"ayah_{ayah}.mp3")
            audio_resp = requests.get(audio_url, timeout=60)
            audio_resp.raise_for_status()
            with open(audio_path, "wb") as f:
                f.write(audio_resp.content)

            size = os.path.getsize(audio_path)
            if size == 0:
                raise RuntimeError(f"Downloaded audio for {surah}:{ayah} is empty (0 bytes)")
            log(f"    Downloaded {surah}:{ayah} audio: {size} bytes")
            audio_files.append(audio_path)
            per_ayah_durations.append(get_audio_duration(audio_path))

        if len(audio_files) == 1:
            shutil.copy2(audio_files[0], dest)
        else:
            concat_list = os.path.join(tmpdir, "concat.txt")
            with open(concat_list, "w") as f:
                for ap in audio_files:
                    f.write(f"file '{ap}'\n")
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "concat", "-safe", "0",
                    "-i", concat_list, "-c", "copy", dest,
                ],
                check=True, capture_output=True, text=True,
            )
            log(f"    Concatenated {len(audio_files)} audio files")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return per_ayah_durations


def fetch_audio_with_fallback(surah, ayah_start, ayah_end, reciter, dest):
    """Fetch the recitation, falling back to FALLBACK_RECITER when the reciter fails.

    Returns (per_ayah_durations, reciter_used) so the caption credits whoever is
    actually heard.
    """
    try:
        return fetch_audio(surah, ayah_start, ayah_end, reciter, dest), reciter
    except Exception as e:
        if reciter == FALLBACK_RECITER:
            raise
        log(f"  Audio failed with {reciter}: {e}")
        log(f"  Retrying with fallback reciter: {FALLBACK_RECITER}")
        durations = fetch_audio(surah, ayah_start, ayah_end, FALLBACK_RECITER, dest)
        return durations, FALLBACK_RECITER


def get_audio_duration(path):
    """Get audio duration in seconds using ffprobe."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def verify_video_has_audio(path):
    """Raise unless the output video contains an audio stream."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "a",
            "-show_entries", "stream=codec_type",
            "-of", "csv=p=0",
            path,
        ],
        capture_output=True, text=True,
    )
    if "audio" not in result.stdout:
        raise RuntimeError(f"{os.path.basename(path)} has no audio stream")


def fetch_background_video(query, dest):
    """Download a random HD portrait-oriented video from Pexels (>= 10s preferred).

    Returns the footage credit (Pexels id, page url, photographer) for the
    video's record.
    """
    api_key = os.environ.get("PEXELS_API_KEY", "")
    if not api_key:
        raise RuntimeError("PEXELS_API_KEY environment variable is not set")

    headers = {"Authorization": api_key}

    def _search(q):
        url = f"{PEXELS_API_BASE}/videos/search"
        params = {"query": q, "orientation": "portrait", "size": "large", "per_page": 30}
        r = requests.get(url, headers=headers, params=params, timeout=30)
        r.raise_for_status()
        return r.json().get("videos", [])

    videos = _search(query)
    if not videos:
        log(f"    No Pexels results for '{query}', retrying with '{FALLBACK_SCENERY}'")
        time.sleep(API_SLEEP_S)
        videos = _search(FALLBACK_SCENERY)
    if not videos:
        raise RuntimeError("No background videos found on Pexels")

    long_videos = [v for v in videos if v.get("duration", 0) >= 10]
    pool = long_videos if long_videos else videos
    video = random.choice(pool)

    video_files = sorted(
        video["video_files"],
        key=lambda vf: vf.get("height", 0),
        reverse=True,
    )
    download_url = video_files[0]["link"]
    log(f"    Pexels video: {video.get('duration', '?')}s, "
        f"{video_files[0].get('width', '?')}x{video_files[0].get('height', '?')}")

    time.sleep(API_SLEEP_S)
    vid_resp = requests.get(download_url, timeout=120, stream=True)
    vid_resp.raise_for_status()
    with open(dest, "wb") as f:
        for chunk in vid_resp.iter_content(chunk_size=8192):
            f.write(chunk)

    return {
        "id": video.get("id"),
        "url": video.get("url"),
        "photographer": video.get("user", {}).get("name"),
    }


# ── Arabic text timing ───────────────────────────────────────────────────────

def split_into_chunks(text, words_per_chunk=WORDS_PER_CHUNK):
    """Split Arabic text into groups of ~N words, keeping pause marks with their word."""
    units = overlay.word_units(text)
    return [" ".join(units[i:i + words_per_chunk]) for i in range(0, len(units), words_per_chunk)]


def _map_chunks_to_segments(num_text_words, num_segments, words_per_chunk):
    """Map text chunk boundaries to segment index ranges via proportional mapping.

    Whisper and the text source tokenize Arabic differently, so the text word
    count and segment count often don't match. This maps each text chunk to the
    corresponding segment range proportionally, so timing always works regardless
    of word count differences.
    """
    num_chunks = -(-num_text_words // words_per_chunk)  # ceil division
    ranges = []
    for i in range(num_chunks):
        text_start = i * words_per_chunk
        text_end = min((i + 1) * words_per_chunk, num_text_words)
        seg_start = round(text_start * num_segments / num_text_words)
        seg_end = round(text_end * num_segments / num_text_words)
        seg_start = min(seg_start, num_segments - 1)
        seg_end = max(seg_start + 1, min(seg_end, num_segments))
        ranges.append((seg_start, seg_end))
    return ranges


_whisper_model = None


def get_whisper_model():
    """Lazy singleton for the Whisper model. Imports faster_whisper on first call."""
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        log(f"  Loading Whisper model ({WHISPER_MODEL_SIZE})...")
        _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
    return _whisper_model


def transcribe_word_timestamps(audio_path):
    """Extract word-level timestamps from audio using faster-whisper.

    Returns (word_segments, speech_onset_s) where word_segments is a list of
    (start_s, end_s) per word, and speech_onset_s is the start time of the first
    word. Raises RuntimeError when Whisper cannot run or hears no words: the
    on-screen text is timed from it, so there is no safe fallback.
    """
    try:
        model = get_whisper_model()
        segments, _ = model.transcribe(
            audio_path, language="ar", word_timestamps=True, vad_filter=True
        )
        word_segments = [(w.start, w.end) for segment in segments for w in (segment.words or [])]
    except Exception as e:
        raise RuntimeError(f"Whisper timing failed: {type(e).__name__}: {e}") from e
    if not word_segments:
        raise RuntimeError("Whisper timing failed: no words detected in the recitation audio")
    speech_onset_s = word_segments[0][0]
    log(f"  Whisper: {len(word_segments)} words detected, speech onset at {speech_onset_s:.3f}s")
    return word_segments, speech_onset_s


def _anchored_word_times(whisper_words, ayah_spans):
    """Time every text word inside its own ayah's span of the recitation.

    ayah_spans holds (text_word_count, start_s, end_s) per ayah, from the
    measured audio durations. A Whisper word belongs to the ayah whose span
    holds its midpoint, and that ayah's text words are mapped onto those words
    proportionally. A word Whisper missed therefore shifts the timing inside one
    ayah and never carries into the next, and an ayah Whisper heard nothing in
    is spread evenly over its span. Returns one (start_s, end_s) per text word.
    """
    times = []
    last = len(ayah_spans) - 1
    for i, (count, span_start, span_end) in enumerate(ayah_spans):
        upper = float("inf") if i == last else span_end
        heard = [w for w in whisper_words if span_start <= (w[0] + w[1]) / 2 < upper]
        if heard:
            for first, stop in _map_chunks_to_segments(count, len(heard), 1):
                times.append((heard[first][0], heard[stop - 1][1]))
        else:
            step = (span_end - span_start) / count
            times.extend((span_start + j * step, span_start + (j + 1) * step) for j in range(count))
    floor, ordered = 0.0, []
    for start, end in times:
        start = max(start, floor)
        floor = start
        ordered.append((start, max(end, start)))
    return ordered


def _ayah_spans(ayah_texts, durations, num_text_words):
    """Pair each ayah's word count with its span of the audio, or None if they disagree.

    The counts and durations come from different downloads; when they do not
    line up (a mark opening an ayah joins the previous word, a missing duration)
    the caller times the whole passage by proportional index instead.
    """
    counts = [len(overlay.word_units(text)) for text in ayah_texts]
    if len(durations) != len(counts) or sum(counts) != num_text_words:
        log("  WARNING: ayah word counts do not match the audio; timing the passage as a whole")
        return None
    spans, cursor = [], 0.0
    for count, duration in zip(counts, durations):
        spans.append((count, cursor, cursor + duration))
        cursor += duration
    return spans


def build_whisper_chunk_timings(whisper_segments, num_text_words,
                                words_per_chunk=WORDS_PER_CHUNK, ayah_spans=None):
    """Build chunk timings from Whisper word-level timestamps.

    Whisper and the text source tokenize Arabic differently, so words are
    matched by proportional index. With ayah_spans (see _anchored_word_times)
    the matching happens inside each ayah, which keeps a chunk from starting
    before the recitation reaches its words. Returns a list of (start_s, end_s)
    tuples per chunk.
    """
    if ayah_spans is not None:
        word_times = _anchored_word_times(whisper_segments, ayah_spans)
        if len(word_times) != num_text_words:
            raise ValueError(f"ayah spans cover {len(word_times)} words, the text has {num_text_words}")
        return [(word_times[i][0], word_times[min(i + words_per_chunk, num_text_words) - 1][1])
                for i in range(0, num_text_words, words_per_chunk)]
    chunk_ranges = _map_chunks_to_segments(
        num_text_words, len(whisper_segments), words_per_chunk
    )
    timings = []
    for seg_start, seg_end in chunk_ranges:
        chunk_start_s = whisper_segments[seg_start][0]
        chunk_end_s = whisper_segments[seg_end - 1][1]
        timings.append((chunk_start_s, chunk_end_s))
    return timings


# ── Overlay rendering ────────────────────────────────────────────────────────

def build_overlays(chunks, chunk_timings, audio_duration, footer, tmpdir, translation=None):
    """Render the overlay PNGs for a video.

    Returns (paths, timings) as parallel lists, timings audio-relative. For a
    planned reel, translation is (per_ayah_durations, ayah_start, texts, credit):
    each moment shows the Arabic chunk plus the translation of the ayah owning
    it, switching exactly on ayah boundaries derived from the cumulative audio
    durations. A translation too long for its panel even at the floor size is
    paginated into equal sub-windows of that ayah's time span.
    """
    lines = [overlay.wrap_arabic(chunk) for chunk in chunks]
    max_lines = max(len(chunk_lines) for chunk_lines in lines)
    ink = overlay.measure_ink([line for chunk_lines in lines for line in chunk_lines])

    if translation is None:
        frame = overlay.make_frame(max_lines, ink=ink)
        paths = []
        for i, chunk_lines in enumerate(lines):
            dest = os.path.join(tmpdir, f"ov_{i:03d}.png")
            overlay.render_overlay(dest, frame, max_lines, chunk_lines, footer)
            paths.append(dest)
        return paths, list(chunk_timings)

    per_ayah_durations, ayah_start, texts, credit = translation
    starts = [t[0] for t in chunk_timings]
    windows = list(zip(starts, starts[1:] + [audio_duration]))

    ayah_spans, cursor = {}, 0.0
    for offset, dur in enumerate(per_ayah_durations):
        ayah_spans[ayah_start + offset] = (cursor, cursor + dur)
        cursor += dur

    budget = overlay.translation_text_budget(max_lines, ink)
    ayah_pages = {}
    for num, (span_start, span_end) in ayah_spans.items():
        size, pages = overlay.fit_translation_pages(texts[num], budget)
        sub = (span_end - span_start) / len(pages)
        ayah_pages[num] = [
            (page, size, span_start + p * sub, span_start + (p + 1) * sub)
            for p, page in enumerate(pages)
        ]
    tallest = max(overlay.translation_panel_height(len(page), size)
                  for pages in ayah_pages.values() for page, size, _s, _e in pages)
    frame = overlay.make_frame(max_lines, tallest, ink)

    paths, timings = [], []
    for ci, (win_start, win_end) in enumerate(windows):
        for num in ayah_spans:
            for page, size, page_start, page_end in ayah_pages[num]:
                ov_start, ov_end = max(win_start, page_start), min(win_end, page_end)
                if ov_end > ov_start:
                    dest = os.path.join(tmpdir, f"ov_{len(paths):03d}.png")
                    overlay.render_overlay(dest, frame, max_lines, lines[ci], footer,
                                           translation=(page, size, f"Translation: {credit}"))
                    paths.append(dest)
                    timings.append((ov_start, ov_end))
    return paths, timings


# ── Video composition ────────────────────────────────────────────────────────

def _run_ffmpeg(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        log(f"  FFmpeg stderr: {result.stderr[-800:]}")
        result.check_returncode()


def compose_video_no_subtitles(bg_path, audio_path, output_path, video_duration, audio_delay_s):
    """Compose video with background + audio only, no text overlays."""
    delay_ms = int(audio_delay_s * 1000)
    filter_str = f"[0:v]{BACKGROUND_FILTER}[outv];[1:a]adelay={delay_ms}|{delay_ms},apad[outa]"
    _run_ffmpeg([
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", bg_path,
        "-i", audio_path,
        "-filter_complex", filter_str,
        "-map", "[outv]", "-map", "[outa]",
        "-t", str(video_duration),
        *ENCODE_ARGS,
        output_path,
    ])


def compose_video(bg_path, overlay_paths, timings, audio_path, output_path, video_duration,
                  audio_delay_s):
    """Compose the final video with each overlay shown at its recitation time.

    timings are audio-relative (start_s, end_s) per overlay. Each overlay turns
    on CHUNK_ANTICIPATION_S early and off when the next one turns on, so two
    overlays are never drawn at once.
    """
    starts = [max(0.0, audio_delay_s + start - CHUNK_ANTICIPATION_S) for start, _ in timings]
    ends = [audio_delay_s + end for _, end in timings]
    for i in range(len(ends) - 1):
        ends[i] = min(ends[i], starts[i + 1])
    for i, (start, end) in enumerate(zip(starts, ends)):
        if end <= start:
            raise ValueError(f"overlay {i} would be on screen for no time ({start:.3f}s to {end:.3f}s)")

    inputs = ["-stream_loop", "-1", "-i", bg_path]
    for path in overlay_paths:
        inputs.extend(["-i", path])
    audio_idx = 1 + len(overlay_paths)
    inputs.extend(["-i", audio_path])

    filters = [f"[0:v]{BACKGROUND_FILTER}[bg]"]
    prev = "bg"
    for i, (start, end) in enumerate(zip(starts, ends)):
        out = f"v{i}"
        filters.append(
            f"[{prev}][{i + 1}:v]overlay=0:0:format=auto:"
            f"enable='gte(t,{start:.3f})*lt(t,{end:.3f})'[{out}]"
        )
        prev = out

    delay_ms = int(audio_delay_s * 1000)
    filters.append(f"[{audio_idx}:a]adelay={delay_ms}|{delay_ms},apad[outa]")

    _run_ffmpeg([
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", f"[{prev}]", "-map", "[outa]",
        "-t", str(video_duration),
        *ENCODE_ARGS,
        output_path,
    ])


# ── Per-verse pipeline ───────────────────────────────────────────────────────

def process_verse(verse, number, total, subtitles=True, output_dir=None, max_total_s=None,
                  translation=False):
    """Process a single verse: fetch data, render chunk overlays, compose video.

    number is the verse's 1-based position in verses.json (it names the file and
    is stored in the record), or None for a planned reel. output_dir overrides
    where the mp4 is written; it defaults to OUTPUT_DIR so the daily pipeline is
    unchanged. Plan mode passes the reel's own directory. max_total_s, when set,
    aborts before FFmpeg if the freshly measured audio plus lead-in and outro
    would exceed it (the planned-reel duration budget); it defaults to None so
    the daily pipeline stays ungated.
    """
    surah = verse["surah"]
    ayah = verse["ayah"]
    ayah_end = verse["ayah_end"]
    name = verse["name"]
    reciter = verse["reciter"]
    query = verse["scenery_query"]
    out_dir = output_dir or OUTPUT_DIR
    ref_label = passage_ref(verse)

    if subtitles:
        overlay.require_text_layout()

    position = f"[{number}/{total}] " if number else ""
    log(f"\n{position}Generating: {name} ({ref_label}), reciter: {reciter}")

    tmpdir = tempfile.mkdtemp(prefix="quran_video_")
    try:
        bg_path = os.path.join(tmpdir, "bg.mp4")
        audio_path = os.path.join(tmpdir, "audio.mp3")

        # 1. Fetch verse text (Arabic only)
        log("  Fetching verse text...")
        ayah_texts, surah_name, surah_name_ar = fetch_ayah_texts(surah, ayah, ayah_end)
        arabic = " ".join(ayah_texts)
        time.sleep(API_SLEEP_S)

        # 2. Fetch audio from AlQuran Cloud (with fallback reciter)
        log(f"  Fetching recitation audio ({reciter})...")
        per_ayah_durations, reciter_used = fetch_audio_with_fallback(
            surah, ayah, ayah_end, reciter, audio_path)

        # 3. Verify audio
        audio_size = os.path.getsize(audio_path)
        log(f"  Audio file size: {audio_size} bytes")
        if audio_size == 0:
            raise RuntimeError("Audio file is empty")

        # 4. Audio duration
        audio_duration = get_audio_duration(audio_path)
        log(f"  Audio duration: {audio_duration:.1f}s")

        # 4b. Duration budget gate (planned reels): abort before any FFmpeg work.
        if max_total_s is not None:
            projected = audio_duration + AUDIO_DELAY_S + EXTRA_DURATION_S
            if projected > max_total_s:
                raise RuntimeError(
                    f"audio {audio_duration:.1f}s plus {AUDIO_DELAY_S + EXTRA_DURATION_S:.1f}s "
                    f"lead-in and outro is {projected:.1f}s, over the {max_total_s:.0f}s budget; "
                    "choose a shorter passage or a faster reciter"
                )

        # 4c. Fetch translations up front (planned reels) so a missing one aborts early.
        translations, translation_credit = None, None
        if subtitles and translation:
            log(f"  Fetching {TRANSLATION_EDITION} translations...")
            translations, translation_credit = fetch_translations(surah, ayah, ayah_end)

        # 5. Whisper timing (fatal on failure, before any footage is downloaded)
        chunk_timings, audio_delay = None, MIN_AUDIO_DELAY_S
        if subtitles:
            chunks = split_into_chunks(arabic)
            num_text_words = len(overlay.word_units(arabic))
            whisper_segments, speech_onset = transcribe_word_timestamps(audio_path)
            if not 0.6 <= len(whisper_segments) / num_text_words <= 1.6:
                log(f"  WARNING: Whisper heard {len(whisper_segments)} words for "
                    f"{num_text_words} text words; chunk timing may drift")
            ayah_spans = _ayah_spans(ayah_texts, per_ayah_durations, num_text_words)
            chunk_timings = build_whisper_chunk_timings(
                whisper_segments, num_text_words, ayah_spans=ayah_spans)
            audio_delay = max(0.0, MIN_AUDIO_DELAY_S + CHUNK_ANTICIPATION_S - speech_onset)
            log(f"  Dynamic audio delay: {audio_delay:.3f}s (speech onset: {speech_onset:.3f}s)")
        video_duration = audio_delay + audio_duration + EXTRA_DURATION_S
        log(f"  Video duration: {video_duration:.1f}s (delay: {audio_delay:.2f}s)")

        # 6. Fetch background video
        log("  Fetching background video from Pexels...")
        background = fetch_background_video(query, bg_path)
        time.sleep(API_SLEEP_S)

        output_filename = (f"verse_{number:04d}_{surah}_{ayah}.mp4" if number
                           else f"reel_{surah}_{ayah}.mp4")
        output_path = os.path.join(out_dir, output_filename)

        if subtitles:
            footer = overlay.Footer(surah_name_ar, surah_name, ref_label)
            trans_args = None
            if translations is not None:
                trans_args = (per_ayah_durations, ayah, translations, translation_credit)
                cum = 0.0
                for offset, dur in enumerate(per_ayah_durations):
                    log(f"    ayah {ayah + offset} translation at video t={audio_delay + cum:.2f}s "
                        f"(audio {cum:.2f}-{cum + dur:.2f}s)")
                    cum += dur
            log(f"  Rendering overlays for {len(chunks)} chunks (~{WORDS_PER_CHUNK} words each)...")
            overlay_paths, overlay_timings = build_overlays(
                chunks, chunk_timings, audio_duration, footer, tmpdir, translation=trans_args)
            if not overlay_paths:
                raise RuntimeError("no overlays were built; per-ayah durations "
                                   "do not align with the measured audio")
            log(f"  Composing {len(overlay_paths)} overlays with FFmpeg...")
            compose_video(bg_path, overlay_paths, overlay_timings, audio_path, output_path,
                          video_duration, audio_delay)
        else:
            log("  Composing video (no subtitles) with FFmpeg...")
            compose_video_no_subtitles(bg_path, audio_path, output_path, video_duration, audio_delay)

        # 7. Verify audio in output, then record what the video contains.
        verify_video_has_audio(output_path)
        write_record(output_path, {
            "surah": surah,
            "ayah": ayah,
            "ayah_end": ayah_end,
            "name": name,
            "index": number - 1 if number else None,
            "reciter": reciter,
            "reciter_used": reciter_used,
            "translation": translation_credit,
            "background": background,
        })

        log(f"  Done -> {output_filename}")
        return output_path

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ── Planned reel ─────────────────────────────────────────────────────────────

def render_plan(plan_path, subtitles=True):
    """Render a planned reel from its reel_plan.json into the plan's directory.

    Builds a verse dict from the plan, renders it via process_verse with the
    plan directory as the output directory, and writes the caption sidecars
    beside the mp4. Never reads or writes state.json. Refuses a plan whose
    passage was not marked verified when it was picked.
    """
    with open(plan_path, "r", encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("verified") is not True:
        raise RuntimeError("the plan's passage is not verified; pick it again with plan_reel.py "
                           "once it is marked verified in themes.json")

    verse = {
        "surah": plan["surah"],
        "ayah": plan["ayah"],
        "ayah_end": plan["ayah_end"],
        "name": plan["name"],
        "reciter": plan["reciter"],
        "scenery_query": plan["scenery_query"],
    }

    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    os.makedirs(plan_dir, exist_ok=True)

    log(f"Planned reel: {verse['name']} ({passage_ref(verse)}) -> {plan_dir}")

    output_path = process_verse(verse, None, 1, subtitles=subtitles, output_dir=plan_dir,
                                max_total_s=plan.get("budget_s"),
                                translation=plan.get("translation", False))

    record = read_record(output_path)
    sidecars = {
        "caption.txt": build_caption(record),
        "youtube_title.txt": build_youtube_title(record),
        "youtube_description.txt": build_youtube_description(record),
    }
    for filename, content in sidecars.items():
        with open(os.path.join(plan_dir, filename), "w", encoding="utf-8") as f:
            f.write(content + "\n")
    log(f"  Wrote caption sidecars: {', '.join(sidecars)}")
    log(f"  Reel: {output_path}")
    save_log()
    return output_path


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Generate Quran verse videos")
    parser.add_argument("--test", action="store_true", help="Generate only the first verse")
    parser.add_argument("--verse", type=int, help="Generate only verse N (1-indexed)")
    parser.add_argument("--no-subtitles", action="store_true",
                        help="Generate video with background + audio only (no text overlays)")
    parser.add_argument("--plan", metavar="PATH",
                        help="Render a planned reel from its reel_plan.json (never touches state.json)")
    args = parser.parse_args()

    if not shutil.which("ffmpeg"):
        print("ERROR: ffmpeg not found on PATH.")
        sys.exit(1)
    if not shutil.which("ffprobe"):
        print("ERROR: ffprobe not found on PATH.")
        sys.exit(1)
    if not os.environ.get("PEXELS_API_KEY"):
        print("ERROR: PEXELS_API_KEY environment variable is not set.")
        print("Get a free API key at https://www.pexels.com/api/")
        sys.exit(1)
    if not args.no_subtitles:
        for font_path in (overlay.ARABIC_FONT_PATH, overlay.LATIN_FONT_PATH):
            if not os.path.isfile(font_path):
                print(f"ERROR: Font not found: {font_path}")
                sys.exit(1)
        try:
            overlay.require_text_layout()
        except RuntimeError as e:
            print(f"ERROR: {e}")
            sys.exit(1)

    if args.plan:
        try:
            render_plan(args.plan, subtitles=not args.no_subtitles)
        except Exception as e:
            log(f"ERROR: {e}")
            save_log()
            sys.exit(1)
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    all_verses = load_verses()
    total_all = len(all_verses)
    log(f"Loaded {total_all} verses from {VERSES_FILE}")

    state = load_state()
    use_subtitles = not args.no_subtitles
    update_state = False

    if args.test:
        to_generate = [(0, all_verses[0])]
        log("--test mode: generating only the first verse")
    elif args.verse is not None:
        if args.verse < 1 or args.verse > total_all:
            print(f"ERROR: --verse must be between 1 and {total_all}")
            sys.exit(1)
        idx = args.verse - 1
        to_generate = [(idx, all_verses[idx])]
        log(f"--verse mode: generating only verse {args.verse}")
    else:
        start_idx = state["next_index"] % total_all
        to_generate = []
        for offset in range(total_all):
            idx = (start_idx + offset) % total_all
            to_generate.append((idx, all_verses[idx]))
        update_state = True
        log(f"Resuming from verse {start_idx + 1} (state.json next_index={start_idx})")

    successes = 0
    failures = []

    for idx, verse in to_generate:
        try:
            if process_verse(verse, idx + 1, total_all, subtitles=use_subtitles):
                successes += 1
                if update_state:
                    state["next_index"] = (idx + 1) % total_all
                    save_state(state)
        except Exception as e:
            name = verse.get("name", f"{verse['surah']}:{verse['ayah']}")
            log(f"  ERROR processing {name}: {e}")
            failures.append(name)

    log("\n" + "=" * 60)
    log(f"COMPLETE: {successes}/{len(to_generate)} videos generated successfully")
    if failures:
        log(f"FAILED ({len(failures)}):")
        for name in failures:
            log(f"  - {name}")
    log(f"Output directory: {OUTPUT_DIR}")

    save_log()


if __name__ == "__main__":
    main()
