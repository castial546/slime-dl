"""Slime downloader API (StrataHost): GET /song/<video_id> -> audio file.
Header X-Slime-Key must match SLIME_DOWNLOADER_KEY env.
No cookies: Netherlands IP tested clean 2026-12-23 (4-8s/song).
"""
import os, time, glob, shutil, threading, subprocess, urllib.request, hashlib, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import yt_dlp

# Gibel 2026-12-23: cookies + PO token + fresh IP teeno chahiye.
# Cookies folder me cookies*.txt rakho; har try me nakli copy jati hai,
# asli file ko yt-dlp haath nahi lagata (burn se bachav).
COOKIE_FILES = sorted(glob.glob("cookies/cookies*.txt"))
_cookie_idx = [0]

POT_BIN = "vendor/bgutil-pot"
POT_URL = ("https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/"
           "releases/download/v0.8.1/bgutil-pot-linux-x86_64")
POT_SHA = "e7c264a574fa2705b6e5dc62283a8a4e80130f27b9d7e9df44e6b09aa6151a87"

def ensure_pot():
    try:
        urllib.request.urlopen("http://127.0.0.1:4416/ping", timeout=2)
        return True
    except Exception:
        pass
    try:
        if not os.path.isfile(POT_BIN):
            os.makedirs("vendor", exist_ok=True)
            data = urllib.request.urlopen(POT_URL, timeout=60).read()
            if hashlib.sha256(data).hexdigest() != POT_SHA:
                print("[dl] pot sha mismatch", flush=True)
                return False
            open(POT_BIN, "wb").write(data)
            os.chmod(POT_BIN, 0o755)
        subprocess.Popen([POT_BIN, "server", "--host", "127.0.0.1",
                          "--port", "4416"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            time.sleep(0.5)
            try:
                urllib.request.urlopen("http://127.0.0.1:4416/ping", timeout=2)
                print("[dl] pot provider ready", flush=True)
                return True
            except Exception:
                continue
    except Exception as e:
        print(f"[dl] pot fail {str(e)[:120]}", flush=True)
    return False

POT_READY = [False]

KEY = os.environ.get("SLIME_DOWNLOADER_KEY", "")
CACHE = "dl-cache"
os.makedirs(CACHE, exist_ok=True)
CACHE_MAX_BYTES = int(os.environ.get("DL_CACHE_MAX_MB", "800")) * 1024 * 1024
_locks = {}
_locks_guard = threading.Lock()

def _vid_lock(vid):
    with _locks_guard:
        return _locks.setdefault(vid, threading.Lock())

def _prune_cache(keep):
    # 5 GB disk par cache bina seema ke na bhare: sabse purani file pehle hatao.
    try:
        files = [h for h in glob.glob(os.path.join(CACHE, "*"))
                 if not h.endswith(".part") and h != keep]
        total = sum(os.path.getsize(h) for h in files)
        if keep and os.path.exists(keep):
            total += os.path.getsize(keep)
        for h in sorted(files, key=os.path.getmtime):
            if total <= CACHE_MAX_BYTES:
                break
            total -= os.path.getsize(h)
            os.remove(h)
    except OSError:
        pass

def download(vid):
    hits = glob.glob(os.path.join(CACHE, f"{vid}.*"))
    hits = [h for h in hits if not h.endswith(".part")]
    if hits:
        return hits[0]
    opts = {"format": "251/140/bestaudio/best",
            "outtmpl": os.path.join(CACHE, f"{vid}.%(ext)s"),
            "noplaylist": True, "socket_timeout": 15, "retries": 1}
    deno = shutil.which("deno") or os.path.expanduser("~/.local/bin/deno")
    if deno and os.path.isfile(deno):
        opts["js_runtimes"] = {"deno": {"path": deno}}
    if POT_READY[0]:
        opts["extractor_args"] = {
            "youtubepot-bgutilhttp": {"base_url": ["http://127.0.0.1:4416"]}}
    # Cookies rotation: har download agli file, nakli copy ke saath.
    tmp_cookie = None
    if COOKIE_FILES:
        src = COOKIE_FILES[_cookie_idx[0] % len(COOKIE_FILES)]
        _cookie_idx[0] += 1
        fd, tmp_cookie = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        shutil.copyfile(src, tmp_cookie)
        opts["cookiefile"] = tmp_cookie
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(f"https://www.youtube.com/watch?v={vid}",
                             download=True)
    finally:
        if tmp_cookie:
            try:
                os.remove(tmp_cookie)
            except OSError:
                pass
    hits = [h for h in glob.glob(os.path.join(CACHE, f"{vid}.*"))
            if not h.endswith(".part")]
    return hits[0] if hits else None

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        if self.path == "/health":
            return self._send(200, b"ok")
        if not KEY or self.headers.get("X-Slime-Key") != KEY:
            return self._send(403, b"forbidden")
        if not self.path.startswith("/song/"):
            return self._send(404, b"not found")
        vid = self.path[6:].split("?")[0]
        if not vid.replace("-", "").replace("_", "").isalnum() or len(vid) > 20:
            return self._send(400, b"bad id")
        t0 = time.time()
        try:
            with _vid_lock(vid):
                path = download(vid)
                _prune_cache(path)
        except Exception as e:
            print(f"[dl] {vid} fail {str(e)[:160]}", flush=True)
            return self._send(502, b"download failed")
        if not path:
            return self._send(502, b"no file")
        data = open(path, "rb").read()
        print(f"[dl] {vid} ok bytes={len(data)} sec={time.time()-t0:.1f}", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "audio/webm")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def _send(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_tunnel(port):
    # StrataHost public address 525 de raha hai (2026-12-23), isliye
    # Cloudflare quick tunnel se bahar ka rasta: URL log me aayga.
    import re
    try:
        binp = "vendor/cloudflared"
        if not os.path.isfile(binp):
            os.makedirs("vendor", exist_ok=True)
            data = urllib.request.urlopen(
                "https://github.com/cloudflare/cloudflared/releases/latest/"
                "download/cloudflared-linux-amd64", timeout=120).read()
            open(binp, "wb").write(data)
            os.chmod(binp, 0o755)
        p = subprocess.Popen([binp, "tunnel", "--no-autoupdate",
                              "--url", f"http://127.0.0.1:{port}"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        for line in p.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m:
                print(f"[dl] TUNNEL_URL {m.group(0)}", flush=True)
    except Exception as e:
        print(f"[dl] tunnel fail {str(e)[:140]}", flush=True)

if __name__ == "__main__":
    POT_READY[0] = ensure_pot()
    print(f"[dl] cookies={len(COOKIE_FILES)} pot={POT_READY[0]}", flush=True)
    port = int(os.environ.get("PORT", "8080"))
    print(f"[dl] listening {port}", flush=True)
    threading.Thread(target=start_tunnel, args=(port,), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
