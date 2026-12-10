#!/usr/bin/env python3
"""Download the Windows Server Evaluation ISO from Microsoft's Evaluation Center.

    download-iso.py [--version 2022] [--lang en-us] [OUT.iso]

Reads the public Evaluation Center page (no account, no key), takes its official
go.microsoft.com download link for the ISO in the chosen language, and downloads it
(about 5 GB). Same approach as dockur/windows. Skips the download if OUT exists.
"""
import argparse
import html
import os
import re
import sys
import urllib.request

PAGE = "https://www.microsoft.com/en-us/evalcenter/download-windows-server-{version}"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}


def get(url, method="GET"):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA, method=method), timeout=60)


def find_iso_link(version, lang):
    page = html.unescape(get(PAGE.format(version=version)).read().decode("utf-8", "replace"))
    links = list(dict.fromkeys(re.findall(r"https://go\.microsoft\.com/fwlink/?(?:p/)?\?[^\"'<>\s]+", page)))
    if not links:
        sys.exit(f"no download link found on {PAGE.format(version=version)} (page layout changed?)")
    # The page lists the ISO in every language (same LinkID, different culture=); the VHD and
    # Azure links exist in English only. So the ISO's LinkID is the one with the most languages.
    by_id = {}
    for link in links:
        m = re.search(r"linkid=(\d+)", link, re.I)
        c = re.search(r"culture=([a-z]{2}-[a-z]{2})", link, re.I)
        if m and c:
            by_id.setdefault(m.group(1), {})[c.group(1).lower()] = link
    if not by_id:
        sys.exit("no language-specific download link on the page (page layout changed?)")
    iso = max(by_id.values(), key=len)
    if lang not in iso:
        sys.exit(f"no {lang} ISO; languages on the page: {', '.join(sorted(iso))}")
    return iso[lang]


def download(link, out):
    tmp = out + ".part"
    with get(link) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        print(f"downloading {r.geturl()}\n  -> {out} ({total / 1e9:.1f} GB)", flush=True)
        done, last = 0, -1
        while chunk := r.read(4 << 20):
            f.write(chunk)
            done += len(chunk)
            pct = done * 100 // total if total else -1
            if pct != last and pct % 5 == 0:
                print(f"  {pct}%" if total else f"  {done >> 20} MB", flush=True)
                last = pct
    if total and done != total:
        sys.exit(f"incomplete download ({done} of {total} bytes), run again")
    os.replace(tmp, out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", nargs="?", help="output file (default: windows-server-VERSION-eval.iso)")
    ap.add_argument("--version", default="2022", help="2022 (tested), 2025, 2019, ... (default 2022)")
    ap.add_argument("--lang", default="en-us", help="ISO language (default en-us)")
    ap.add_argument("--print-url", action="store_true", help="only print the download link")
    a = ap.parse_args()
    out = a.out or f"windows-server-{a.version}-eval.iso"

    if os.path.exists(out) and not a.print_url:
        print(f"{out} already there, not downloading again (delete it to re-download)")
        return
    link = find_iso_link(a.version, a.lang.lower())
    if a.print_url:
        print(link)
        return
    download(link, out)


if __name__ == "__main__":
    main()
