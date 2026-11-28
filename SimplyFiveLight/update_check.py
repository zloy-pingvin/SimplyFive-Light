# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 zloy_pingvin
"""Optional version check against a small JSON on the product site.

The request runs on a worker thread that touches nothing but urllib and a
queue; a timer registered on the main thread polls the queue and runs the
callback there. bpy, bpy.app.timers included, is never called off the main
thread. Nothing here can block or fail a generation: every error path ends in
a silent None, and the add-on works exactly the same offline.

Two sources, tried in order. Preferred is a small document next to the site's
index, all fields optional except "version":

    {"version": "1.4.0",
     "url": "https://zloy-pingvin.github.io/SimplyFive-Light/index.html",
     "notes": "what changed"}

If it is not there the landing page itself is read, which already carries the
number in its "Current version" row. That keeps the check working with nothing
added to the site, at the cost of breaking silently if the page is redesigned -
hence the json first.
"""

import json
import queue
import re
import threading
import time
import urllib.parse
import urllib.request

import bpy

SITE = "https://zloy-pingvin.github.io/SimplyFive-Light/"
VERSION_URL = SITE + "version.json"
PAGE_URL = SITE + "index.html"
TIMEOUT = 5.0
CHECK_INTERVAL_DAYS = 1
POLL_INTERVAL = 0.5
# Longest the poll waits: two reads, each a connect plus a read under TIMEOUT.
# Past it the check gives up and the next one may start.
POLL_LIMIT = 4 * TIMEOUT + 5.0

_running = False
_poll = None

_VERSION_RE = re.compile(r'^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?')
# The landing page's "Current version" row: <span class="ver-now">... <b>v1.3.5</b>
_PAGE_RE = re.compile(r'ver-now.{0,300}?<b[^>]*>\s*v?(\d+\.\d+(?:\.\d+)?)\s*</b>',
                      re.S | re.I)


def parse_version(text):
    """(1, 4, 0) from "1.4.0", "v1.4" or "1.4.0-beta"; None if unparseable."""
    if not isinstance(text, str):
        return None
    m = _VERSION_RE.match(text)
    if not m:
        return None
    return tuple(int(g) if g else 0 for g in m.groups())


def is_site_url(url):
    """True only for an https link on SITE's host under SITE's path. Parsed,
    not prefix-matched: 'https://host@evil/...' and 'https://host.evil/...'
    both start like the site, and '..' can climb out of its folder."""
    site = urllib.parse.urlsplit(SITE)
    try:
        u = urllib.parse.urlsplit(url)
        # Parsed lazily: a malformed or out-of-range port raises only here.
        port = u.port
    except ValueError:
        return False
    # Decoded the way a browser reads it: '%2e%2e' and '\' climb out too.
    path = urllib.parse.unquote(u.path).replace("\\", "/")
    return (u.scheme == "https" and u.username is None and u.password is None
            and u.hostname == site.hostname and port is None
            and path.startswith(site.path)
            and ".." not in path.split("/"))


def is_newer(latest, current):
    a, b = parse_version(latest), tuple(current)
    return a is not None and a > b


def _read(url, limit):
    """Capped read: a mistyped or hijacked URL can point at anything."""
    req = urllib.request.Request(url, headers={"User-Agent": "SimplyFive"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
        return response.read(limit).decode("utf-8", "replace")


def _fetch(url, page_url):
    try:
        return json.loads(_read(url, 64 * 1024))
    except Exception as exc:
        first = exc
    if not page_url:
        raise first
    match = _PAGE_RE.search(_read(page_url, 512 * 1024))
    if not match:
        raise first
    return {"version": match.group(1), "url": page_url}


def _worker(url, page_url, inbox):
    """Off the main thread: urllib and the queue only."""
    try:
        data = _fetch(url, page_url)
    except Exception as exc:
        print(f"[LOD Generator] update check failed: {exc}")
        data = None
    inbox.put_nowait(data)


def start(url, callback, page_url=PAGE_URL):
    """Returns False if a check is already in flight. Main thread only: the
    poll timer is registered here, never from the worker."""
    global _running, _poll
    if _running:
        return False
    _running = True
    # One queue per check, so a worker that answers after its poll gave up
    # writes into nothing the next check reads.
    inbox = queue.Queue(maxsize=1)
    deadline = time.monotonic() + POLL_LIMIT

    def poll():
        global _running, _poll
        if _poll is not poll:
            return None                 # a cancelled worker from an earlier enable
        try:
            data = inbox.get_nowait()
        except queue.Empty:
            if time.monotonic() < deadline:
                return POLL_INTERVAL
            _running = False
            _poll = None
            return None
        _running = False
        _poll = None
        try:
            callback(data)
        except Exception as exc:
            print(f"[LOD Generator] update check callback failed: {exc}")
        return None

    # persistent, or a file load while the request is out removes it - and
    # _running is cleared nowhere else, so every later check is refused.
    _poll = poll
    try:
        threading.Thread(target=_worker, args=(url, page_url, inbox),
                         daemon=True).start()
        bpy.app.timers.register(poll, first_interval=POLL_INTERVAL, persistent=True)
    except Exception:
        cancel()
        raise
    return True


def cancel():
    """Drop the main-thread poll; a late worker only owns its abandoned inbox."""
    global _poll, _running
    poll, _poll = _poll, None
    _running = False
    if poll is not None and bpy.app.timers.is_registered(poll):
        bpy.app.timers.unregister(poll)
