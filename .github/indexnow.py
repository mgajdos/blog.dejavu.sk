#!/usr/bin/env python3
"""Tell IndexNow which pages a push to master changed, once Netlify has deployed them.

    python3 .github/indexnow.py <event> <before> <after> [--dry-run]

A push that changes posts sends each published post's URL, the home page, the posts list and the post's tag and
category pages. Drafts, future posts and expired posts (content/expired/) aren't published, so they're skipped; a
post deleted, made a draft or expired is sent so engines drop it. A push that changes layouts, the theme, the CSS or
the site configuration sends every page in the live sitemap, as do a manual run and a push whose before commit isn't
in the repository. Other changes, such as images, send nothing. --dry-run prints the URLs and neither waits nor sends.
"""
import json, re, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HOST = "blog.dejavu.sk"
ORIGIN = f"https://{HOST}"
INDEXNOW = "https://api.indexnow.org/IndexNow"
USER_AGENT = "indexnow-action"
WHOLE_SITE = ("layouts/", "themes/", "static/css/", "config.toml", "netlify.toml", ".gitmodules")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def fetch(url):
    """The status and body of a GET, or (0, error) when the request fails."""
    try:
        with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except HTTPError as error:
        return error.code, ""
    except OSError as error:
        return 0, str(error)


def sitemap_urls():
    status, body = fetch(f"{ORIGIN}/sitemap.xml")
    if status != 200:
        sys.exit(f"{ORIGIN}/sitemap.xml answered {status}")
    return [loc.replace("&amp;", "&") for loc in re.findall(r"<loc>\s*(.*?)\s*</loc>", body)]


def front_matter(text):
    """The YAML front matter's scalars and lists, with lowercase keys."""
    match = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    fields, key = {}, None
    for line in (match.group(1) if match else "").splitlines():
        item = re.match(r"\s+-\s*(.*)", line)
        if item and key:
            fields.setdefault(key, []).append(item.group(1).strip().strip("'\""))
        elif ":" in line and not line.startswith((" ", "\t")):
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if value.startswith("["):
                fields[key] = [part.strip().strip("'\"") for part in value.strip("[]").split(",") if part.strip()]
            elif value:
                fields[key] = value.strip("'\"")
    return fields


def published(fields):
    """Whether Hugo publishes the post: not a draft, not in the future, not expired."""
    now = datetime.now(timezone.utc)

    def moment(name):
        try:
            value = datetime.fromisoformat(fields[name].replace("Z", "+00:00"))
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            return None

    date, expiry = moment("date"), moment("expirydate")
    return (fields.get("draft", "false").lower() != "true" and fields.get("url", "").startswith("/")
            and (date is None or date <= now) and (expiry is None or expiry > now))


def changed(before, after):
    """None for the whole site, else the changed posts' URLs, their list pages and the live ones among the posts."""
    paths = git("diff", "--no-renames", "--name-only", before, after).stdout.split()
    if any(path.startswith(WHOLE_SITE) for path in paths):
        return None, [], []
    posts, lists, live = [], [], []
    for path in paths:
        if not (path.startswith("content/") and path.endswith(".md")):
            continue
        for commit in (before, after):
            shown = git("show", f"{commit}:{path}")
            fields = front_matter(shown.stdout) if shown.returncode == 0 else {}
            if not published(fields):
                continue
            url = ORIGIN + fields["url"]
            posts.append(url)
            if commit == after:
                live.append(url)
            lists += [f"{ORIGIN}/tags/{tag.lower().replace(' ', '-')}/" for tag in fields.get("tags", [])]
            lists += [f"{ORIGIN}/categories/{name.lower().replace(' ', '-')}/" for name in fields.get("categories", [])]
    posts = list(dict.fromkeys(posts))
    if posts:
        lists = [f"{ORIGIN}/", f"{ORIGIN}/posts/"] + lists
    return posts, list(dict.fromkeys(lists)), live


def wait_for_deploy(key, page, sleep_first):
    """Wait until the key file and, when given, the first changed post are served."""
    deadline = time.monotonic() + 600
    if sleep_first:
        time.sleep(180)
    while True:
        status, body = fetch(f"{ORIGIN}/{key}.txt")
        ready = status == 200 and body.strip() == key and (page is None or fetch(page)[0] == 200)
        if ready:
            return
        if time.monotonic() > deadline:
            sys.exit(f"The deploy isn’t live after 10 minutes: {ORIGIN}/{key}.txt or {page} isn’t served.")
        time.sleep(15)


def send(key, urls):
    payload = {"host": HOST, "key": key, "keyLocation": f"{ORIGIN}/{key}.txt", "urlList": urls}
    request = Request(INDEXNOW, data=json.dumps(payload).encode("utf-8"), method="POST",
                      headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=60) as response:
            status, body = response.status, response.read()
    except HTTPError as error:
        status, body = error.code, error.read()
    print(f"IndexNow answered {status}: {body.decode('utf-8', 'replace').strip()}")
    if status not in (200, 202):
        sys.exit(1)


def main():
    args = [arg for arg in sys.argv[1:] if arg != "--dry-run"]
    dry_run = "--dry-run" in sys.argv
    if len(args) != 3:
        sys.exit(__doc__)
    event, before, after = args
    keys = [path.stem for path in Path("static").glob("*.txt")
            if re.fullmatch(r"[0-9a-f]{8,128}", path.stem) and path.read_text().strip() == path.stem]
    if len(keys) != 1:
        sys.exit(f"Expected one IndexNow key file in static/, found {len(keys)}")
    key = keys[0]

    whole = event != "push" or set(before) == {"0"} or git("cat-file", "-e", f"{before}^{{commit}}").returncode
    posts, lists, live = (None, [], []) if whole else changed(before, after)
    if posts == []:
        print("The push changed no published pages; nothing to send.")
        return
    if not dry_run:
        wait_for_deploy(key, live[0] if live else None, sleep_first=event == "push")
    sitemap = sitemap_urls()
    if posts is None:
        print("Sending every page in the live sitemap.")
        urls = sitemap
    else:
        urls = posts + [url for url in lists if url in sitemap]
    print(f"{len(urls)} URLs:\n" + "\n".join(urls))
    if dry_run:
        print("Dry run: nothing sent.")
    elif urls:
        send(key, urls)


if __name__ == "__main__":
    main()
