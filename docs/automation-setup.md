# Posting from GitHub Actions: Setup Guide

Set up the GitHub Actions workflow that renders one Quran passage video and posts it to Instagram, Facebook, and YouTube. In this repo it has no schedule, so it posts only when you start it. Step 4 has the lines that make it run every day.

Every service used here has a free tier that covers one post a day. Setup takes about an hour, once.

---

## How it works

```
On each run:

  GitHub Actions runner starts
    -> Checks out the repo
    -> Reads state.json to find which entry is next
    -> Renders the video (footage + Arabic text + recitation audio)
    -> Writes a JSON record beside the video naming its passage
    -> Posts it as an Instagram Reel through the Meta Graph API
    -> Posts it as a Facebook video through the Meta Graph API
    -> Uploads it as a YouTube Short through the YouTube Data API
    -> Records the result in state.json
    -> Rebases, commits, and pushes state.json back to the repo
```

Title, caption, and description for every post are built from the record beside the video, never from the cursor in `state.json`. A video is always posted under the passage it contains. Captions and descriptions credit the reciter, the translation when one is shown, the Pexels photographer with a link to the footage, and Quran Foundation.

A video longer than three minutes cannot be a YouTube Short, so a passage whose recitation plus 4.5 seconds of lead-in and outro would pass 180 seconds is skipped. The run renders the next passage that fits, posts that one, and moves the cursors past the skipped passage. The log line `Skipping <passage>` names each one.

The workflow allows 30 minutes per run and one run at a time. GitHub Free includes 2,000 Actions minutes a month for private repositories; check GitHub's billing page for the current allowance.

---

## Prerequisites

- A GitHub account
- An Instagram account set to **Professional** (Creator or Business); switch in Settings > Account
- A Facebook Page linked to the Instagram account
- A YouTube channel
- A Pexels API key (https://www.pexels.com/api/)

---

## Step 1: Create a Meta developer app

This gives you API access to post Reels to Instagram and videos to Facebook.

1. Go to **https://developers.facebook.com** and log in with the Facebook account that owns your Page
2. Click **Create App**
3. Select **Business** as the app type
4. Name it anything (for example "Quran Daily Posts") and click **Create**
5. In the app dashboard, click **Add Product** in the left sidebar
6. Add **Facebook Login for Business** (click Set Up)
7. Add **Instagram Graph API** (click Set Up)
8. Go to **App Settings > Basic**
9. Copy your **App ID** and **App Secret** and keep them somewhere safe

### Get your access token

10. Open the **Graph API Explorer**: https://developers.facebook.com/tools/explorer/
11. In the top-right dropdown, select your app
12. Click **Generate Access Token**
13. A Facebook login popup appears. Approve all requested permissions:
    - `pages_show_list`
    - `pages_read_engagement`
    - `pages_manage_posts`
    - `instagram_basic`
    - `instagram_content_publish`
14. Copy the token that appears. This is your **short-lived user token** and expires in about an hour.

### Find your Page ID and Instagram user ID

15. In Graph API Explorer, enter this in the query field and click Submit:
    ```
    GET /me/accounts
    ```
16. Find your Facebook Page in the results and copy its **id**. This is your **FB_PAGE_ID**.

17. Now query:
    ```
    GET /{your_page_id}?fields=instagram_business_account
    ```
18. Copy the **id** inside `instagram_business_account`. This is your **IG_USER_ID**.

### Convert to a long-lived token

19. Create a `.env` file in the project root with these values:
    ```
    META_APP_ID=your_app_id
    META_APP_SECRET=your_app_secret
    META_SHORT_TOKEN=the_token_from_step_14
    IG_USER_ID=from_step_18
    FB_PAGE_ID=from_step_16
    ```
    `.env` is gitignored. Keep every token out of commits, issue text, and shell history.

20. Run the setup script:
    ```bash
    python3 setup_meta.py
    ```
    It exchanges the short-lived token for a page access token and saves it as `META_ACCESS_TOKEN` in `.env`.

21. If it prints your Instagram username, the setup worked. If it prints an error, check that the Instagram account is linked to the Facebook Page and that you approved every permission.

The scripts send the token in an `Authorization` header and never put it in a URL. Log output redacts token values and token query parameters.

---

## Step 2: Set up the YouTube API

This gives you access to upload Shorts to your channel.

1. Go to **https://console.cloud.google.com**
2. Click **Select a project**, then **New Project**, name it (for example "Quran Shorts"), and click **Create**
3. In the left sidebar, go to **APIs & Services > Library**
4. Search for **YouTube Data API v3**, open it, and click **Enable**
5. Go to **APIs & Services > Credentials**
6. If prompted to configure the consent screen:
   - User type: **External**
   - App name: anything; your email as support email and as developer contact
   - Scopes: skip for now
   - Test users: add your own Google account
7. Back in Credentials, click **Create Credentials > OAuth client ID**
8. Application type: **Desktop app**; name it anything; click **Create**
9. Copy the **Client ID** and **Client Secret**

10. Add them to `.env`:
    ```
    YOUTUBE_CLIENT_ID=your_client_id
    YOUTUBE_CLIENT_SECRET=your_client_secret
    ```

11. Run the setup script:
    ```bash
    python3 setup_youtube.py
    ```
    It opens a browser for Google sign-in. Approve access and the script saves `YOUTUBE_REFRESH_TOKEN` to `.env`.

### Refresh tokens expire after seven days in Testing status

While the OAuth consent screen is in **Testing** status and the user type is External, Google expires refresh tokens after seven days, and the daily upload then fails with an invalid-grant error. To get a token that keeps working, set the consent screen's publishing status to **In production** (Google Auth Platform > Audience), then run `setup_youtube.py` again. Google may show an unverified-app warning at sign-in; as the owner of the project you can continue past it.

### Uploads stay private until the project passes an audit

Per YouTube's API revision history (28 July 2020), videos uploaded through `videos.insert` from an unverified API project created after that date are locked to private. The restriction lifts when the project passes a compliance audit. Request it with the [YouTube API Services Audit and Quota Extension Form](https://support.google.com/youtube/contact/yt_api_form). There is no audit page in Google Cloud Console itself.

Until the audit passes, every upload arrives private. You can set videos to public by hand in YouTube Studio.

### Quota

New projects get a default of 100 `videos.insert` calls per day, counted in their own bucket, plus 10,000 units a day for every other method (YouTube Data API quota documentation). One upload a day is far inside that. The quota resets at midnight Pacific time.

---

## Step 3: Push to GitHub

1. Create a **private** repository on GitHub

2. Push the project to it:
   ```bash
   git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPO.git
   git push -u origin master
   ```
   If your default branch has another name, change the `branches` line in `.github/workflows/ci.yml` to match. The daily workflow pushes to whichever branch it runs on.

3. Go to your repo on GitHub, then **Settings > Secrets and variables > Actions**

4. Add each of these as a **repository secret**:

   | Secret name | Value |
   |---|---|
   | `PEXELS_API_KEY` | Your Pexels API key |
   | `META_ACCESS_TOKEN` | The page token from `setup_meta.py` |
   | `IG_USER_ID` | Your Instagram Business Account ID |
   | `FB_PAGE_ID` | Your Facebook Page ID |
   | `YOUTUBE_CLIENT_ID` | Your YouTube OAuth Client ID |
   | `YOUTUBE_CLIENT_SECRET` | Your YouTube OAuth Client Secret |
   | `YOUTUBE_REFRESH_TOKEN` | The refresh token from `setup_youtube.py` |

The workflow file declares `contents: write` for itself, which is what lets it push the `state.json` update. The repository's default workflow permission can stay on read-only. The `ci.yml` workflow reads the repo and nothing else, and uses no secrets.

---

## Step 4: Enable the workflow

1. Go to your repo's **Actions** tab
2. Select **Daily Quran Post**. If the workflow is disabled, GitHub shows an **Enable workflow** button.
3. To test it immediately, choose **Run workflow**
4. Watch the run. If it succeeds, check Instagram, Facebook, and YouTube for the new post.

### Run it every day

The schedule is off. To turn it on, add two lines under `on:` in `.github/workflows/daily_post.yml`, above `workflow_dispatch`:

```yaml
  schedule:
    - cron: '0 14 * * *'   # 14:00 UTC, 8 AM in Calgary during daylight time and 7 AM otherwise
```

Before you do, check `next_index` in `state.json`, because that is the passage the next run starts from. Pexels footage is not reviewed before it is posted. Use https://crontab.guru to pick another time.

GitHub disables scheduled workflows in a repository with no activity for 60 days; pushing a commit or enabling the workflow again restores the schedule.

---

## Step 5: Verify and monitor

After the first successful run:

- **Instagram**: the profile shows the new Reel
- **Facebook**: the Page shows the new video
- **YouTube**: YouTube Studio shows the new Short (private until the audit passes)
- **state.json**: `next_index` and `next_post_index` have each moved forward by one, and the history has an entry naming the passage

To watch ongoing runs, open the **Actions** tab. A failed run shows its log, and GitHub emails you about failed workflows by default.

---

## Posting from your own machine

The same script runs locally, with the keys in `.env`:

```bash
python3 auto_post.py --dry-run          # read-only: shows what would be rendered and posted
python3 auto_post.py --generate-only    # render one video, post nothing
python3 auto_post.py --post-only        # post the latest rendered video
python3 auto_post.py --post-all         # post every unposted video in output/
python3 auto_post.py --platform meta    # Meta only
python3 auto_post.py --platform youtube # YouTube only
```

`--dry-run` renders nothing, calls no platform API, and writes neither `state.json` nor a log file.

`state.json` holds two cursors: `next_index` (which entry to render next) and `next_post_index` (which entry to post next). This lets you render in a batch with `generate_videos.py` and post the videos later with `--post-all`. The history below them keeps the last 100 posts, and the workflow passes over a passage it finds there, so a video you posted by hand is not made and posted again.

---

## Troubleshooting

**"Pillow has no raqm, fribidi support, which Arabic text needs"**
- Pillow draws Arabic only through its Raqm layout engine, and the render stops without it. On Linux install `libfribidi0`; on macOS `brew install fribidi`; on Windows use WSL. The workflow installs `libfribidi0` itself.

**"... is shown whole"**
- Neither Quran.com nor Whisper could time that ayah, so its words are all white from the start instead of lighting up one by one. The video is still made. The lines before it say why, and the line "Word times" after the results sums up the whole video.
- If it says "Whisper timing failed", the reason follows on the same line. `av` must stay at the version in `requirements.txt`: `faster-whisper` 1.2.1 cannot open audio with `av` 19.

**"Instagram container status is ERROR"**
- Meta's Reels specification asks for MP4 or MOV, H.264 with 4:2:0 chroma, AAC at 128 kbps, 23 to 60 fps, the `moov` atom at the front of the file, a duration from 3 seconds to 15 minutes, and at most 300 MB. The renderer produces that format.
- The script uploads the file directly through Meta's resumable endpoint (no public URL), polls up to 30 times, and stops without publishing on ERROR. Retry once before investigating.

**"Meta token invalid"**
- Page access tokens from the page token flow should not expire, but if yours stops working, run `setup_meta.py` again and update the `META_ACCESS_TOKEN` secret.

**"YouTube upload quota exceeded"**
- The default is 100 uploads a day, so this means something else is uploading with the same project. Quota resets at midnight Pacific time.

**"YouTube invalid_grant"**
- The refresh token expired or was revoked. If the consent screen is in Testing status, tokens last seven days; see Step 2.

**"YouTube video uploaded as private"**
- The project has not passed the compliance audit. See Step 2.

**"Pexels returned no results"**
- The script falls back to the query "ocean waves aerial". If that also fails, Pexels may be down; the next day's run tries again.

**"GitHub Actions workflow not running"**
- Check that the workflow is enabled in the Actions tab and that Actions is allowed in Settings > Actions > General.
- A repository with no activity for 60 days has its scheduled workflows disabled.

---

## Planned reel delivery (optional)

The planned-reel mode (see [planned-reels.md](planned-reels.md)) emails a finished reel to you for review with `deliver_reel.py`. It reads five variables from the environment or `.env`, listed in `.env.example`:

```
SMTP_HOST=
SMTP_PORT=
SMTP_USER=
SMTP_PASS=
DELIVER_TO=
```

- `SMTP_HOST`: mail server hostname, for example `smtp.gmail.com`
- `SMTP_PORT`: `465` for implicit TLS, or a STARTTLS port such as `587`
- `SMTP_USER`: the sending account's address
- `SMTP_PASS`: an app password for that account, never the login password
- `DELIVER_TO`: the address that receives the reel for review

The server certificate and hostname are always verified, and the login is only attempted on an encrypted connection. `deliver_reel.py` attaches the mp4 when it is under 22 MB and otherwise emails the caption with the file's local path. These variables are used only for local review delivery, not by the daily workflow.

---

## Costs

| Service | Free allowance | Daily use | Cost |
|---|---|---|---|
| GitHub Actions | 2,000 min/month (private repos) | one run, 30 min cap | $0 |
| Pexels API | 200 requests/hour | a few requests | $0 |
| Quran.com API | no key required | two requests per passage, one per ayah for a translation | $0 |
| AlQuran Cloud API (audio) | no key required | a few requests per ayah | $0 |
| Meta Graph API | no charge | 1 post to each of 2 surfaces | $0 |
| YouTube Data API | 100 `videos.insert` calls/day | 1 upload | $0 |

---

## Maintaining long-term

With 1,282 entries in `verses.json`, the rotation goes through all of them before it starts again. At one video per day that is about 3.5 years.

Routine maintenance:
- When Meta retires an API version, change `GRAPH_API_VERSION` in both `auto_post.py` and `setup_meta.py`.
- If YouTube uploads start failing with `invalid_grant`, issue a new refresh token with `setup_youtube.py`.
- To add entries, edit `generate_verses_json.py` and rerun it. This reorders the rotation, so check the cursors in `state.json` afterwards.
- To change reciters or footage queries, edit the same generator and rerun it.
