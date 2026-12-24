"""The pages of the second brain, one Markdown file per subject.

The folder of a user can be opened in Obsidian: the title is the name of the file, [[Title]] is a link, and the source of a
part stands behind it in a comment (%% ... %%) that Obsidian hides. The files are the truth. They are read again when they
changed, so an edit in another program just works.

A page has parts, each under its own ## heading. A model writes one part at a time, so it cannot lose the rest of a page. What
the user wrote or changed, a model cannot replace. Every version before a change stays in .history.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
import unicodedata
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import urlsplit

from src.project_threads.store import find_secret

HOME, ENVIRONMENT, ABOUT, PROJECTS, FOUND = "Home network", "Environment", "About me", "Projects", "Found out"
TOPICS = (HOME, ENVIRONMENT, ABOUT, PROJECTS, FOUND)
# Local models and Claude read these by default, other cloud models only when the user opens a page for them.
PRIVATE_TOPICS = (HOME, ABOUT)
# Who reads, and who may read a page.
LOCAL, CLAUDE, CLOUD, ALL = "local", "claude", "cloud", "all"
READERS = (LOCAL, CLAUDE, ALL)
_REACH = {LOCAL: 0, CLAUDE: 1, CLOUD: 2, ALL: 2}
BY_USER = "user"

MAX_TITLE = 80
MAX_SUMMARY = 200
MAX_PART = 4_000
MAX_PARTS = 40
MAX_PAGES = 1_000
_MAX_FILE = 400_000
_KEEP_VERSIONS = 40
_HISTORY = ".history"

_MARK = re.compile(r"\n*^%% odysseus (\{.*\}) %%[ \t]*$", re.M)
_ANY_MARK = re.compile(r"%%\s*odysseus.*?(?:%%|$)", re.I | re.M)
_FENCE = re.compile(r"^\s*(```|~~~)")
_LINK = re.compile(r"\[\[([^\[\]|#\n]+)(?:#[^\[\]|\n]*)?(?:\|[^\[\]\n]*)?\]\]")
_NOT_IN_NAME = re.compile(r"[\\/:*?\"<>|#^\[\]%\x00-\x1f]")
_WORD = re.compile(r"[a-z0-9]+")
_HOME_ADDRESS = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b|\b[\w-]+\.(?:local|lan|home\.arpa)\b", re.I)
_PASSWORD = re.compile(r"(?i)\b(?:password|passwd|wachtwoord|passphrase|pincode|pin|secret|token|api[ _-]?key|sleutel)\b[\"'`*]*\s*"
                       r"(?::|=|\bis\b|\bwas\b)\s*[\"'`*]*((?=\S*\d)[^\s\"'`*,;]{4,})")
_STOP = frozenset(
    "de het een en of van voor in op aan met te is zijn was er dat die dit deze ik je jij mijn jouw ons onze wij we ze hij wat hoe waar "
    "wanneer wie welke niet geen wel ook nog al dan als maar om uit bij naar door over tot kan kun kunt moet wil heb heeft hebben had "
    "meer sinds zelf iets niets alles "
    "wordt worden doe doen gaat eens even graag nu weer the an and or for on at with to are were be been it its this that these those "
    "you your my our we they he she what how where when who which not no do does did can could should would will has have had from by "
    "about as if then but so into please".split())


class BrainError(ValueError):
    """Says to the user or the model what is wrong."""


@dataclass
class Part:
    heading: str
    text: str
    source: dict = field(default_factory=dict)

    @property
    def by_user(self) -> bool:
        """Also when the user changed the text of a model in another program."""
        return self.source.get("by", BY_USER) == BY_USER or self.source.get("sum") != _sum(self.text)

    @property
    def old(self) -> bool:
        return bool(self.source.get("old"))


@dataclass
class Page:
    title: str
    topic: str
    summary: str
    parts: list[Part]
    front: list[str]  # lines at the top that are not ours, such as tags of Obsidian
    readers: str  # one of READERS, '' when nobody chose, so not limited
    updated: float
    version: str

    def open_to(self, reader: str) -> bool:
        return _REACH[reader] <= _REACH[self.readers or ALL]

    @property
    def links(self) -> list[str]:
        return list(dict.fromkeys(match.strip() for part in self.parts for match in _LINK.findall(part.text)))


def _sum(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:12]


def _plain(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(char))


def words(text: str) -> list[str]:
    return [word for word in _WORD.findall(_plain(text)) if len(word) > 1 and word not in _STOP]


def key(title: str) -> str:
    """Unraid server, unraid-server and Unraid Server are the same page."""
    plain = _plain(title)
    return "".join(_WORD.findall(plain)) or plain.strip()


def clean_title(title: object) -> str:
    text = " ".join(_NOT_IN_NAME.sub(" ", title).split()).strip(". ") if isinstance(title, str) else ""
    if not text:
        raise BrainError("A page needs a title")
    if len(text) > MAX_TITLE or len(text.encode()) > 200:
        raise BrainError(f"A title can have {MAX_TITLE} characters at most")
    return text


def _one_line(text: object, most: int) -> str:
    return " ".join(text.split())[:most] if isinstance(text, str) else ""


def _refuse_secrets(text: str, known: Iterable[str]) -> None:
    if find_secret(text, known) or _PASSWORD.search(text):
        raise BrainError("Passwords and keys do not belong in the second brain. Write down where it is kept instead.")


def _parts(body: str) -> list[Part]:
    parts, lines, heading, fence = [], [], "", ""

    def close() -> None:
        text, source = "\n".join(lines), {}
        mark = None
        for mark in _MARK.finditer(text):
            pass
        if mark:
            try:
                source = json.loads(mark.group(1))
            except ValueError:
                source = {}
            text = text[:mark.start()] + text[mark.end():]
        text = text.strip("\n").rstrip()
        if heading or text:
            parts.append(Part(heading, text, source if isinstance(source, dict) else {}))

    for line in body.split("\n"):
        mark = _FENCE.match(line)
        if mark:
            fence = "" if fence == mark.group(1) else fence or mark.group(1)
        if line.startswith("## ") and not fence:
            close()
            lines, heading = [], line[3:].strip()
        else:
            lines.append(line)
    close()
    return parts


def _read(title: str, text: str, updated: float) -> Page:
    text = text.replace("\r\n", "\n").removeprefix("\ufeff")
    fields, front, body = {}, [], text
    if text.startswith("---\n"):
        head, end, rest = text[4:].partition("\n---\n")
        if end:
            body = rest
            for line in head.split("\n"):
                name, colon, value = line.partition(":")
                if colon and name in ("topic", "summary", "readers"):
                    value = value.strip()
                    if value.startswith('"'):
                        try:
                            value = json.loads(value)
                        except ValueError:
                            value = value.strip('"')
                    fields[name] = str(value)
                else:
                    front.append(line)
    body = re.sub(r"\A\s*# [^\n]*\n?", "", body)
    readers = fields.get("readers", "").lower()
    # A word that is not known, such as a typing error in another program, closes the page.
    readers = readers if readers in READERS or not readers else LOCAL
    return Page(title, fields.get("topic") or FOUND, fields.get("summary", ""), _parts(body), front,
                readers, updated, hashlib.sha256(text.encode()).hexdigest()[:16])


def _write(page: Page) -> str:
    quoted = lambda value: json.dumps(value, ensure_ascii=False)
    lines = ["---", f"topic: {quoted(page.topic)}", f"summary: {quoted(page.summary)}"]
    if page.readers:
        lines.append(f"readers: {page.readers}")
    lines += [*page.front, "---", f"# {page.title}", ""]
    for part in page.parts:
        lines += [f"## {part.heading}"] if part.heading else []
        lines += [part.text, ""]
        if part.source:
            lines += [f"%% odysseus {json.dumps(part.source, ensure_ascii=False)} %%", ""]
    return "\n".join(lines).rstrip() + "\n"


class Brain:
    """The pages of one user."""

    def __init__(self, folder: str) -> None:
        self.folder = folder
        self._lock = threading.RLock()
        self._known: dict[str, tuple[tuple[int, int], Page]] = {}
        self.saved: deque[dict] = deque(maxlen=50)  # what models saved since the start, for a notice on the screen

    # Reading

    def _path(self, title: str) -> str:
        return os.path.join(self.folder, f"{title}.md")

    def pages(self) -> list[Page]:
        """All pages. A link to another place on this computer is left out."""
        with self._lock:
            found: dict[str, tuple[tuple[int, int], Page]] = {}
            try:
                entries = sorted(os.scandir(self.folder), key=lambda entry: entry.name.casefold())
            except FileNotFoundError:
                entries = []
            for entry in entries:
                if not entry.name.endswith(".md") or entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
                if stat.st_size > _MAX_FILE:
                    continue
                stamp = (stat.st_mtime_ns, stat.st_size)
                known = self._known.get(entry.name)
                if known is None or known[0] != stamp:
                    try:
                        with open(entry.path, encoding="utf-8", errors="replace") as file:
                            known = (stamp, _read(entry.name[:-3], file.read(), stat.st_mtime))
                    except OSError:
                        continue
                found[entry.name] = known
            self._known = found
            return [page for _, page in found.values()]

    def find(self, title: object) -> Optional[Page]:
        if not isinstance(title, str):
            return None
        pages, wanted = self.pages(), title.strip()
        return next((page for page in pages if page.title == wanted), None) or \
            next((page for page in pages if key(page.title) == key(wanted)), None)

    def get(self, title: object) -> Page:
        page = self.find(title)
        if page is None:
            raise BrainError("This page does not exist")
        return page

    def linked(self, page: Page, pages: Optional[list[Page]] = None) -> list[Page]:
        """The pages that this one links to and those that link to it."""
        pages = self.pages() if pages is None else pages
        out, own = {key(link) for link in page.links}, key(page.title)
        return [other for other in pages if key(other.title) != own
                and (key(other.title) in out or own in {key(link) for link in other.links})]

    def search(self, text: str, reader: str = LOCAL, limit: int = 6) -> tuple[list[tuple[Page, list[Part], float]], int]:
        """The best pages with their best parts, and how many matching pages this reader may not see."""
        wanted = list(dict.fromkeys(words(text)))
        pages = self.pages()
        if not wanted or not pages:
            return [], 0
        parts = [(page, part, Counter(words(f"{part.heading} {part.heading} {part.text}"))) for page in pages for part in page.parts]
        heads = {id(page): Counter(words(f"{page.title} {page.title} {page.title} {page.summary}")) for page in pages}
        own_words = {id(page): set(heads[id(page)]) for page in pages}
        for page, _, count in parts:
            own_words[id(page)].update(count)
        lengths = [sum(count.values()) for _, _, count in parts] or [1]
        average = max(sum(lengths) / len(lengths), 1)

        def hits(word: str, count: Counter) -> float:
            # Dutch glues words together, so "container" also finds "containerlog".
            return max((amount if other == word else amount * 0.6 for other, amount in count.items()
                        if other == word or min(len(word), len(other)) >= 4 and (other.startswith(word) or word.startswith(other))), default=0)

        weight = {}
        for word in wanted:
            seen = sum(1 for known in own_words.values() if hits(word, Counter(known)))
            weight[word] = math.log(1 + (len(pages) - seen + 0.5) / (seen + 0.5)) if seen else 0.0

        def score(count: Counter, length: float) -> float:
            total = 0.0
            for word in wanted:
                amount = hits(word, count) if weight[word] else 0
                total += weight[word] * amount * 2.2 / (amount + 1.2 * (0.4 + 0.6 * length / average)) if amount else 0
            return total

        by_page: dict[int, list[tuple[float, Part]]] = {}
        for (page, part, count), length in zip(parts, lengths):
            value = score(count, length) * (0.3 if part.old else 1)
            if value:
                by_page.setdefault(id(page), []).append((value, part))
        found = []
        for page in pages:
            best = sorted(by_page.get(id(page), []), key=lambda item: -item[0])
            total = 1.5 * score(heads[id(page)], average) + sum(value for value, _ in best[:2])
            if total:
                found.append((page, [part for _, part in best[:3]], total))
        found.sort(key=lambda item: -item[2])
        hidden = [item for item in found if not item[0].open_to(reader)]
        return [item for item in found if item not in hidden][:limit], len(hidden)

    def recall(self, text: str, reader: str = LOCAL, limit: int = 3) -> tuple[list[tuple[Page, list[Part]]], int]:
        """Pages that fit a message so well that they are worth giving without being asked for."""
        wanted = set(words(text[:4_000]))
        if not wanted:
            return [], 0

        def fits(page: Page, parts: list[Part]) -> bool:
            title = set(words(page.title))
            if title & wanted:
                return True
            seen = set(words(" ".join([page.summary, *(f"{part.heading} {part.text}" for part in parts)])))
            return len(wanted & seen) >= max(min(2, len(wanted) - 1), 1, math.ceil(len(wanted) * 0.4))

        found, hidden = self.search(text[:4_000], reader, limit)
        best = found[0][2] if found else 0
        result = [(page, parts) for page, parts, value in found if value >= best * 0.4 and fits(page, parts)]
        if hidden:
            hidden = sum(1 for page, parts, _ in self.search(text[:4_000], limit=limit)[0] if not page.open_to(reader) and fits(page, parts))
        return result, hidden

    # Writing

    def _keep(self, title: str) -> str:
        """Put the page as it is now in the history. Returns the name of that version, '' when the page is new."""
        path = self._path(title)
        if not os.path.exists(path):
            return ""
        folder = os.path.join(self.folder, _HISTORY, title)
        os.makedirs(folder, exist_ok=True)
        name = f"{time.time_ns()}"
        shutil.copyfile(path, os.path.join(folder, f"{name}.md"))
        for old in sorted(os.listdir(folder))[:-_KEEP_VERSIONS]:
            os.remove(os.path.join(folder, old))
        return name

    def _store(self, page: Page) -> Page:
        os.makedirs(self.folder, exist_ok=True)
        path = self._path(page.title)
        text = _write(page)
        if len(text.encode()) > _MAX_FILE:
            raise BrainError("This page is too large. Split it over two pages.")
        with open(f"{path}.tmp", "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        os.replace(f"{path}.tmp", path)
        self._known.pop(f"{page.title}.md", None)
        return self.get(page.title)

    def save_part(self, title: object, heading: object, text: object, source: dict, *, topic: object = "", summary: object = "",
                  old: bool = False, new_page: bool = False, reader: str = LOCAL, known_secrets: Iterable[str] = ()) -> dict:
        """What a model writes: one part of a page. Returns what changed, with what is needed to undo it."""
        title, heading = clean_title(title), _one_line(heading, MAX_TITLE).lstrip("# ")
        text = _ANY_MARK.sub("", text).replace("\r\n", "\n").strip() if isinstance(text, str) else ""
        text = "\n".join(f"#{line}" if line.startswith("## ") else line for line in text.split("\n"))
        summary = _one_line(summary, MAX_SUMMARY)
        if old and heading and not text:
            there = self.find(title)
            same = next((part for part in there.parts if key(part.heading) == key(heading)), None) if there else None
            text = same.text if same else ""
        if not heading or not text:
            raise BrainError("A part needs a heading and a text")
        if len(text) > MAX_PART:
            raise BrainError(f"A part can have {MAX_PART} characters at most. Keep what matters, or split it.")
        _refuse_secrets("\n".join((title, heading, summary, text)), known_secrets)
        with self._lock:
            pages, page = self.pages(), self.find(title)
            if page is None:
                if len(pages) >= MAX_PAGES:
                    raise BrainError(f"The second brain is full with {MAX_PAGES} pages")
                own = set(words(title))
                near = [other.title for other in pages if (theirs := set(words(other.title))) and own and (own <= theirs or theirs <= own)
                        and other.open_to(reader)]
                if near and not new_page:
                    raise BrainError(f"There is a page about this already: {', '.join(near[:5])}. Add to that one, or use new_page=true when "
                                     "this is really another subject.")
                topic = next((name for name in TOPICS if isinstance(topic, str) and name.casefold() == topic.strip().casefold()), FOUND)
                page = Page(title, topic, summary, [], [], CLAUDE if topic in PRIVATE_TOPICS else "", 0, "")
            else:
                page = _copy(page)
            place = next((index for index, part in enumerate(page.parts) if key(part.heading) == key(heading) and part.heading), None)
            if place is not None:
                there = page.parts[place]
                if not page.open_to(reader):
                    raise BrainError("This part exists and this model may not change it. Use another heading for something new.")
                if there.by_user:
                    raise BrainError("The user wrote this part, so only the user can change it. Add a part with another heading, "
                                     "and tell the user what is different.")
            elif len(page.parts) >= MAX_PARTS:
                raise BrainError(f"This page is full with {MAX_PARTS} parts. Replace an old one or start a page for a narrower subject.")
            # The topic is a guess of the model, an address is not.
            if not page.readers and _HOME_ADDRESS.search(text):
                page.readers = CLAUDE
            part = Part(heading, text, {**source, "date": time.strftime("%Y-%m-%d"), "sum": _sum(text), **({"old": True} if old else {})})
            if place is None:
                page.parts.append(part)
            else:
                part.heading = page.parts[place].heading
                page.parts[place] = part
            if summary and (page.open_to(reader) or not page.version):
                page.summary = summary
            before = self._keep(page.title)
            saved = self._store(page)
            result = {"page": saved.title, "part": part.heading, "new_page": not before, "replaced": place is not None, "before": before,
                      "after": saved.version}
            self.saved.append({**result, "at": time.time(), "chat": bool(source.get("session"))})
            return result

    def undo(self, title: str, before: str, after: str) -> None:
        """Take one change back, as long as nothing changed after it."""
        with self._lock:
            page = self.get(title)
            if page.version != after:
                raise BrainError("This page changed after that. Look at its history instead.")
            if before:
                self.restore(page.title, before)
            else:
                self.delete(page.title)

    def edit(self, title: str, version: str, *, text: str, new_title: str = "", topic: str = "", summary: str = "",
             known_secrets: Iterable[str] = ()) -> Page:
        """What the user writes on the screen: the whole page. Parts that stay the same keep their source."""
        with self._lock:
            page = _copy(self.get(title))
            if version != page.version:
                raise BrainError("This page changed while you were writing. Copy your text and open the page again.")
            new_title = clean_title(new_title or page.title)
            other = self.find(new_title)
            if other and other.title != page.title:
                raise BrainError("There is a page with this title already")
            _refuse_secrets("\n".join((new_title, summary, text)), known_secrets)
            known = {(part.heading, _sum(part.text)): part.source for part in page.parts}
            parts = _parts(_ANY_MARK.sub("", text.replace("\r\n", "\n")))
            page.parts = [Part(part.heading, part.text, known.get((part.heading, _sum(part.text)))
                               or {"by": BY_USER, "date": time.strftime("%Y-%m-%d")}) for part in parts]
            page.topic, page.summary = _one_line(topic, 40) or page.topic, _one_line(summary, MAX_SUMMARY)
            if not page.readers and page.topic in PRIVATE_TOPICS:
                page.readers = CLAUDE
            self._keep(page.title)
            old_title, page.title = page.title, new_title
            if new_title != old_title:
                os.replace(self._path(old_title), self._path(new_title))
                history = os.path.join(self.folder, _HISTORY)
                target = os.path.join(history, new_title)
                if os.path.isdir(os.path.join(history, old_title)) and not os.path.exists(target):
                    os.replace(os.path.join(history, old_title), target)
            saved = self._store(page)
            if new_title != old_title:
                self._rename_links(old_title, new_title)
                saved = self.get(new_title)
            return saved

    def _rename_links(self, old: str, new: str) -> None:
        for page in self.pages():
            if key(old) not in {key(link) for link in page.links}:
                continue
            page = _copy(page)
            for part in page.parts:
                own = not part.by_user
                part.text = _LINK.sub(lambda match: match.group().replace(match.group(1), new, 1)
                                      if key(match.group(1)) == key(old) else match.group(), part.text)
                if own:
                    part.source["sum"] = _sum(part.text)
            self._store(page)

    def create(self, title: str, topic: str = "", text: str = "", summary: str = "", known_secrets: Iterable[str] = ()) -> Page:
        """A new page of the user."""
        with self._lock:
            title = clean_title(title)
            if self.find(title):
                raise BrainError("There is a page with this title already")
            _refuse_secrets("\n".join((title, summary, text)), known_secrets)
            topic = _one_line(topic, 40) or FOUND
            source = {"by": BY_USER, "date": time.strftime("%Y-%m-%d")}
            parts = [Part(part.heading, part.text, dict(source)) for part in _parts(_ANY_MARK.sub("", text.replace("\r\n", "\n")))]
            return self._store(Page(title, topic, _one_line(summary, MAX_SUMMARY), parts, [], CLAUDE if topic in PRIVATE_TOPICS else "", 0, ""))

    def limit(self, title: str, readers: str) -> Page:
        with self._lock:
            page = _copy(self.get(title))
            if readers not in READERS:
                raise BrainError("Choose who may read this page")
            page.readers = readers
            return self._store(page)

    def delete(self, title: str) -> str:
        """The page goes to the history, so it can come back."""
        with self._lock:
            page = self.get(title)
            kept = self._keep(page.title)
            os.remove(self._path(page.title))
            return kept

    # History

    def versions(self, title: str) -> list[dict]:
        folder = os.path.join(self.folder, _HISTORY, clean_title(title))
        names = sorted((name[:-3] for name in os.listdir(folder) if name[:-3].isdigit()), reverse=True) if os.path.isdir(folder) else []
        return [{"id": name, "at": int(name) / 1e9} for name in names]

    def version(self, title: str, name: str) -> Page:
        path = os.path.join(self.folder, _HISTORY, clean_title(title), f"{name}.md")
        if not name.isdigit() or not os.path.isfile(path):
            raise BrainError("This version does not exist any more")
        with open(path, encoding="utf-8", errors="replace") as file:
            return _read(clean_title(title), file.read(), int(name) / 1e9)

    def restore(self, title: str, name: str) -> Page:
        with self._lock:
            page = self.version(title, name)
            now = self.find(title)
            if now:
                page.readers = now.readers  # an old version never opens a page for more models
                self._keep(now.title)
            return self._store(page)

    def deleted(self) -> list[str]:
        folder = os.path.join(self.folder, _HISTORY)
        there = {page.title for page in self.pages()}
        return sorted(name for name in (os.listdir(folder) if os.path.isdir(folder) else []) if name not in there and self.versions(name))


def reader_of(url: str, is_local: bool) -> str:
    """Claude is only Claude when Anthropic itself runs it, not through another company."""
    from src.claude_code.client import is_claude_subscription

    if is_local:
        return LOCAL
    return CLAUDE if is_claude_subscription(url) or (urlsplit(url or "").hostname or "") == "api.anthropic.com" else CLOUD


def _copy(page: Page) -> Page:
    return Page(page.title, page.topic, page.summary, [Part(part.heading, part.text, dict(part.source)) for part in page.parts],
                list(page.front), page.readers, page.updated, page.version)


_BRAINS: dict[str, Brain] = {}
_OPENING = threading.Lock()


def brain_of(owner: str, folder: str = "") -> Brain:
    """The second brain of this user. Without a login there is one, named default."""
    from src.constants import DATA_DIR

    owner = (owner or "").strip()
    name = re.sub(r"[^\w.-]", "_", owner).strip(".") or "default"
    if name != owner and owner:
        name += "-" + hashlib.sha256(owner.encode()).hexdigest()[:8]
    path = os.path.join(folder or os.path.join(DATA_DIR, "second_brain"), name)
    with _OPENING:
        return _BRAINS.setdefault(path, Brain(path))
