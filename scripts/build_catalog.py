#!/usr/bin/env python3
"""Build a PS5 Payload Manager custom repository catalog from sources.json.

Pure Python 3 standard library. For every repo listed in sources.json it finds the
newest (by published_at) non-draft release that has a matching asset, downloads the
asset, computes the SHA-256 of the .elf, and writes site/payloads.json plus a small
site/index.html landing page.

Raw .elf/.bin assets are linked directly to their GitHub release download URL.
.elf files extracted from a .zip are hosted on GitHub Pages under
<pages-base-url>/payloads/<id>/<filename>.
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile

API = "https://api.github.com"
UA = "ps5-payload-catalog-builder"
ID_RE = re.compile(r"^[a-z0-9._-]+$")
MAX_DOWNLOAD = 512 * 1024 * 1024  # Payload Manager download limit


def log(msg):
    print(msg, flush=True)


def warn(msg):
    print("WARNING: " + msg, file=sys.stderr, flush=True)


def http_get(url, accept=None, api=False, retries=3):
    headers = {"User-Agent": UA}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if api and token:
        headers["Authorization"] = "Bearer " + token
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read(MAX_DOWNLOAD + 1)
                if len(data) > MAX_DOWNLOAD:
                    raise RuntimeError("download larger than %d bytes: %s" % (MAX_DOWNLOAD, url))
                return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(3 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if attempt < retries - 1:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise last


def url_exists(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def as_list(v, default):
    if v is None or v == "":
        return list(default)
    if isinstance(v, str):
        return [v]
    return list(v)


def glob_match(name, patterns):
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, p.lower()) for p in patterns)


def parse_time(s):
    if not s:
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def pick_asset(release, asset_globs):
    """Return (asset, kind) where kind is 'elf' or 'zip', preferring direct .elf/.bin in glob priority order."""
    assets = release.get("assets") or []
    for g in asset_globs:
        direct = [a for a in assets if glob_match(a["name"], [g])
                  and a["name"].lower().endswith((".elf", ".bin"))]
        if direct:
            return direct[0], "elf"
    for g in asset_globs:
        zips = [a for a in assets if glob_match(a["name"], [g])
                and a["name"].lower().endswith(".zip")]
        if zips:
            return zips[0], "zip"
    return None, None


def extract_elf_from_zip(data, zip_globs, fallback_name):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        elfs = [n for n in names if n.lower().endswith(".elf")]
        matches = [n for n in elfs if glob_match(os.path.basename(n), zip_globs)] if zip_globs else []
        if not matches:
            matches = [n for n in elfs if os.path.basename(n).lower() == fallback_name.lower()]
        if not matches and len(elfs) == 1:
            matches = elfs
        if not matches:
            raise RuntimeError("no .elf matching %s inside zip (found: %s)" % (zip_globs, elfs))
        # Prefer the shallowest path if several match.
        matches.sort(key=lambda n: (n.count("/"), len(n)))
        return matches[0], z.read(matches[0])


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest().lower()


def build_entry(src, pages_base, site_dir):
    sid = src["id"]
    if not ID_RE.match(sid):
        raise RuntimeError("invalid id %r (allowed: [a-z0-9._-])" % sid)
    repo = src["repo"].strip().strip("/")
    if repo.lower().startswith("https://github.com/"):
        repo = repo[len("https://github.com/"):]
    owner, name = repo.split("/", 1)
    filename = src.get("filename") or (sid + ".elf")
    if not filename.lower().endswith(".elf"):
        raise RuntimeError("filename %r must end in .elf" % filename)
    local_file = src.get("local_file")
    if local_file:
        with open(local_file, "rb") as f:
            elf = f.read()
        if not elf.startswith(b"\x7fELF"):
            warn("%s: local file does not start with the ELF magic bytes" % sid)
        out_dir = os.path.join(site_dir, "payloads", sid)
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, filename), "wb") as f:
            f.write(elf)
        url = "%s/payloads/%s/%s" % (pages_base, sid, filename)
        checksum = sha256_hex(elf)
        entry = {
            "id": sid,
            "name": src.get("name") or name,
            "filename": filename,
            "url": url,
            "version": src.get("version") or "",
            "last_update": src.get("last_update") or "",
            "description": src.get("description") or "",
            "category": src.get("category") or "Uncategorized",
            "checksum": checksum,
            "author": src.get("author") or owner,
            "source": "https://github.com/%s/%s" % (owner, name),
        }
        if src.get("details_url"):
            entry["details_url"] = src["details_url"]
        log("OK   %-20s %-14s local %s (hosted on Pages)  sha256=%s  (%d bytes)" % (sid, entry["version"], local_file, checksum, len(elf)))
        return entry

    include_pre = bool(src.get("include_prereleases", False))
    asset_globs = as_list(src.get("asset_glob"), ["*.elf", "*.zip"])
    zip_globs = as_list(src.get("zip_elf_glob"), [])

    releases = json.loads(http_get("%s/repos/%s/%s/releases?per_page=15" % (API, owner, name),
                                   accept="application/vnd.github+json", api=True))
    if not isinstance(releases, list):
        raise RuntimeError("unexpected releases response: %s" % str(releases)[:200])
    candidates = []
    for r in releases:
        if r.get("draft"):
            continue
        if r.get("prerelease") and not include_pre:
            continue
        candidates.append(r)
    # Sort by publish time, newest first (tag order is unreliable, e.g. 1.17beta13b vs 1.7beta14a).
    candidates.sort(key=lambda r: parse_time(r.get("published_at") or r.get("created_at")), reverse=True)

    chosen = None
    for r in candidates:
        asset, kind = pick_asset(r, asset_globs)
        if asset:
            chosen = (r, asset, kind)
            break
    if not chosen:
        raise RuntimeError("no non-draft release%s with an asset matching %s" % (
            " (incl. pre-releases)" if include_pre else "", asset_globs))
    release, asset, kind = chosen

    blob = http_get(asset["browser_download_url"], accept="application/octet-stream")
    if kind == "elf":
        elf = blob
        url = asset["browser_download_url"]
        origin = "release asset " + asset["name"]
    else:
        inner, elf = extract_elf_from_zip(blob, zip_globs, filename)
        out_dir = os.path.join(site_dir, "payloads", sid)
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, filename), "wb") as f:
            f.write(elf)
        url = "%s/payloads/%s/%s" % (pages_base, sid, filename)
        origin = "%s -> %s (hosted on Pages)" % (asset["name"], inner)
    if not elf.startswith(b"\x7fELF"):
        warn("%s: downloaded file does not start with the ELF magic bytes" % sid)
    checksum = sha256_hex(elf)

    published = release.get("published_at") or release.get("created_at") or ""
    entry = {
        "id": sid,
        "name": src.get("name") or name,
        "filename": filename,
        "url": url,
        "version": release.get("tag_name") or "",
        "last_update": published[:10],
        "description": src.get("description") or "",
        "category": src.get("category") or "Uncategorized",
        "checksum": checksum,
        "author": src.get("author") or owner,
        "source": "https://github.com/%s/%s" % (owner, name),
    }
    details = src.get("details_url")
    if not details:
        try:
            meta = json.loads(http_get("%s/repos/%s/%s" % (API, owner, name),
                                       accept="application/vnd.github+json", api=True))
            branch = meta.get("default_branch") or "main"
        except Exception:
            branch = "main"
        cand = "https://raw.githubusercontent.com/%s/%s/%s/README.md" % (owner, name, branch)
        details = cand if url_exists(cand) else None
    if details:
        entry["details_url"] = details
    log("OK   %-20s %-14s %s  sha256=%s  (%d bytes)" % (sid, entry["version"], origin, checksum, len(elf)))
    return entry


def render_index(catalog, pages_base, built_at, failures):
    rows = []
    for p in catalog["payloads"]:
        rows.append(
            "<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td><a href=\"%s\">%s</a></td>"
            "<td>%s</td><td><code class=\"sha\">%s</code></td><td><a href=\"%s\">%s</a></td></tr>" % (
                html.escape(p["id"]), html.escape(p["name"]), html.escape(p["version"]),
                html.escape(p["url"]), html.escape(p["filename"]), html.escape(p["last_update"]),
                html.escape(p["checksum"]), html.escape(p["source"]), html.escape(p["source"].replace("https://github.com/", ""))))
    fail_html = ""
    if failures:
        fail_html = "<p class=\"warn\">Skipped this build: %s</p>" % html.escape(", ".join(failures))
    catalog_url = pages_base + "/payloads.json"
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1200px;margin:2rem auto;padding:0 1rem;color:#1d1d1f;background:#fafafa}
h1{margin-bottom:.25rem}.muted{color:#666}
code{background:#eee;padding:.1rem .3rem;border-radius:4px}
.url{font-size:1.1rem;padding:.6rem .8rem;background:#e8f0fe;border-radius:6px;display:inline-block;word-break:break-all}
table{border-collapse:collapse;width:100%%;margin-top:1rem;background:#fff}
th,td{border:1px solid #ddd;padding:.45rem .6rem;text-align:left;vertical-align:top}
th{background:#f0f0f0}.sha{font-size:.8rem;word-break:break-all}.warn{color:#a33}
</style></head><body>
<h1>%(title)s</h1>
<p class="muted">Auto-updating custom repository for PS5 Payload Manager. Rebuilt hourly by GitHub Actions. Last build: %(built)s.</p>
<p>Payload Manager catalog URL (Settings &rarr; Manage Sources &rarr; Add Source):</p>
<p><a class="url" href="payloads.json">%(catalog_url)s</a></p>
%(fail)s
<table><thead><tr><th>ID</th><th>Name</th><th>Version</th><th>File</th><th>Released</th><th>SHA-256</th><th>Source</th></tr></thead>
<tbody>
%(rows)s
</tbody></table>
</body></html>
""" % {
        "title": html.escape(catalog["name"]),
        "built": html.escape(built_at),
        "catalog_url": html.escape(catalog_url),
        "rows": "\n".join(rows),
        "fail": fail_html,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sources", default="sources.json")
    ap.add_argument("--site-dir", default="site")
    ap.add_argument("--pages-base-url", default=os.environ.get("PAGES_BASE_URL", ""),
                    help="e.g. https://<user>.github.io/<repo>")
    args = ap.parse_args()

    pages_base = args.pages_base_url.rstrip("/")
    if not pages_base:
        owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "TheHuskinator")
        repo = (os.environ.get("GITHUB_REPOSITORY", owner + "/ps5-1442-payloads").split("/")[-1])
        pages_base = "https://%s.github.io/%s" % (owner.lower(), repo)
    if not pages_base.startswith("https://"):
        sys.exit("--pages-base-url must be https://")

    with open(args.sources, encoding="utf-8") as f:
        cfg = json.load(f)
    srcs = cfg["sources"] if isinstance(cfg, dict) else cfg
    catalog_name = (cfg.get("catalog_name") if isinstance(cfg, dict) else None) or "PS5 14.42 Payloads"

    site = args.site_dir
    if os.path.isdir(os.path.join(site, "payloads")):
        shutil.rmtree(os.path.join(site, "payloads"))
    os.makedirs(site, exist_ok=True)
    # GitHub Pages: serve files as-is (no Jekyll processing).
    open(os.path.join(site, ".nojekyll"), "w").close()

    payloads, failures = [], []
    seen = set()
    for src in srcs:
        sid = src.get("id", "?")
        try:
            if sid in seen:
                raise RuntimeError("duplicate id")
            entry = build_entry(src, pages_base, site)
            seen.add(sid)
            payloads.append(entry)
        except Exception as e:
            failures.append(sid)
            warn("%s (%s): skipped: %s" % (sid, src.get("repo"), e))

    if not payloads:
        sys.exit("ERROR: no payloads could be built; not publishing.")

    catalog = {"name": catalog_name, "payloads": payloads}
    with open(os.path.join(site, "payloads.json"), "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=2, ensure_ascii=False)
        f.write("\n")
    built_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
        f.write(render_index(catalog, pages_base, built_at, failures))
    log("Built %d payload(s); %d skipped. Catalog: %s/payloads.json" % (len(payloads), len(failures), pages_base))


if __name__ == "__main__":
    main()
