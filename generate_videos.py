#!/usr/bin/env python3
"""
Quran Verse Video Generator

Generates short-form vertical videos (1080x1920) of Quran verses.
The ayah stands on footage from Pexels, a page for every breath of the reciter,
and its words light up as they are recited. A JSON record beside each video names
the passage it contains, the reciter actually heard, and the footage credit.
"""

import argparse
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import namedtuple
from contextlib import suppress
from difflib import SequenceMatcher
from itertools import accumulate, pairwise
from math import inf
from operator import add, itemgetter
from urllib.parse import urljoin

# Fix Windows console encoding for Arabic text output
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import requests
from PIL import Image, ImageChops

import overlay
from captions import build_caption, build_youtube_description, build_youtube_title
from video_record import describe_word_times, passage_ref, read_record, write_record

# ── Constants ────────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(SCRIPT_DIR, "output")
VERSES_FILE = os.path.join(SCRIPT_DIR, "verses.json")
STATE_FILE = os.path.join(SCRIPT_DIR, "state.json")
LOG_FILE = os.path.join(OUTPUT_DIR, "generation.log")

ALQURAN_API_BASE = "https://api.alquran.cloud/v1"
QURAN_API_BASE = "https://api.quran.com/api/v4"
PEXELS_API_BASE = "https://api.pexels.com"
# Saheeh International on api.quran.com. The platform terms treat social-media
# video as end-user use when Quran Foundation is credited.
TRANSLATION_ID = 20
FOOTNOTE_TAG = re.compile(r"<sup foot_note=\d+>\d+</sup>")

# Lead-in the planner budgets for. The rendered delay is shorter: it is derived
# from where the first word is spoken (see process_verse).
AUDIO_DELAY_S = 1.5
MIN_AUDIO_DELAY_S = 0.3  # minimum visual buffer before first word
WHISPER_MODEL_SIZE = os.environ.get("WHISPER_MODEL", "large-v3")
EXTRA_DURATION_S = 3.0
SHORTS_MAX_S = 180  # YouTube Shorts accepts videos up to three minutes
API_SLEEP_S = 2
ANTICIPATION_S = 0.150  # a word starts to light up 150ms before the reciter says it
BREATH_S = 0.25  # a silence this long between two words is a breath
MIN_PAGE_S = 1.5  # anything shorter would only flash on the screen
LOOK_AHEAD_S = 0.6  # how long before its first word a page may come on
DISSOLVE_S = 1.5  # how long a clip takes to dissolve into its beginning when it has to repeat

# The recitations that Quran.com has word times for, by the reciter's name at AlQuran Cloud.
# There are none for Muhammad Ayyub.
TIMED_RECITATIONS = {"ar.abdurrahmaansudais": 3, "ar.husary": 6, "ar.alafasy": 7, "ar.minshawi": 9}
RECITATION_FILES = "https://verses.quran.com/"  # what a file's path in the answer belongs to
WORD_TIMES_TIMEOUT_S = 8
SAME_RECORDING_S = 0.1  # two copies of one recording differ by less than this in length
MIN_HEARD = 0.8  # how many of an ayah's words Whisper has to hear before they're lit one by one
AYAH_EDGE_S = 1.0  # how far outside its ayah Whisper may hear a word

FALLBACK_RECITER = "ar.alafasy"
FALLBACK_SCENERY = "ocean waves aerial"

# A clip never shows people, animals' faces, crosses, idols, graves or a brand, and nothing in it
# moves fast behind the words. Pexels puts the title of a clip into its address, so one whose
# title names any of that is passed over. A title doesn't say everything that's in the picture,
# so look at a video before it's posted.
UNSUITABLE = frozenset("""
    person people man men woman women boy boys girl girls child children kid kids baby couple family
    friends crowd tourist tourists hiker hikers surfer surfers swimmer swimmers diver divers climber
    climbers cyclist biker rider skier skiers farmer fisherman model bride groom hand hands face
    faces silhouette selfie yoga walking hiking surfing swimming diving riding fishing
    animal animals wildlife dog dogs cat cats horse horses cow cows cattle sheep goat goats deer lion
    tiger elephant monkey bear wolf fox bird birds eagle owl parrot duck ducks swan swans penguin
    penguins seal seals dolphin dolphins whale whales shark sharks turtle turtles fish
    church churches cathedral chapel cross crosses crucifix jesus christ christmas angel angels temple
    temples shrine pagoda buddha buddhist hindu statue statues sculpture idol idols cemetery graveyard
    grave graves gravestone tombstone tomb tombs
    logo logos brand sign billboard
    hyperlapse fast speeding racing race driving car cars traffic highway fpv
""".split())

# Instagram wants AAC at 128 kbps and the moov atom at the front of the file.
ENCODE_ARGS = [
    "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
]
BACKGROUND_FILTER = (
    "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30"
)

# A word of an ayah and when it's recited. One that isn't lit has a guessed time, just to turn the pages.
Word = namedtuple("Word", "text start end lit", defaults=(True,))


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

def _quran_get(path, **params):
    resp = requests.get(f"{QURAN_API_BASE}/{path}", params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def fetch_ayah_texts(surah, ayah_start, ayah_end):
    """Fetch the Arabic text of each ayah in a range, as recited.

    Returns (texts, surah_name, surah_name_ar) with one string per ayah, so the
    recitation can be timed ayah by ayah. The text is api.quran.com's
    text_qpc_hafs, which belongs to the font it's drawn with and ends with the
    ayah's number. It's used as served apart from outer whitespace, and it has no
    basmala ahead of ayah 1, so nothing is stripped. One request returns the
    whole chapter keyed by verse, which keeps a range to two requests.
    """
    verses = _quran_get("quran/verses/qpc_hafs", chapter_number=surah)["verses"]
    by_key = {v["verse_key"]: v["text_qpc_hafs"].strip() for v in verses}
    texts = [by_key.get(f"{surah}:{ayah}", "") for ayah in range(ayah_start, ayah_end + 1)]
    if not all(texts):
        raise RuntimeError(f"no Arabic text returned for {surah}:{ayah_start}-{ayah_end}")
    chapter = _quran_get(f"chapters/{surah}")["chapter"]
    return texts, chapter["name_simple"], chapter["name_arabic"]


def fetch_translations(surah, ayah_start, ayah_end):
    """Fetch the Saheeh International translation for each ayah in the range.

    Returns (translations, credit) where translations maps ayah number to its
    text and credit is the translation name the API reports. The only change is
    removing the inline footnote markers the source embeds and trimming outer
    whitespace; raises on any HTTP error, empty text or leftover markup so a
    planned reel never ships with a missing or partial translation.
    """
    translations = {}
    credit = None
    for ayah in range(ayah_start, ayah_end + 1):
        data = _quran_get(f"quran/translations/{TRANSLATION_ID}", verse_key=f"{surah}:{ayah}")
        entries = data["translations"]
        text = FOOTNOTE_TAG.sub("", entries[0]["text"]).strip() if entries else ""
        if not text:
            raise RuntimeError(f"empty translation for {surah}:{ayah}")
        if "<" in text:
            raise RuntimeError(f"unexpected markup in translation for {surah}:{ayah}")
        translations[ayah] = text
        credit = data["meta"]["translation_name"]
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
            per_ayah_durations.append(get_duration(audio_path))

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


def get_duration(path):
    """Get the duration of an audio or video file in seconds using ffprobe."""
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


def _is_suitable(video):
    # the address looks like https://www.pexels.com/video/video-of-forest-1448735/
    return UNSUITABLE.isdisjoint(re.split(r"[^a-z]+", (video.get("url") or "").lower()))


def fetch_background_video(query, dest):
    """Download a random HD portrait-oriented video from Pexels (>= 10s preferred).

    Clips whose title names something from UNSUITABLE are left out.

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
        return [v for v in r.json().get("videos", []) if _is_suitable(v)]

    videos = _search(query)
    if not videos:
        log(f"    No suitable Pexels results for '{query}', retrying with '{FALLBACK_SCENERY}'")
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


# ── Word timing ──────────────────────────────────────────────────────────────

def _get_or_give_up(url, **params):
    """GET with a short timeout and one more try, for something a video can be made without."""
    for last_try in (False, True):
        try:
            resp = requests.get(url, params=params, timeout=WORD_TIMES_TIMEOUT_S)
            resp.raise_for_status()
            return resp
        except requests.RequestException:
            if last_try:
                raise
            time.sleep(1)


def _usable_times(entry, count, duration, copy_path):
    """Return when each word of an ayah starts and ends, from Quran.com's entry for its recording.

    Raises ValueError unless there is one time for each word on the screen, in order, and the
    recording they were made for is the one in the video.
    """
    # each is [words before it, words up to it, start in ms, end in ms]
    times = [[int(value) for value in segment] for segment in entry.get("segments") or []]
    if len(times) != count:
        raise ValueError(f"{len(times)} word times for {count} words")
    if [segment[:2] for segment in times] != [[i, i + 1] for i in range(count)] \
            or any(after[2] < before[2] for before, after in pairwise(times)):
        raise ValueError("the word times are out of order")
    with open(copy_path, "wb") as f:
        f.write(_get_or_give_up(urljoin(RECITATION_FILES, entry["url"])).content)
    length = get_duration(copy_path)
    if abs(length - duration) > SAME_RECORDING_S:
        raise ValueError(f"the word times belong to a recording of {length:.2f}s, not {duration:.2f}s")
    return [(start / 1000, end / 1000) for _, _, start, end in times]


def fetch_word_times(surah, ayah, counts, durations, reciter):
    """Ask Quran.com when each word of a passage is recited.

    counts holds the number of words on the screen in each ayah, and durations the length of its
    recording. Returns a list for each ayah with the (start_s, end_s) of its words in that
    recording, or None where there's nothing to use. The log says why. Nothing is raised, since
    Whisper can take over.
    """
    found = [None] * len(counts)
    if reciter not in TIMED_RECITATIONS:
        log(f"  Quran.com has no word times for {reciter}")
        return found
    try:
        answer = _get_or_give_up(f"{QURAN_API_BASE}/quran/recitations/{TIMED_RECITATIONS[reciter]}",
                                 chapter_number=surah, fields="segments").json()
        entries = {entry["verse_key"]: entry for entry in answer["audio_files"]}
        with tempfile.TemporaryDirectory() as tmpdir:
            for i, (count, duration) in enumerate(zip(counts, durations, strict=True)):
                key = f"{surah}:{ayah + i}"
                try:
                    found[i] = _usable_times(entries.get(key, {}), count, duration, os.path.join(tmpdir, "copy.mp3"))
                except ValueError as e:
                    log(f"  {key}: {e}")
    except Exception as e:
        log(f"  No word times from Quran.com: {type(e).__name__}: {e}")
    return found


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

    Returns a list of (start_s, end_s, text), one per word it heard. Raises RuntimeError when
    Whisper cannot run or hears no words.
    """
    try:
        model = get_whisper_model()
        segments, _ = model.transcribe(
            audio_path, language="ar", word_timestamps=True, vad_filter=True
        )
        word_segments = [(w.start, w.end, w.word) for segment in segments for w in (segment.words or [])]
    except Exception as e:
        raise RuntimeError(f"Whisper timing failed: {type(e).__name__}: {e}") from e
    if not word_segments:
        raise RuntimeError("Whisper timing failed: no words detected in the recitation audio")
    log(f"  Whisper: {len(word_segments)} words detected, speech onset at {word_segments[0][0]:.3f}s")
    return word_segments


# Whisper writes everyday spelling and the mushaf has its own. So alif and hamza are left out of a
# comparison, and the letters that stand for each other count as one.
_SPELLING = str.maketrans({"\u0649": "\u064a", "\u0626": "\u064a", "\u0624": "\u0648", "\u0629": "\u0647",
                           **dict.fromkeys("\u0627\u0671\u0623\u0625\u0622\u0621")})


def _plain(text):
    return overlay.letters(text).translate(_SPELLING)


def pair_by_letters(units, heard):
    """Find the words of the text in what Whisper heard.

    heard holds (start_s, end_s, text) per word. Only the letters are compared, one after the
    other, so it doesn't matter that Whisper splits a word in two, joins two of them, or puts in
    the number of an ayah. Returns the (start_s, end_s) of every unit, or None for one of which it
    heard less than half.
    """
    text = [(letter, i) for i, unit in enumerate(units) for letter in _plain(unit)]
    sound = []
    for start, end, said in heard:
        said = _plain(said)
        edges = [start + (end - start) * i / len(said) for i in range(len(said) + 1)] if said else []
        sound += zip(said, pairwise(edges))
    places = [[] for _ in units]
    matcher = SequenceMatcher(None, [letter for letter, _ in text], [letter for letter, _ in sound], autojunk=False)
    for a, b, size in matcher.get_matching_blocks():
        for i in range(size):
            places[text[a + i][1]].append(sound[b + i][1])
    return [(found[0][0], found[-1][1]) if found and 2 * len(found) >= len(_plain(unit)) else None
            for unit, found in zip(units, places)]


def _fill_in(found, start, end):
    """Give every word of an ayah a time, from the ones that were heard between start and end.

    A word can't start before its ayah does, and one that wasn't heard gets its share of the time
    between its neighbours.
    """
    known = [(-1, start)]
    for i, times in enumerate(found):
        if times:
            known.append((i, min(max(times[0], known[-1][1]), end)))
    known.append((len(found), end))
    starts = [a + (b - a) * k / (j - i) for (i, a), (j, b) in pairwise(known) for k in range(j - i)][1:]
    return [(a, min(max(times[1], a), b) if times else b)
            for times, (a, b) in zip(found, pairwise([*starts, end]))]


def _spread(texts, start, end):
    """Share the time from start to end out over some texts by their length. Good enough to turn pages."""
    done = list(accumulate(map(len, texts), initial=0))
    return list(pairwise(start + (end - start) * part / done[-1] for part in done))


def time_words(ayah_units, surah, ayah, reciter, audio_path, durations):
    """Find out when every word is recited, on the clock of the whole recitation.

    Quran.com's times come first and Whisper is asked for the rest. An ayah that neither of them
    can time is shown whole, because nothing on the screen may look like it follows the voice when
    it doesn't. Returns the Words of each ayah and the name of the clock they follow, or None.
    """
    spans = list(pairwise(accumulate(durations, initial=0.0)))
    published = fetch_word_times(surah, ayah, [len(units) for units in ayah_units], durations, reciter)
    heard = []
    if not all(published):
        try:
            heard = transcribe_word_timestamps(audio_path)
        except RuntimeError as e:
            log(f"  {e}")
    pairs = iter(pair_by_letters([unit for units in ayah_units for unit in units], heard))
    ayahs, clocks = [], []
    for number, (units, times, (start, end)) in enumerate(zip(ayah_units, published, spans, strict=True), start=ayah):
        found = [next(pairs) for _ in units]
        if times:
            clock, times = "Quran.com", [(start + a, start + b) for a, b in times]
        else:
            found = [t if t and start - AYAH_EDGE_S <= t[0] < end + AYAH_EDGE_S else None for t in found]
            count = sum(map(bool, found))
            if count >= MIN_HEARD * len(units):
                clock, times = f"Whisper ({WHISPER_MODEL_SIZE})", _fill_in(found, start, end)
            else:
                log(f"  {surah}:{number} is shown whole: Whisper heard {count} of its {len(units)} words")
                clock, times = None, _spread(units, start, end)
        ayahs.append([Word(unit, *t, lit=clock is not None) for unit, t in zip(units, times)])
        clocks.append(clock)
    return ayahs, clocks


# ── Pages ────────────────────────────────────────────────────────────────────

def _texts(words):
    return [word.text for word in words]


def _seconds(words):
    return words[-1].end - words[0].start


def split_into_phrases(words):
    """Cut an ayah where the mushaf marks a place to stop."""
    phrases, first = [], 0
    for i, word in enumerate(words, start=1):
        if i == len(words) or overlay.has_pause_sign(word.text):
            phrases.append(words[first:i])
            first = i
    return phrases


def _cut(words, fits):
    """Cut a phrase into as few pages as hold it.

    If there's any other way, no page ends between two words that need each other (see
    overlay.leans_on). After that a page should end where the reciter breathes, or at least not
    in the middle of an expression, and be long enough to read. Then all of them should be
    about the same length.
    """
    if fits(words):
        return [words]
    best = [((0, 0, 0, 0), [])]  # for the first 0, 1, 2 ... words: how good the best pages are, and the pages
    for end, word in enumerate(words, start=1):
        leans = inside = 0
        if end < len(words):
            leans = overlay.leans_on(word.text, words[end].text)
            if words[end].start - word.end < BREATH_S:
                inside = 1 + overlay.runs_on(word.text)
        options = []
        for start in range(end - 1, -1, -1):
            page = words[start:end]
            if not fits(page):
                break
            length = sum(len(overlay.letters(word.text)) for word in page)
            cost = (leans, 1, inside + (_seconds(page) < MIN_PAGE_S), length ** 2)
            options.append((tuple(map(add, best[start][0], cost)), [*best[start][1], page]))
        if not options:
            raise ValueError(f"a word is too wide for the screen: {word.text}")
        best.append(min(options, key=itemgetter(0)))
    return best[-1][1]


def split_into_pages(words, fits):
    """Cut one ayah into pages. fits says whether some words can be on the screen together.

    A page ends where the mushaf marks a place to stop. A phrase between two such places stays
    whole if it fits, wherever the reciter breathes. One that's over too quickly to read shares
    the page of the one before it if both fit.
    """
    pages = []
    for phrase in split_into_phrases(words):
        if pages and min(_seconds(pages[-1]), _seconds(phrase)) < MIN_PAGE_S and fits(pages[-1] + phrase):
            pages[-1] = pages[-1] + phrase
        else:
            pages.extend(_cut(phrase, fits))
    return pages


def page_turns(pages):
    """When each page comes on, on the recitation's clock. The first is there from the beginning.

    A page comes on ANTICIPATION_S before its first word, or earlier when the
    reciter takes a breath, so it can be seen before his voice comes back.
    """
    turns = [-inf]
    for i, (before, after) in enumerate(pairwise(pages), start=1):
        voice = after[0].start
        turn = min(voice - ANTICIPATION_S, max(voice - LOOK_AHEAD_S, before[-1].end + overlay.FADE_OUT_S))
        if turn <= turns[-1]:
            raise ValueError(f"page {i} would be on screen for no time (from {turns[-1]:.3f}s to {turn:.3f}s)")
        turns.append(turn)
    return turns


def build_screen(ayahs, audio_duration, footer, translation=None):
    """Lay out everything there is to read in a video, and when it is on the screen.

    ayahs holds a list of Words per ayah. Every ayah is cut on its own, so a page
    never joins two of them. For a planned reel, translation is (text of each
    ayah, name of the translation). It turns together with the ayah it belongs
    to, and one that is too long for its place even at the smallest size is shown
    in parts, each for as long as its length asks. Returns the tracks that
    overlay.text_frames draws.
    """
    room = overlay.TEXT_HEIGHT if translation is None else overlay.ROOM_ABOVE_TRANSLATION
    size = overlay.choose_size([_texts(phrase) for words in ayahs for phrase in split_into_phrases(words)], room)
    pages_by_ayah = [split_into_pages(words, lambda page: overlay.fits_a_page(_texts(page), size, room))
                     for words in ayahs]
    pages = [page for ayah_pages in pages_by_ayah for page in ayah_pages]
    turns = page_turns(pages)
    lines = [overlay.set_lines(_texts(page), size) for page in pages]
    pitch = overlay.line_pitch(lines, size)
    height = overlay.ayah_height(lines, size, pitch)
    top = overlay.SAFE_TOP + (overlay.TEXT_HEIGHT - height) / 2
    credit, translation_track = None, []

    if translation is not None:
        translations, credit = translation
        below = height + overlay.TRANSLATION_GAP
        fitted = [overlay.fit_translation_pages(text, overlay.TEXT_HEIGHT - below) for text in translations]
        tallest = max(overlay.translation_height(len(part), font_size)
                      for font_size, parts in fitted for part in parts)
        top -= (overlay.TRANSLATION_GAP + tallest) / 2
        first = 0
        for (font_size, parts), ayah_pages in zip(fitted, pages_by_ayah):
            start, first = turns[first], first + len(ayah_pages)
            end = turns[first] if first < len(turns) else audio_duration
            times = _spread([" ".join(part) for part in parts], max(start, 0), end)
            translation_track += [
                overlay.Page(start if i == 0 else begin, overlay.translation_marks(part, font_size, top + below))
                for i, (part, (begin, _)) in enumerate(zip(parts, times))]

    ayah_track = [
        overlay.Page(turn, overlay.ayah_marks(
            page_lines, [word.start - ANTICIPATION_S if word.lit else None for word in page],
            size, pitch, top + height / 2))
        for turn, page_lines, page in zip(turns, lines, pages)]
    last_line = [overlay.Page(-inf, overlay.last_line_marks(footer, credit))]
    return [track for track in (ayah_track, translation_track, last_line) if track]


# ── Video composition ────────────────────────────────────────────────────────

def _run_ffmpeg(cmd, frames=()):
    """Run FFmpeg, writing raw frames to its standard input if it reads any."""
    # its messages go to a file, because a pipe could fill up while the frames are being written
    with tempfile.TemporaryFile() as errors, \
            subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors) as process:
        try:
            # FFmpeg closes the pipe once it has enough, and its exit code tells if that was an error
            with suppress(BrokenPipeError), process.stdin as pipe:
                for frame in frames:
                    pipe.write(frame)
        except BaseException:
            process.kill()  # or it would finish the video with the text standing still
            raise
        if process.wait() != 0:
            errors.seek(0)
            log(f"  FFmpeg stderr: {errors.read().decode(errors='replace')[-800:]}")
            raise subprocess.CalledProcessError(process.returncode, cmd)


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


def loop_softly(bg_path, dest, length):
    """Write a copy of a clip whose end dissolves into its beginning, so it can repeat without a jump."""
    _run_ffmpeg([
        "ffmpeg", "-y", "-i", bg_path, "-an",
        "-filter_complex",
        f"[0:v]{BACKGROUND_FILTER},split[a][b];"
        f"[a]trim=end={DISSOLVE_S},setpts=PTS-STARTPTS[start];"
        f"[b]trim=start={DISSOLVE_S},setpts=PTS-STARTPTS[rest];"
        f"[rest][start]xfade=duration={DISSOLVE_S}:offset={length - 2 * DISSOLVE_S:.3f}[outv]",
        "-map", "[outv]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p",
        dest,
    ])


def brightest_spots(bg_path, seconds):
    """The brightest every spot of the picture gets while the clip plays, one pixel per spot.

    The clip is cropped as in the video and looked at five times a second.
    """
    size = (overlay.WIDTH // overlay.SPOT, overlay.HEIGHT // overlay.SPOT)
    raw = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", bg_path, "-t", str(seconds), "-an",
            # the first fps saves scaling frames that nobody looks at
            "-vf", f"fps=5,{BACKGROUND_FILTER},fps=5,scale={size[0]}:{size[1]}:flags=area",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        check=True, capture_output=True,
    ).stdout
    step = size[0] * size[1] * 3
    if len(raw) < step:
        raise RuntimeError("the background video has no frames")
    brightest = Image.new("RGB", size)
    for i in range(0, len(raw), step):
        brightest = ImageChops.lighter(brightest, Image.frombytes("RGB", size, raw[i:i + step]))
    return brightest


def darken_filter(dark):
    """The FFmpeg filter that lays an even layer of black over a picture."""
    # drawbox would do it in one word, but it darkens the colour planes of 4:2:0 video four times
    keep = f"{1 - dark:.2f}"
    colour = f"(val-128)*{keep}+128"
    return f"format=yuv420p,lutyuv=y=(val-minval)*{keep}+minval:u={colour}:v={colour}"


def compose_video(bg_path, tracks, audio_path, output_path, video_duration, audio_delay_s):
    """Compose the final video: the footage, darkened evenly, and the text on it.

    The footage is darkened as much as its brightest spot behind the letters
    needs. The text is drawn frame by frame and goes to FFmpeg as a mask for white.
    """
    dark = overlay.darkness(brightest_spots(bg_path, video_duration), tracks)
    log(f"  Darkening the footage by {dark:.0%}")
    size = f"{overlay.WIDTH}x{overlay.HEIGHT}"
    delay_ms = int(audio_delay_s * 1000)
    filters = [
        f"[0:v]{BACKGROUND_FILTER},{darken_filter(dark)}[land]",
        f"color=white:size={size}:rate={overlay.FPS}[white]",
        "[white][1:v]alphamerge[letters]",
        "[land][letters]overlay[outv]",
        f"[2:a]adelay={delay_ms}|{delay_ms},apad[outa]",
    ]
    _run_ffmpeg([
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", bg_path,
        "-f", "rawvideo", "-pix_fmt", "gray", "-video_size", size, "-framerate", str(overlay.FPS), "-i", "pipe:0",
        "-i", audio_path,
        "-filter_complex", ";".join(filters),
        "-map", "[outv]", "-map", "[outa]",
        "-t", str(video_duration),
        *ENCODE_ARGS,
        output_path,
    ], overlay.text_frames(tracks, video_duration, audio_delay_s))


# ── Per-verse pipeline ───────────────────────────────────────────────────────

class PassageTooLong(RuntimeError):
    """The video would run past its length limit, so the caller can pick another passage."""


def process_verse(verse, number, total, subtitles=True, output_dir=None, max_total_s=None,
                  translation=False):
    """Process a single verse: fetch data, lay out the pages, compose the video.

    number is the verse's 1-based position in verses.json (it names the file and
    is stored in the record), or None for a planned reel. output_dir overrides
    where the mp4 is written; it defaults to OUTPUT_DIR so the daily pipeline is
    unchanged. Plan mode passes the reel's own directory. max_total_s is the
    planned reel's duration budget; without one the SHORTS_MAX_S limit applies.
    Either way PassageTooLong is raised before FFmpeg if the freshly measured
    audio plus lead-in and outro would exceed it.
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
        audio_duration = get_duration(audio_path)
        log(f"  Audio duration: {audio_duration:.1f}s")

        # 4b. Duration gate: abort before any FFmpeg work on a passage too long to post.
        limit = SHORTS_MAX_S if max_total_s is None else max_total_s
        projected = audio_duration + AUDIO_DELAY_S + EXTRA_DURATION_S
        if projected > limit:
            raise PassageTooLong(
                f"audio {audio_duration:.1f}s plus {AUDIO_DELAY_S + EXTRA_DURATION_S:.1f}s "
                f"lead-in and outro is {projected:.1f}s, over the {limit:.0f}s budget; "
                "choose a shorter passage or a faster reciter"
            )

        # 4c. Fetch translations up front (planned reels) so a missing one aborts early.
        translations, translation_credit = None, None
        if subtitles and translation:
            log("  Fetching translations...")
            translations, translation_credit = fetch_translations(surah, ayah, ayah_end)

        # 5. When each word is recited, before any footage is downloaded
        ayahs, audio_delay, word_times = None, MIN_AUDIO_DELAY_S, {}
        if subtitles:
            log("  Timing the words...")
            units = [overlay.word_units(text) for text in ayah_texts]
            ayahs, clocks = time_words(units, surah, ayah, reciter_used, audio_path, per_ayah_durations)
            word_times = {f"{surah}:{number}": clock for number, clock in enumerate(clocks, start=ayah)}
            log(f"  Word times: {describe_word_times(word_times)}")
            speech_onset = ayahs[0][0].start
            audio_delay = max(0.0, MIN_AUDIO_DELAY_S + ANTICIPATION_S - speech_onset)
            log(f"  Dynamic audio delay: {audio_delay:.3f}s (speech onset: {speech_onset:.3f}s)")
        video_duration = audio_delay + audio_duration + EXTRA_DURATION_S
        log(f"  Video duration: {video_duration:.1f}s (delay: {audio_delay:.2f}s)")

        # 6. Fetch background video
        log("  Fetching background video from Pexels...")
        background = fetch_background_video(query, bg_path)
        time.sleep(API_SLEEP_S)
        bg_length = get_duration(bg_path)
        if 2 * DISSOLVE_S < bg_length < video_duration:
            log(f"  The footage is {bg_length:.0f}s long, so it repeats")
            loop_path = os.path.join(tmpdir, "loop.mp4")
            loop_softly(bg_path, loop_path, bg_length)
            bg_path = loop_path

        output_filename = (f"verse_{number:04d}_{surah}_{ayah}.mp4" if number
                           else f"reel_{surah}_{ayah}.mp4")
        output_path = os.path.join(out_dir, output_filename)

        if subtitles:
            footer = overlay.Footer(surah_name_ar, surah_name, ref_label)
            trans_args = None
            if translations is not None:
                trans_args = ([translations[num] for num in range(ayah, ayah_end + 1)], translation_credit)
            log(f"  Laying out {sum(map(len, units))} words...")
            tracks = build_screen(ayahs, audio_duration, footer, trans_args)
            log(f"  Composing {len(tracks[0])} pages with FFmpeg...")
            compose_video(bg_path, tracks, audio_path, output_path, video_duration, audio_delay)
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
            "word_times": word_times,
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
    word_times = {}

    for idx, verse in to_generate:
        try:
            if path := process_verse(verse, idx + 1, total_all, subtitles=use_subtitles):
                successes += 1
                word_times.update(read_record(path)["word_times"])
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
    log(f"Word times: {describe_word_times(word_times)}")
    log(f"Output directory: {OUTPUT_DIR}")

    save_log()


if __name__ == "__main__":
    main()
