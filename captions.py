#!/usr/bin/env python3
"""Caption, title, and description templates for Quran reels.

Maintainer-authored strings with placeholders, shared by the daily posting
pipeline and planned-reel rendering. These templates carry no commentary about
meaning. Every function takes the record written beside the rendered video, so a
post always names the passage in the file, the reciter heard in it, and the
translation shown in it.
"""

from video_record import passage_ref

RECITER_NAMES = {
    "ar.alafasy": "Mishary Rashid al-Afasy",
    "ar.husary": "Mahmoud Khaleel al-Husary",
    "ar.minshawi": "Muhammad Siddiq al-Minshawi",
    "ar.muhammadayyoub": "Muhammad Ayyub",
    "ar.abdurrahmaansudais": "Abdul Rahman As-Sudais",
}

CLOSING_LINE = "May Allah grant us understanding of His words."
HASHTAGS = (
    "#Quran #QuranRecitation #Islam #Muslim #DailyQuran "
    "#IslamicReminder #QuranVerses #Dawah #SadaqahJariyah"
)


def _reciter_line(record):
    """Credit the reciter heard in the video, which differs from the planned one after a fallback."""
    reciter = record.get("reciter_used") or record["reciter"]
    return f"Recited by Sheikh {RECITER_NAMES.get(reciter, reciter)}"


def _credit_lines(record):
    lines = [_reciter_line(record)]
    if record.get("translation"):
        lines.append(f"Translation: {record['translation']}")
    return "\n".join(lines)


def build_caption(record):
    return (
        f"{record['name']} | {passage_ref(record)}\n\n"
        f"{_credit_lines(record)}\n\n"
        f"{CLOSING_LINE}\n\n"
        f"{HASHTAGS}"
    )


def build_youtube_title(record):
    return f"{record['name']} | {passage_ref(record)} | Quran Recitation #Shorts"


def build_youtube_description(record):
    return (
        f"{record['name']} | {passage_ref(record)}\n\n"
        f"{_credit_lines(record)}\n\n"
        f"{CLOSING_LINE}"
    )
