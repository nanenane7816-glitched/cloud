#!/usr/bin/env python3
import argparse
import json
import os
import re

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

TOKEN_URI = "https://oauth2.googleapis.com/token"


def sanitize_description(text: str) -> str:
    text = text.replace("->", "→").replace("<-", "←").replace("=>", "⇒")
    text = re.sub(r"[<>]", "", text)
    encoded = text.encode("utf-8")
    if len(encoded) > 4950:
        text = encoded[:4950].decode("utf-8", errors="ignore")
    return text.strip()


def make_creds(refresh_token: str) -> Credentials:
    client_id = os.environ.get("YT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError("Missing YT_CLIENT_ID, YT_CLIENT_SECRET, or refresh token.")
    creds = Credentials(
        token=None,
        refresh_token=refresh_token.strip(),
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
    )
    creds.refresh(Request())
    return creds


def upload_to_drive(mp4_path: str, folder_id: str) -> None:
    token = os.environ.get("DRIVE_REFRESH_TOKEN", "").strip()
    creds = make_creds(token)
    drive = build("drive", "v3", credentials=creds)
    meta = {"name": os.path.basename(mp4_path)}
    if folder_id:
        meta["parents"] = [folder_id]
    media = MediaFileUpload(mp4_path, mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    req = drive.files().create(body=meta, media_body=media, fields="id, name, webViewLink")
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"[DRIVE] Upload {int(status.progress() * 100)}%", flush=True)
    print(f"[DRIVE] Done: {resp.get('name')} -> {resp.get('webViewLink')}", flush=True)


def upload_to_youtube(mp4_path: str, meta_path: str, thumb_path: str, privacy: str) -> None:
    token = os.environ.get("TOI_REFRESH_TOKEN", "").strip()
    creds = make_creds(token)
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    body = {
        "snippet": {
            "title": meta.get("title", os.path.splitext(os.path.basename(mp4_path))[0])[:100],
            "description": sanitize_description(meta.get("description", "")),
            "tags": meta.get("tags", []),
            "categoryId": str(meta.get("categoryId", "1")),
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    yt = build("youtube", "v3", credentials=creds)
    media = MediaFileUpload(mp4_path, mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"[YOUTUBE] Upload {int(status.progress() * 100)}%", flush=True)

    vid = resp["id"]
    print(f"[YOUTUBE] Uploaded ({privacy}): https://youtu.be/{vid}", flush=True)

    if thumb_path and os.path.exists(thumb_path):
        try:
            yt.thumbnails().set(
                videoId=vid,
                media_body=MediaFileUpload(thumb_path, mimetype="image/jpeg"),
            ).execute()
            print(f"[YOUTUBE] Thumbnail attached: {os.path.basename(thumb_path)}", flush=True)
        except Exception as e:
            print(f"[YOUTUBE] Thumbnail skipped: {e}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--thumbnail", default="")
    ap.add_argument("--drive", action="store_true")
    ap.add_argument("--youtube", action="store_true")
    ap.add_argument("--privacy", default="unlisted", choices=["unlisted", "private", "public"])
    args = ap.parse_args()

    if args.drive:
        upload_to_drive(args.video, os.environ.get("TOI_DRIVE_FOLDER_ID", "").strip())
    if args.youtube:
        upload_to_youtube(args.video, args.metadata, args.thumbnail, args.privacy)


if __name__ == "__main__":
    main()
