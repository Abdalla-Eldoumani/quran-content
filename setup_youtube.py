#!/usr/bin/env python3
"""
One-time setup for YouTube Data API v3 access.

Runs the OAuth 2.0 flow to obtain a refresh token, then saves it to .env
as YOUTUBE_REFRESH_TOKEN.

Prerequisites:
  1. Create a project in Google Cloud Console
  2. Enable YouTube Data API v3
  3. Create OAuth 2.0 credentials (Desktop app type)
  4. Fill in YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env
  5. OAuth consent screen: add your own email as a Test User
     (APIs & Services > OAuth consent screen > Test users > Add users)
     Without this, you'll get "Error 403: access_denied" even as the project owner.
  6. Once the token is saved, set the consent screen's publishing status to
     In production. Google expires refresh tokens after 7 days while an
     external app is in Testing, which silently breaks the daily upload.
"""

import sys

try:
    from dotenv import load_dotenv, set_key
except ImportError:
    print("Missing python-dotenv. Install with: pip install python-dotenv")
    sys.exit(1)

try:
    from google_auth_oauthlib.flow import InstalledAppFlow
except ImportError:
    print("Missing google-auth-oauthlib. Install with: pip install google-auth-oauthlib")
    sys.exit(1)

import os

ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main():
    load_dotenv(ENV_PATH)

    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()

    if not client_id or not client_secret:
        print("ERROR: Missing required .env variables.")
        print("Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env")
        print("\nTo get these:")
        print("  1. Go to https://console.cloud.google.com/apis/credentials")
        print("  2. Create OAuth 2.0 Client ID (Desktop application)")
        print("  3. Copy Client ID and Client Secret to .env")
        sys.exit(1)

    # Build client config for the OAuth flow
    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    # Run OAuth flow
    print("Starting OAuth flow...")
    print("A browser window will open for Google authorization.")
    print("NOTE: If you get 'Error 403: access_denied', add your email")
    print("as a Test User in Google Cloud Console:")
    print("  APIs & Services > OAuth consent screen > Test users > Add users\n")

    flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    credentials = flow.run_local_server(port=0)

    if not credentials.refresh_token:
        print("ERROR: No refresh token received.")
        print("This can happen if you've already authorized this app.")
        print("Revoke access at https://myaccount.google.com/permissions")
        print("then re-run this script.")
        sys.exit(1)

    # Save refresh token
    set_key(ENV_PATH, "YOUTUBE_REFRESH_TOKEN", credentials.refresh_token)
    print("Saved YOUTUBE_REFRESH_TOKEN to .env")

    # The upload scope cannot read channel details, so a channel lookup would
    # fail with a permission error. The first upload is the real credential test.
    print("The upload scope cannot list channels, so these credentials are first")
    print("exercised by an upload. Check the video's visibility after the first one.")

    print("\n" + "=" * 60)
    print("Before the first scheduled upload")
    print("=" * 60)
    print("""
1. Publishing status. While the OAuth consent screen is in Testing, Google
   expires this refresh token after 7 days. Set it to In production
   (OAuth consent screen, publishing status).

2. Visibility. Per Google's API revision history (28 July 2020), videos
   uploaded with videos.insert from an unverified API project created after
   that date are restricted to private viewing until the project passes a
   compliance audit. If the first upload is private, submit the
   "YouTube API Services - Audit and Quota Extension Form":
     https://support.google.com/youtube/contact/yt_api_form

3. Quota. The default is 100 videos.insert calls per day, far above one
   upload a day.
""")

    print("Next steps:")
    print("  1. Copy YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET,")
    print("     and YOUTUBE_REFRESH_TOKEN to GitHub Secrets")
    print("  2. Test with: python3 auto_post.py --dry-run --platform youtube")


if __name__ == "__main__":
    main()
