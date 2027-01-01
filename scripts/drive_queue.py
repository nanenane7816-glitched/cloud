#!/usr/bin/env python3
import argparse
import datetime
import json
import os
import re
import zipfile

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

TOKEN_URI = "https://oauth2.googleapis.com/token"


def get_drive():
    client_id = os.environ.get("YT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("DRIVE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError("Missing YT_CLIENT_ID, YT_CLIENT_SECRET, or DRIVE_REFRESH_TOKEN.")
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
    )
    creds.refresh(Request())
    return build("drive", "v3", credentials=creds)


def list_folder(drive, folder_id: str):
    files = []
    page_token = None
    q = f"'{folder_id}' in parents and trashed = false"
    while True:
        resp = drive.files().list(
            q=q,
            fields="nextPageToken, files(id, name, createdTime, modifiedTime, size)",
            orderBy="createdTime asc",
            pageToken=page_token,
        ).execute()
        files.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return files


def download_file(drive, file_id: str, dest_path: str):
    req = drive.files().get_media(fileId=file_id)
    with open(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, req, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def extract_prefix(name: str):
    m = re.match(r"^(.+?)(?:\.zip(?:\.part\d+)?|\.ready)$", name)
    return m.group(1) if m else None


def download_and_extract_prefix(drive, folder_id: str, prefix: str, dest_dir: str):
    os.makedirs(dest_dir, exist_ok=True)
    files = list_folder(drive, folder_id)
    single = [f for f in files if f["name"] == f"{prefix}.zip"]
    parts = sorted(
        [f for f in files if re.match(rf"^{re.escape(prefix)}\.zip\.part\d+$", f["name"])],
        key=lambda x: x["name"],
    )
    zip_out = os.path.join(dest_dir, "bundle.zip")
    if single:
        print(f"[QUEUE] Downloading {single[0]['name']}...", flush=True)
        download_file(drive, single[0]["id"], zip_out)
    elif parts:
        print(f"[QUEUE] Downloading & stitching {len(parts)} chunks for {prefix}...", flush=True)
        with open(zip_out, "wb") as out_f:
            for p in parts:
                tmp = os.path.join(dest_dir, p["name"])
                download_file(drive, p["id"], tmp)
                with open(tmp, "rb") as pf:
                    out_f.write(pf.read())
                os.remove(tmp)
    else:
        raise RuntimeError(f"No .zip or .zip.part* found for prefix {prefix!r}")

    with zipfile.ZipFile(zip_out) as z:
        z.extractall(dest_dir)
    print(f"[QUEUE] Extracted bundle into {dest_dir}", flush=True)


def cmd_poll(drive, queue_folder_id: str, dest_dir: str):
    files = list_folder(drive, queue_folder_id)
    names = {f["name"] for f in files}
    chosen = None
    for f in files:
        name = f["name"]
        if name.startswith("DONE_"):
            continue
        if name.endswith(".zip"):
            chosen = name[:-4]
            break
        if name.endswith(".ready"):
            chosen = name[:-6]
            break

    gh_out = os.environ.get("GITHUB_OUTPUT", "")
    if not chosen:
        print("[QUEUE] No pending episodes in KAIRO QUEUE.", flush=True)
        if gh_out:
            with open(gh_out, "a", encoding="utf-8") as fh:
                fh.write("has_job=false\n")
        return

    print(f"[QUEUE] Found pending episode: {chosen}", flush=True)
    download_and_extract_prefix(drive, queue_folder_id, chosen, dest_dir)
    cfg_path = os.path.join(dest_dir, "config.json")
    cfg = json.load(open(cfg_path, encoding="utf-8")) if os.path.isfile(cfg_path) else {}

    out = {
        "has_job": "true",
        "ep_prefix": chosen,
        "total_frames": str(cfg.get("total_frames", 1200)),
        "samples": str(cfg.get("samples", 4)),
        "step": str(cfg.get("step", 2)),
        "output_name": str(cfg.get("output_name", chosen)),
        "upload_to_drive": str(cfg.get("upload_to_drive", True)).lower(),
        "upload_to_youtube": str(cfg.get("upload_to_youtube", True)).lower(),
        "privacy": str(cfg.get("privacy", "unlisted")),
    }
    print("[QUEUE] Loaded config:", out, flush=True)
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            for k, v in out.items():
                fh.write(f"{k}={v}\n")


def cmd_mark_done(drive, queue_folder_id: str, prefix: str):
    files = list_folder(drive, queue_folder_id)
    count = 0
    for f in files:
        name = f["name"]
        if name.startswith("DONE_"):
            continue
        if extract_prefix(name) == prefix:
            drive.files().update(fileId=f["id"], body={"name": f"DONE_{name}"}).execute()
            count += 1
    print(f"[QUEUE] Marked {count} queue files as DONE_ for {prefix}.", flush=True)


def cmd_cleanup(drive, renders_folder_id: str, queue_folder_id: str, days: float):
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=days)

    def purge(folder_id: str, only_done_prefix: bool, label: str):
        if not folder_id:
            return
        files = list_folder(drive, folder_id)
        deleted = 0
        for f in files:
            name = f["name"]
            if only_done_prefix and not name.startswith("DONE_"):
                continue
            ts_str = f.get("modifiedTime") or f.get("createdTime")
            if not ts_str:
                continue
            dt = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            if dt < cutoff:
                drive.files().delete(fileId=f["id"]).execute()
                print(f"[CLEANUP] Deleted old {label} file (> {days}d): {name}", flush=True)
                deleted += 1
        print(f"[CLEANUP] {label}: deleted {deleted} file(s).", flush=True)

    purge(renders_folder_id, only_done_prefix=False, label="KAIRO 3D RENDERS")
    purge(queue_folder_id, only_done_prefix=True, label="KAIRO QUEUE (DONE_)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["poll", "download", "mark_done", "cleanup"])
    ap.add_argument("--prefix", default="")
    ap.add_argument("--dest", default="work_ep")
    ap.add_argument("--days", type=float, default=2.0)
    args = ap.parse_args()

    drive = get_drive()
    queue_id = os.environ.get("KAIRO_QUEUE_FOLDER_ID", "").strip()
    renders_id = os.environ.get("TOI_DRIVE_FOLDER_ID", "").strip()

    if args.action == "poll":
        cmd_poll(drive, queue_id, args.dest)
    elif args.action == "download":
        download_and_extract_prefix(drive, queue_id, args.prefix, args.dest)
    elif args.action == "mark_done":
        cmd_mark_done(drive, queue_id, args.prefix)
    elif args.action == "cleanup":
        cmd_cleanup(drive, renders_id, queue_id, args.days)


if __name__ == "__main__":
    main()
