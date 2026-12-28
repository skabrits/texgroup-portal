"""Public document reader, deployed without portal credentials or application networks."""
from collections import OrderedDict
from contextlib import closing
import http.client
from html.parser import HTMLParser
import os
import re
import socket
import ssl
import threading
import time
from urllib.parse import quote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from fastapi import FastAPI, Response
from .egress import PORT, public_address, public_name
from .web_search import wait_seconds

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
AGENT = "TeXgroupReader"
ROBOTS = OrderedDict()
PAUSED = OrderedDict()
LOCK = threading.Lock()
MAX_PAGE = 3 * 1024**2


class Rejected(ValueError):
    pass


class VisibleText(HTMLParser):
    skip = {"script", "style", "template", "noscript", "nav", "aside", "footer", "svg", "iframe", "form", "canvas"}
    block = {"p", "li", "article", "section", "div", "tr", "br", "h1", "h2", "h3", "h4", "pre"}

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.skip or tag not in {"br","img","input","link","meta","hr","source"} and any(
            k == "hidden" or k == "aria-hidden" and v == "true" for k,v in attrs
        ):
            self.hidden.append(tag)
        if tag in self.block and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if tag in self.block and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self):
        lines = (" ".join(line.split()) for line in " ".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


def destination(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\x00-\x20\\\x7f]", url):
        raise Rejected
    parts = urlsplit(url)
    https = parts.scheme == "https"
    port = 443 if https else 80
    host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    if (parts.scheme not in {"http", "https"} or parts.username is not None or parts.port not in (None, port)
            or not public_name(host)):
        raise Rejected
    path = quote(parts.path or "/", safe="/!$&'()*+,;=:@%~-")
    if parts.query:
        path += "?" + quote(parts.query, safe="/?!$&'()*+,;=:@%~-")
    return host, port, path


def open_connection(host, port):
    if os.getenv("PORTAL_READER_EGRESS") == "1":
        # The relay validates and pins the address on every tunnel. HTTPSConnection
        # uses the tunnel hostname for SNI, certificate verification and Host.
        cls = http.client.HTTPSConnection if port == 443 else http.client.HTTPConnection
        connection = cls("search-egress", PORT, timeout=10)
        connection.set_tunnel(host, port)
        try:
            connection.connect()
            connection.sock.settimeout(4)
            return connection
        except BaseException:
            connection.close()
            raise
    answers = socket.getaddrinfo(host + ".", port, type=socket.SOCK_STREAM)
    try:
        address = public_address(answers)
    except ValueError:
        raise Rejected from None
    connection = http.client.HTTPConnection(host, port, timeout=4)
    connection.sock = socket.create_connection((str(address), port), timeout=4)
    if port == 443:
        connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname=host)
    return connection


def fetch(url, bots=False):
    host, port, path = destination(url)
    with closing(open_connection(host, port)) as connection:
        connection.request("GET", path, headers={"Host": host, "User-Agent": AGENT + "/1.0",
                           "Accept": "text/html,text/plain,application/pdf", "Accept-Encoding": "identity"})
        with closing(connection.getresponse()) as response:
            if response.status in {429, 403, 503}:
                wait = response.getheader("Retry-After", "")
                pause(host, wait_seconds(wait, 3600))
                raise Rejected
            if bots and response.status in {404,410}:
                return "text/plain", ""
            if not bots and response.status in {301,302,303,307,308}:
                location = response.getheader("Location")
                if not location:
                    raise Rejected
                return "redirect", urljoin(url, location)
            mime = response.headers.get_content_type()
            accepted = {"text/html","text/plain","application/xhtml+xml","application/pdf"}
            if response.status != 200 or mime not in accepted or response.getheader("Content-Encoding","identity") != "identity":
                raise Rejected
            limit = 512000 if bots else MAX_PAGE
            if int(response.getheader("Content-Length", "0")) > limit:
                raise Rejected
            deadline = time.monotonic() + 6
            buf = bytearray()
            while time.monotonic() < deadline:
                chunk = response.read1(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > limit:
                    raise Rejected
            else:
                raise Rejected
            if not bots and mime == "application/pdf" and buf.startswith(b"%PDF-"):
                return mime, bytes(buf)
            if mime == "application/pdf":
                raise Rejected
            charset = (response.headers.get_content_charset() or "utf-8").lower()
            if charset not in {"utf-8","utf8","iso-8859-1","windows-1251","cp1251","windows-1252","ascii"}:
                raise Rejected
            return mime, buf.decode(charset, "replace")


def pause(host, delay):
    PAUSED[host] = max(PAUSED.get(host, 0), time.monotonic() + delay)
    PAUSED.move_to_end(host)
    while len(PAUSED) > 2048:
        PAUSED.popitem(last=False)


def permitted(url):
    host, port, _ = destination(url)
    origin = ("https://" if port == 443 else "http://") + host
    if PAUSED.get(host, 0) > time.monotonic():
        raise Rejected
    fetched_rules = origin not in ROBOTS or ROBOTS[origin][0] < time.monotonic()
    if fetched_rules:
        pause(host, 2)
        robots_url = origin + "/robots.txt"
        mime, rules = fetch(robots_url, True)
        if mime != "text/plain":
            raise Rejected
        policy = RobotFileParser(robots_url)
        policy.parse(rules.splitlines())
        ROBOTS[origin] = (time.monotonic() + 1800, policy)
        ROBOTS.move_to_end(origin)
        while len(ROBOTS) > 128:
            ROBOTS.popitem(last=False)
    policy = ROBOTS[origin][1]
    if not policy.can_fetch(AGENT, url):
        raise Rejected
    rate = policy.request_rate(AGENT)
    delay = max(2, policy.crawl_delay(AGENT) or 0, rate.seconds / max(1,rate.requests) if rate else 0)
    if fetched_rules:
        # robots.txt was itself a request to this host. Do not immediately send another.
        pause(host, delay)
        if delay > 3:
            raise Rejected
        time.sleep(delay)
    pause(host, delay)


def read_page(url):
    for _ in range(4):
        permitted(url)
        mime, content = fetch(url)
        if mime != "redirect":
            if mime == "application/pdf":
                return Response(content, media_type=mime)
            if mime != "text/plain":
                parser = VisibleText()
                parser.feed(content)
                parser.close()
                content = parser.text()
            if not content.strip():
                raise Rejected
            return {"text":content[:350000], "cut":len(content)>350000, "url":url}
        # A redirect still needs a fresh DNS and robots check, including within a site.
        if destination(url)[0] == destination(content)[0]:
            delay = PAUSED.get(destination(url)[0],0) - time.monotonic()
            if delay > 3:
                raise Rejected
            if delay > 0:
                time.sleep(delay)
        url = content
    raise Rejected


@app.get("/healthz")
def health():
    return {"ok":True}


@app.post("/read")
def read(data: dict):
    if not LOCK.acquire(blocking=False):
        return Response(status_code=429)
    try:
        return read_page(data.get("url"))
    except (ValueError, OSError, http.client.HTTPException, UnicodeError, RecursionError, AssertionError):
        return Response(status_code=422)
    finally:
        LOCK.release()
