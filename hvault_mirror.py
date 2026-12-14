#!/usr/bin/env python3
"""H-VAULT mirror tool: resumable, parallel, hash-verified archiver.

Usage:
  python hvault_mirror.py urls.txt -o vault -j 4
  python hvault_mirror.py urls.txt -o vault --wayback     # also ask Wayback Machine to snapshot each URL
  python hvault_mirror.py --verify vault                  # re-check every file against manifest

urls.txt: one URL per line, '#' for comments.
Re-running is safe: finished files are skipped, partial files resume (HTTP Range).
"""
import argparse, hashlib, json, os, sys, threading, time
import urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = "H-VAULT-mirror/1.0 (preservation project)"
lock = threading.Lock()

def local_path(root, url):
    p = urllib.parse.urlparse(url)
    name = os.path.basename(urllib.parse.unquote(p.path)) or "index.html"
    safe_dir = (p.netloc + os.path.dirname(urllib.parse.unquote(p.path))).replace("..", "_")
    return os.path.join(root, safe_dir.strip("/"), name)

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def fetch(url, dest, retries=5):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    for attempt in range(1, retries + 1):
        try:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            if have:
                req.add_header("Range", f"bytes={have}-")
            with urllib.request.urlopen(req, timeout=30) as r:
                mode = "ab" if (have and r.status == 206) else "wb"
                with open(part, mode) as f:
                    while chunk := r.read(1 << 18):
                        f.write(chunk)
            os.replace(part, dest)
            return
        except urllib.error.HTTPError as e:
            if e.code == 416 and os.path.exists(part):   # already complete
                os.replace(part, dest); return
            if e.code in (403, 404, 410):
                raise
            err = e
        except Exception as e:
            err = e
        time.sleep(min(2 ** attempt, 30))
    raise err

def job(url, root, manifest):
    dest = local_path(root, url)
    if os.path.exists(dest) and url in manifest and manifest[url]["sha256"] == sha256_file(dest):
        return url, "skip", manifest[url]
    fetch(url, dest)
    return url, "ok", {"path": os.path.relpath(dest, root), "size": os.path.getsize(dest),
                       "sha256": sha256_file(dest), "fetched": int(time.time())}

def wayback(url):
    try:
        req = urllib.request.Request("https://web.archive.org/save/" + url, headers={"User-Agent": UA})
        urllib.request.urlopen(req, timeout=60).read(1)
        return True
    except Exception:
        return False

def verify(root):
    mf = os.path.join(root, "manifest.json")
    data = json.load(open(mf))
    bad = [u for u, m in data.items()
           if not os.path.exists(os.path.join(root, m["path"]))
           or sha256_file(os.path.join(root, m["path"])) != m["sha256"]]
    print(f"{len(data) - len(bad)}/{len(data)} OK")
    for u in bad: print("BAD:", u)
    return 1 if bad else 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="?")
    ap.add_argument("-o", "--out", default="vault")
    ap.add_argument("-j", "--jobs", type=int, default=4)
    ap.add_argument("--wayback", action="store_true")
    ap.add_argument("--verify", metavar="DIR")
    a = ap.parse_args()
    if a.verify: sys.exit(verify(a.verify))
    if not a.urls: ap.error("urls file required")

    urls = [l.strip() for l in open(a.urls) if l.strip() and not l.startswith("#")]
    os.makedirs(a.out, exist_ok=True)
    mf = os.path.join(a.out, "manifest.json")
    manifest = json.load(open(mf)) if os.path.exists(mf) else {}
    failed = []
    with ThreadPoolExecutor(a.jobs) as ex:
        futs = {ex.submit(job, u, a.out, manifest): u for u in urls}
        for i, fu in enumerate(as_completed(futs), 1):
            u = futs[fu]
            try:
                _, status, meta = fu.result()
                with lock:
                    manifest[u] = meta
                    json.dump(manifest, open(mf, "w"), indent=1)   # save progress continuously
                print(f"[{i}/{len(urls)}] {status:4} {meta['size']:>12,} B  {u}")
            except Exception as e:
                failed.append(u); print(f"[{i}/{len(urls)}] FAIL {u}: {e}")
    if a.wayback:
        for u in urls:
            print("wayback", "ok  " if wayback(u) else "fail", u); time.sleep(5)
    if failed:
        open(os.path.join(a.out, "failed.txt"), "w").write("\n".join(failed))
        print(f"{len(failed)} failed -> failed.txt (re-run to retry)")
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
