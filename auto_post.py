#!/usr/bin/env python3
"""
Quran video posting pipeline.

Generates the next video in the rotation with generate_videos.py and posts it
to Instagram (Reel), Facebook (Page video), and YouTube (Short). Each video is
posted under the passage named in the record written beside it, never under
whatever the rotation cursor happens to point at.

Usage:
  python3 auto_post.py                    # Full pipeline: generate + post
  python3 auto_post.py --generate-only    # Generate video only
  python3 auto_post.py --post-only        # Post last generated video
  python3 auto_post.py --dry-run          # Read-only: show what would be posted
  python3 auto_post.py --platform meta    # Post to Meta (IG+FB) only
  python3 auto_post.py --platform youtube # Post to YouTube only
"""

import argparse
import datetime
import glob
import logging
import os
import re
import sys
import time

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from captions import build_caption, build_youtube_description, build_youtube_title
from generate_videos import OUTPUT_DIR, PassageTooLong, load_state, load_verses, process_verse, save_state
from video_record import describe_word_times, passage_ref, read_record

GRAPH_API_VERSION = "v25.0"
GRAPH_API = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
SECRET_ENV_NAMES = ("META_ACCESS_TOKEN", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
SECRET_PARAM = re.compile(r"(access_token|client_secret|refresh_token)=[^&\s'\"]+")

logger = logging.getLogger("auto_post")


def redact(text):
    """Mask credential values and credential query parameters in a log line."""
    for name in SECRET_ENV_NAMES:
        value = os.environ.get(name, "")
        if len(value) >= 8:
            text = text.replace(value, "[redacted]")
    return SECRET_PARAM.sub(r"\1=[redacted]", text)


class RedactFilter(logging.Filter):
    def filter(self, record):
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup_logging(to_file=True):
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    handlers = [logging.StreamHandler(sys.stdout)]
    if to_file:
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        handlers.append(logging.FileHandler(os.path.join(OUTPUT_DIR, "auto_post.log"), mode="a", encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(fmt)
        handler.addFilter(RedactFilter())
        logger.addHandler(handler)


def _graph_headers(token):
    """Send the token as a header so it never appears in a URL, a log line or an exception."""
    return {"Authorization": f"OAuth {token}"}


def post_to_instagram(video_path, caption, dry_run=False):
    """Post a Reel to Instagram via the Meta resumable upload flow.

    Creates a REELS container with upload_type=resumable, uploads the file bytes
    to the rupload.facebook.com uri the container returns, then polls and
    publishes. The access token travels only in an Authorization header and is
    never logged; error responses are truncated in case they echo context.
    """
    token = os.environ.get("META_ACCESS_TOKEN", "")
    ig_user_id = os.environ.get("IG_USER_ID", "")
    if not token or not ig_user_id:
        logger.error("Instagram: META_ACCESS_TOKEN or IG_USER_ID not set")
        return False
    if dry_run:
        logger.info("Instagram: DRY RUN - would create a resumable REELS container, "
                    "upload the file to rupload.facebook.com, poll status, and publish")
        return True
    headers = _graph_headers(token)
    # Fail fast with a clear message on an expired or invalid token.
    if requests.get(f"{GRAPH_API}/me", headers=headers, timeout=10).status_code != 200:
        logger.error("Instagram: token invalid or expired (Graph code 190). Re-run setup_meta.py")
        return False
    # 1. Create a resumable Reel container.
    logger.info("Instagram: creating resumable Reel container...")
    resp = requests.post(
        f"{GRAPH_API}/{ig_user_id}/media",
        data={"media_type": "REELS", "upload_type": "resumable", "caption": caption},
        headers=headers, timeout=30,
    )
    if resp.status_code != 200:
        logger.error(f"Instagram: container creation failed ({resp.status_code}): {resp.text[:300]}")
        return False
    container = resp.json()
    container_id = container.get("id")
    upload_uri = container.get("uri")
    if not container_id or not upload_uri:
        logger.error(f"Instagram: missing container id or upload uri: {resp.text[:300]}")
        return False
    logger.info(f"  Container ID: {container_id}")
    # 2. Upload the file bytes to the resumable endpoint.
    file_size = os.path.getsize(video_path)
    logger.info(f"Instagram: uploading {file_size} bytes to the resumable endpoint...")
    with open(video_path, "rb") as f:
        up = requests.post(
            upload_uri,
            headers={**headers, "offset": "0", "file_size": str(file_size)},
            data=f.read(), timeout=300,
        )
    if up.status_code != 200:
        logger.error(f"Instagram: file upload failed ({up.status_code}): {up.text[:300]}")
        return False
    # 3. Poll for readiness (hard cap of 30 polls).
    for _ in range(30):
        time.sleep(10)
        poll = requests.get(
            f"{GRAPH_API}/{container_id}",
            params={"fields": "status_code"}, headers=headers, timeout=10,
        )
        status = poll.json().get("status_code", "")
        logger.info(f"  Container status: {status}")
        if status == "FINISHED":
            break
        if status == "ERROR":
            logger.error(f"Instagram: container {container_id} error: {poll.text[:300]}")
            return False
    else:
        logger.error(f"Instagram: container {container_id} not FINISHED after 30 polls; retry later")
        return False
    # 4. Publish.
    logger.info("Instagram: publishing Reel...")
    pub = requests.post(
        f"{GRAPH_API}/{ig_user_id}/media_publish",
        data={"creation_id": container_id}, headers=headers, timeout=30,
    )
    if pub.status_code != 200:
        logger.error(f"Instagram: publish failed ({pub.status_code}): {pub.text[:300]}")
        return False
    logger.info(f"Instagram: published (ID: {pub.json().get('id', '?')})")
    return True


def post_to_facebook(video_path, caption, dry_run=False):
    """Post a video to Facebook Page."""
    token = os.environ.get("META_ACCESS_TOKEN", "")
    page_id = os.environ.get("FB_PAGE_ID", "")
    if not token or not page_id:
        logger.error("Facebook: META_ACCESS_TOKEN or FB_PAGE_ID not set")
        return False
    if dry_run:
        logger.info("Facebook: DRY RUN - would upload video to Page")
        return True
    logger.info("Facebook: Uploading video to Page...")
    with open(video_path, "rb") as f:
        resp = requests.post(
            f"{GRAPH_API}/{page_id}/videos", files={"file": f},
            data={"description": caption}, headers=_graph_headers(token), timeout=300,
        )
    if resp.status_code != 200:
        logger.error(f"Facebook: upload failed ({resp.status_code}): {resp.text[:300]}")
        return False
    logger.info(f"Facebook: Posted (ID: {resp.json().get('id', '?')})")
    return True


def post_to_youtube(video_path, title, description, dry_run=False):
    """Upload a Short to YouTube via Data API v3."""
    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "")
    if not all([client_id, client_secret, refresh_token]):
        logger.error("YouTube: Missing YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, or YOUTUBE_REFRESH_TOKEN")
        return False
    if dry_run:
        logger.info("YouTube: DRY RUN - would upload Short")
        return True
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError:
        logger.error("YouTube: Missing google-api-python-client or google-auth")
        return False
    logger.info("YouTube: Uploading Short...")
    creds = Credentials(
        token=None, refresh_token=refresh_token,
        client_id=client_id, client_secret=client_secret,
        token_uri="https://oauth2.googleapis.com/token",
    )
    youtube = build("youtube", "v3", credentials=creds)
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {
                "title": title, "description": description,
                "tags": ["Quran", "Islam", "Recitation", "Shorts"],
                "categoryId": "22",
            },
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
        },
        media_body=MediaFileUpload(video_path, mimetype="video/mp4", resumable=True),
    )
    response = request.execute()
    video_id = response.get("id", "?")
    logger.info(f"YouTube: Uploaded (ID: {video_id}, https://youtu.be/{video_id})")
    # Uploads from an API project that has not passed the audit are forced private.
    effective = response.get("status", {}).get("privacyStatus")
    if effective and effective != "public":
        logger.warning(
            f"YouTube: the upload is {effective}, not public. Videos from an unaudited API "
            "project stay private until the audit is approved (see docs/automation-setup.md)."
        )
    return True


def find_last_video():
    """Find the most recently generated video in OUTPUT_DIR."""
    if not os.path.isdir(OUTPUT_DIR):
        return None
    mp4s = [f for f in os.listdir(OUTPUT_DIR) if f.endswith(".mp4")]
    if not mp4s:
        return None
    mp4s.sort(key=lambda f: os.path.getmtime(os.path.join(OUTPUT_DIR, f)), reverse=True)
    return os.path.join(OUTPUT_DIR, mp4s[0])


def find_video_for(index):
    """Find the generated video for the verse at 0-based index, or None."""
    matches = sorted(glob.glob(os.path.join(OUTPUT_DIR, f"verse_{index + 1:04d}_*.mp4")))
    return matches[0] if matches else None


def posted_files(state):
    return {
        h.get("video") for h in state.get("history", [])
        if h.get("video") and any(h.get("platforms", {}).values())
    }


def find_unposted_videos(state):
    """Find all videos in OUTPUT_DIR that haven't been successfully posted, sorted by name."""
    if not os.path.isdir(OUTPUT_DIR):
        return []
    done = posted_files(state)
    mp4s = sorted(f for f in os.listdir(OUTPUT_DIR) if f.endswith(".mp4") and f not in done)
    return [os.path.join(OUTPUT_DIR, f) for f in mp4s]


def post_one_video(video_path, record, state, total, platform=None, dry_run=False,
                   advance_post_only=False):
    """Post a single video to platforms. Updates state and saves it unless dry_run.

    The caption, title and description come from the record beside the video.
    Returns True if at least one platform succeeded.
    """
    index = record.get("index")  # 0-based rotation position; None for a planned reel

    caption = build_caption(record)
    yt_title = build_youtube_title(record)
    yt_desc = build_youtube_description(record)
    logger.info(f"Caption:\n{caption}")

    results = {}
    post_meta = platform is None or platform == "meta"
    post_youtube = platform is None or platform == "youtube"

    if post_meta:
        for name, post in (("instagram", post_to_instagram), ("facebook", post_to_facebook)):
            try:
                results[name] = post(video_path, caption, dry_run=dry_run)
            except Exception as e:
                logger.error(f"{name.capitalize()}: {type(e).__name__}: {e}")
                results[name] = False

    if post_youtube:
        try:
            results["youtube"] = post_to_youtube(video_path, yt_title, yt_desc, dry_run=dry_run)
        except Exception as e:
            logger.error(f"YouTube: {type(e).__name__}: {e}")
            results["youtube"] = False

    any_succeeded = any(results.values())
    summary = ", ".join(f"{p}: {'OK' if s else 'FAILED'}" for p, s in results.items())
    logger.info(f"Results: {summary}")
    if record.get("word_times"):
        logger.info(f"Word times: {describe_word_times(record['word_times'])}")
    if dry_run:
        return any_succeeded

    state["history"].append({
        "index": index,
        "passage": passage_ref(record),
        "date": datetime.date.today().isoformat(),
        "video": os.path.basename(video_path),
        "platforms": results,
        "error": None,
    })
    state["history"] = state["history"][-100:]
    if any_succeeded and index is not None:
        state["next_post_index"] = (index + 1) % total
        if not advance_post_only or state["next_index"] == index:
            state["next_index"] = (index + 1) % total
    save_state(state)
    return any_succeeded


def run_direct(args):
    """Post one specific file through the platform functions, touching no state.

    Caption, title, and description come from the flags, falling back to the
    sidecars beside the video (caption.txt, youtube_title.txt,
    youtube_description.txt) and then to the record beside it. state.json is
    never read or written.
    """
    video_path = args.video
    if not os.path.isfile(video_path):
        logger.error(f"Video not found: {video_path}")
        return 2
    reel_dir = os.path.dirname(os.path.abspath(video_path))
    try:
        record = read_record(video_path)
    except FileNotFoundError:
        record = None

    def read_sidecar(name):
        path = os.path.join(reel_dir, name)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        return None

    if args.caption_file:
        if not os.path.isfile(args.caption_file):
            logger.error(f"Caption file not found: {args.caption_file}")
            return 2
        with open(args.caption_file, "r", encoding="utf-8") as f:
            caption = f.read().strip()
    else:
        caption = read_sidecar("caption.txt") or (build_caption(record) if record else None)
    if not caption:
        logger.error("No caption: pass --caption-file or place caption.txt beside the video")
        return 2

    title = (args.title or read_sidecar("youtube_title.txt")
             or (build_youtube_title(record) if record else caption.splitlines()[0]))
    description = (read_sidecar("youtube_description.txt")
                   or (build_youtube_description(record) if record else caption))

    post_meta = args.platform is None or args.platform == "meta"
    post_youtube = args.platform is None or args.platform == "youtube"

    logger.info(f"Direct post: {os.path.basename(video_path)} (no state.json changes)")
    logger.info(f"Caption:\n{caption}")

    results = {}
    if post_meta:
        for name, post in (("instagram", post_to_instagram), ("facebook", post_to_facebook)):
            try:
                results[name] = post(video_path, caption, dry_run=args.dry_run)
            except Exception as e:
                logger.error(f"{name.capitalize()}: {type(e).__name__}: {e}")
                results[name] = False
    if post_youtube:
        try:
            results["youtube"] = post_to_youtube(video_path, title, description, dry_run=args.dry_run)
        except Exception as e:
            logger.error(f"YouTube: {type(e).__name__}: {e}")
            results["youtube"] = False

    summary = ", ".join(f"{p}: {'OK' if s else 'FAILED'}" for p, s in results.items())
    logger.info(f"Results: {summary}")
    if args.dry_run:
        logger.info("DRY RUN complete.")
    return 0 if any(results.values()) or args.dry_run else 1


def post_all(args, state, total):
    """Post every unposted video in output/, each under its own record."""
    unposted = find_unposted_videos(state)
    if not unposted:
        logger.info("No unposted videos found in output/.")
        return 0
    logger.info(f"Found {len(unposted)} unposted video(s)")

    successes = failures = 0
    for i, video_path in enumerate(unposted, start=1):
        logger.info("")
        try:
            record = read_record(video_path)
        except FileNotFoundError as e:
            logger.error(f"[{i}/{len(unposted)}] Skipping {os.path.basename(video_path)}: {e}")
            failures += 1
            continue
        logger.info(f"[{i}/{len(unposted)}] Posting: {record['name']} ({passage_ref(record)})")
        logger.info(f"  Video: {os.path.basename(video_path)}")
        if post_one_video(video_path, record, state, total, platform=args.platform,
                          dry_run=args.dry_run, advance_post_only=True):
            successes += 1
        else:
            failures += 1

    logger.info("")
    logger.info("=" * 60)
    logger.info(f"Posted {successes}/{len(unposted)} videos ({failures} failed)")
    return 0 if successes > 0 else 1


def post_only(args, state, total):
    """Post the most recently generated video that has not been posted."""
    video_path = find_last_video()
    if not video_path:
        logger.error("No video found in output/. Run without --post-only first.")
        return 2
    video_filename = os.path.basename(video_path)
    if video_filename in posted_files(state):
        logger.error(f"Video already posted: {video_filename}. Generate a new one first.")
        return 0
    try:
        record = read_record(video_path)
    except FileNotFoundError as e:
        logger.error(str(e))
        return 2
    logger.info(f"Posting {record['name']} ({passage_ref(record)}) from {video_filename}")
    logger.info(f"Reciter: {record.get('reciter_used') or record['reciter']}")

    ok = post_one_video(video_path, record, state, total, platform=args.platform,
                        dry_run=args.dry_run, advance_post_only=True)
    if args.dry_run:
        logger.info("DRY RUN complete.")
    return 0 if ok or args.dry_run else 1


def generate_fitting(verses, index, posted=()):
    """Render the passage at index, or the next unposted one short enough for a Short.

    posted holds the references of passages that already went out. Returns
    (index, video_path) for the passage that was rendered, so the rotation cursor
    moves past the ones skipped.
    """
    total = len(verses)
    for _ in range(total):
        ref = passage_ref(verses[index])
        if ref in posted:
            logger.info(f"Skipping {ref}: already posted")
        else:
            try:
                return index, process_verse(verses[index], index + 1, total)
            except PassageTooLong as e:
                logger.warning(f"Skipping {ref}: {e}")
        index = (index + 1) % total
    raise RuntimeError("no passage in verses.json fits the Shorts length limit")


def generate_and_post(args, state, verses):
    """Generate the next verse in the rotation and post it."""
    total = len(verses)
    index = state["next_index"] % total
    verse = verses[index]
    logger.info(f"Verse {index + 1}/{total}: {verse['name']} ({passage_ref(verse)})")
    logger.info(f"Reciter: {verse['reciter']}")

    if args.dry_run:
        logger.info("DRY RUN: no video is generated and no state is written")
        video_path = find_video_for(index)
        if video_path:
            record = read_record(video_path)
        else:
            record = {**verse, "index": index, "reciter_used": verse["reciter"]}
        if args.generate_only:
            return 0
    else:
        logger.info("Generating video...")
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        try:
            posted = {h.get("passage") for h in state["history"] if any(h["platforms"].values())}
            index, video_path = generate_fitting(verses, index, posted)
            if not video_path:
                logger.error("Video generation returned no path")
                return 2
            logger.info(f"Video generated: {video_path}")
            record = read_record(video_path)
        except Exception as e:
            logger.error(f"Video generation failed: {e}")
            return 2

        if args.generate_only:
            logger.info("--generate-only: Skipping posting")
            state["next_index"] = (index + 1) % total
            save_state(state)
            logger.info(f"State updated: next_index={state['next_index']}")
            return 0

    ok = post_one_video(video_path, record, state, total, platform=args.platform,
                        dry_run=args.dry_run)
    if args.dry_run:
        logger.info("DRY RUN complete.")
    return 0 if ok or args.dry_run else 1


def build_parser():
    parser = argparse.ArgumentParser(description="Automated Quran video posting pipeline")
    parser.add_argument("--generate-only", action="store_true", help="Generate video only, don't post")
    parser.add_argument("--post-only", action="store_true", help="Post last generated video")
    parser.add_argument("--post-all", action="store_true", help="Post all unposted videos in output/")
    parser.add_argument("--dry-run", action="store_true",
                        help="Read-only: show what would be posted, write no state and call no API")
    parser.add_argument("--platform", choices=["meta", "youtube"], help="Target specific platform")
    parser.add_argument("--video", help="Post a specific mp4 directly, with no state.json changes")
    parser.add_argument("--caption-file",
                        help="Caption file for --video (defaults to caption.txt beside the video)")
    parser.add_argument("--title",
                        help="YouTube title for --video (defaults to youtube_title.txt or the caption's first line)")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    setup_logging(to_file=not args.dry_run)
    logger.info("=" * 60)
    logger.info("Quran Auto-Post Pipeline")
    logger.info("=" * 60)

    if args.video:
        return run_direct(args)

    state = load_state()
    verses = load_verses()
    if args.post_all:
        return post_all(args, state, len(verses))
    if args.post_only:
        return post_only(args, state, len(verses))
    return generate_and_post(args, state, verses)


if __name__ == "__main__":
    sys.exit(main())
