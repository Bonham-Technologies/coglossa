"""ICU plural and select messages in the literals check (CGL-211). Pure functions; no I/O.

A string that is, as a whole, an ICU MessageFormat message with at least one ``plural``,
``select`` or ``selectordinal`` argument ("{count, plural, one {# item} other {# items}}") has
its structure compared with the translation's: only the text inside the choices may be
translated. What is compared, at each level of the message:

- **Arguments**: each argument with a type (``{count, plural, …}``, ``{n, number}``) must be in
  the translation under the same name, with the same type keyword, the same style and the same
  ``offset:``. An argument with no type (``{name}``) is a placeholder, left to the placeholder
  check so that it is not reported twice.
- **Choices**: every choice keyword of the original (``one``, ``other``, ``=0``, ``female``)
  must be in the translation, except that in a ``plural`` or ``selectordinal`` the plural forms
  (``zero``, ``one``, ``two``, ``few``, ``many``) follow the translation's language: it may add
  the ones its language needs and leave out the ones it doesn't use (Japanese has only
  ``other``), as long as it keeps ``other``; it may also add exact values (``=0``). Any other
  keyword only in the translation is taken for a translated one when a keyword of the original
  is missing. The text of each choice is compared the same way, one level down.
- **#**: a choice of a ``plural`` or ``selectordinal`` that shows the number with ``#`` must
  still show it, unless the choice is for an exact value (``=1 {# item}`` may become
  ``=1 {one item}``).

The original must parse strictly: balanced braces, known types (``plural``, ``select``,
``selectordinal``, ``number``, ``date``, ``time``, ``spellout``, ``ordinal``, ``duration``),
an ``other`` choice in every plural or select, no keyword twice. Apostrophes follow ICU: ``''``
is one apostrophe, a single one quotes only when a brace (or ``#`` inside a plural) follows it,
so "l'élément" is plain text. Anything else is not such a message and this check says nothing
about it. A translation that no longer parses (a lost brace, a quote that swallows one) is
reported as such."""

import re
from dataclasses import dataclass, field

PLURALS = frozenset({"plural", "selectordinal"})
CHOICES = PLURALS | {"select"}
SIMPLE = frozenset({"number", "date", "time", "spellout", "ordinal", "duration"})
# The CLDR plural categories other than `other`, which a translation may add for its language
_CATEGORIES = frozenset({"zero", "one", "two", "few", "many"})
_MAX_DEPTH = 32
_WS = re.compile(r"\s*")
_NAME = re.compile(r"\w+")
_OFFSET = re.compile(r"offset\s*:\s*(\d+)\s*")
_EXACT = re.compile(r"=-?\d+(?:\.\d+)?")
_OPTIONS_AHEAD = re.compile(r"(?:offset\s*:\s*\d+\s*)?(?:=-?\d+(?:\.\d+)?|\w+)\s*\{")
BROKEN = "braces or quotes that no longer match"


class _Invalid(Exception):
    pass


@dataclass
class _Arg:
    name: str
    type: str | None = None
    style: str = ""
    offset: int | None = None
    options: dict[str, list[object]] = field(default_factory=dict)
    spans: dict[str, tuple[int, int]] = field(default_factory=dict)  # each choice's braces

    def head(self) -> str:
        """The argument without its choices: "{count, plural, …}", "{n, number}"."""
        if self.options:
            offset = f"offset:{self.offset} " if self.offset is not None else ""
            return f"{{{self.name}, {self.type}, {offset}…}}"
        style = f", {self.style}" if self.style else ""
        return f"{{{self.name}, {self.type}{style}}}"

    def choice(self, key: str) -> str:
        """One choice of the argument: "{count, plural, one {…}}"."""
        return f"{{{self.name}, {self.type}, {key} {{…}}}}"


class _Pound:
    pass


POUND = _Pound()


class _Parser:
    def __init__(self, text: str, strict: bool) -> None:
        self.t = text
        self.i = 0
        self.strict = strict
        self.braces: list[int] = []  # where the braces around a choice's text are

    def _ws(self) -> None:
        self.i = _WS.match(self.t, self.i).end()

    def _expect(self, char: str) -> None:
        if self.i >= len(self.t) or self.t[self.i] != char:
            raise _Invalid
        self.i += 1

    def _match(self, pattern: re.Pattern[str]) -> re.Match[str]:
        m = pattern.match(self.t, self.i)
        if m is None:
            raise _Invalid
        self.i = m.end()
        return m

    def message(self, context: str | None, depth: int) -> list[object]:
        """The parts of a message up to the `}` that closes it (or the end, at depth 0)."""
        if depth > _MAX_DEPTH:
            raise _Invalid
        parts: list[object] = []
        t = self.t
        while self.i < len(t):
            c = t[self.i]
            if c == "{":
                parts.append(self.argument(depth))
            elif c == "}":
                if depth == 0:
                    raise _Invalid
                return parts
            elif c == "#" and context in PLURALS:
                parts.append(POUND)
                self.i += 1
            elif c == "'":
                self._quote(context)
            else:
                self.i += 1
        if depth > 0:
            raise _Invalid
        return parts

    def _quote(self, context: str | None) -> None:
        """Skip an apostrophe and, when it opens one, a quoted run of text."""
        t, i = self.t, self.i
        nxt = t[i + 1] if i + 1 < len(t) else ""
        if nxt == "'":
            self.i = i + 2
            return
        if nxt not in ("{", "}") and not (nxt == "#" and context in PLURALS):
            self.i = i + 1
            return
        i += 1
        while i < len(t):  # a quote with no end runs to the end of the message
            if t[i] == "'":
                if i + 1 < len(t) and t[i + 1] == "'":
                    i += 2
                    continue
                i += 1
                break
            i += 1
        self.i = i

    def argument(self, depth: int) -> _Arg:
        self._expect("{")
        self._ws()
        arg = _Arg(self._match(_NAME).group())
        self._ws()
        if self.i < len(self.t) and self.t[self.i] == "}":
            self.i += 1
            return arg
        self._expect(",")
        self._ws()
        arg.type = self._match(_NAME).group()
        self._ws()
        if self.i < len(self.t) and self.t[self.i] == "}":
            if arg.type in CHOICES:
                raise _Invalid
            self.i += 1
            return arg
        self._expect(",")
        self._ws()
        if arg.type in CHOICES or (
            not self.strict
            and arg.type not in SIMPLE
            and _OPTIONS_AHEAD.match(self.t, self.i) is not None
        ):
            self._options(arg, depth)
        elif self.strict and arg.type not in SIMPLE:
            raise _Invalid
        else:
            end = self.t.find("}", self.i)
            if end == -1 or "{" in self.t[self.i : end]:
                raise _Invalid
            arg.style = self.t[self.i : end].strip()
            self.i = end + 1
        return arg

    def _options(self, arg: _Arg, depth: int) -> None:
        m = _OFFSET.match(self.t, self.i)
        if m is not None and arg.type != "select":
            arg.offset = int(m.group(1))
            self.i = m.end()
        while True:
            self._ws()
            if self.i < len(self.t) and self.t[self.i] == "}":
                self.i += 1
                break
            exact = _EXACT.match(self.t, self.i)
            if exact is not None and (arg.type != "select" or not self.strict):
                self.i = exact.end()
                key = exact.group()
            else:
                key = self._match(_NAME).group()
            self._ws()
            start = self.i
            self.braces.append(start)
            self._expect("{")
            body = self.message(arg.type, depth + 1)
            self.braces.append(self.i)
            self._expect("}")
            if key in arg.options and self.strict:
                raise _Invalid
            arg.options.setdefault(key, body)
            arg.spans.setdefault(key, (start, self.i))
        if not arg.options or (self.strict and "other" not in arg.options):
            raise _Invalid


def _parse(text: str, strict: bool) -> tuple[list[object], str] | None:
    """The parts of the message in `text`, and `text` with the braces around each choice's text
    blanked out, so that a one-word choice ("=0 {nobody}") is not read as a placeholder."""
    parser = _Parser(text, strict)
    try:
        parts = parser.message(None, 0)
    except _Invalid:
        return None
    chars = list(text)
    for i in parser.braces:
        chars[i] = " "
    return parts, "".join(chars)


def _args(parts: list[object]) -> list[_Arg]:
    """The arguments with a type, at this level of a message."""
    return [p for p in parts if isinstance(p, _Arg) and p.type is not None]


def _first_choice(parts: list[object]) -> _Arg | None:
    """The first plural, select or selectordinal of a strictly parsed message: only those have
    choices there, so one nested in a choice has one around it at the top."""
    return next((a for a in _args(parts) if a.type in CHOICES), None)


# A difference: (what the original has, what the translation has instead or None when missing)
Difference = tuple[str, str | None]


@dataclass(frozen=True)
class MessageCheck:
    source_text: str  # the texts the other literals are read from: the braces around each
    final_text: str  # choice's text are blanked out when the text is a message
    differences: list[Difference]


def message_check(source_text: str, final_text: str) -> MessageCheck:
    """How the translation's message differs from the original's (see the module docstring);
    the texts unchanged and no difference when the original is not such a message."""
    unread = MessageCheck(source_text, final_text, [])
    if "{" not in source_text or "select" not in source_text and "plural" not in source_text:
        return unread
    source = _parse(source_text, strict=True)
    first = _first_choice(source[0]) if source is not None else None
    if source is None or first is None:
        return unread
    target = _parse(final_text, strict=False)
    if target is None:
        return MessageCheck(source[1], final_text, [(first.head(), BROKEN)])
    found: list[Difference] = []
    dropped: list[tuple[int, int]] = []
    _compare_level(source[0], target[0], found, dropped)
    text = source[1]
    for start, end in dropped:  # a left-out plural form's placeholders are not looked for
        text = text[:start] + " " * (end - start) + text[end:]
    return MessageCheck(text, target[1], found)


def _compare_level(
    source: list[object],
    target: list[object],
    found: list[Difference],
    dropped: list[tuple[int, int]],
) -> None:
    left = _args(source)
    right = _args(target)
    unmatched: list[_Arg] = []
    for a in left:
        b = next((x for x in right if x.name == a.name), None)
        if b is None:
            unmatched.append(a)
        else:
            right.remove(b)
            _compare_arg(a, b, found, dropped)
    for a in unmatched:  # a renamed argument: paired with one only the translation has
        found.append((a.head(), right.pop(0).head() if right else None))


def _compare_arg(a: _Arg, b: _Arg, found: list[Difference], dropped: list[tuple[int, int]]) -> None:
    if (a.type, a.style, a.offset, bool(a.options)) != (b.type, b.style, b.offset, bool(b.options)):
        found.append((a.head(), b.head()))
        return
    if not a.options:
        return
    plural = a.type in PLURALS
    extra = [k for k in b.options if k not in a.options and not (plural and _optional(k))]
    for key, body in a.options.items():
        if key in b.options:
            _compare_choice(a, key, body, b.options[key], found, dropped)
        elif extra:
            other = extra.pop(0)
            found.append((a.choice(key), b.choice(other)))
            _compare_choice(a, key, body, b.options[other], found, dropped)
        elif plural and key in _CATEGORIES and "other" in b.options:
            dropped.append(a.spans[key])  # a plural form the translation's language doesn't use
        else:
            found.append((a.choice(key), None))


def _optional(key: str) -> bool:
    """Whether a plural's choice keyword may be in the translation only: a plural form its
    language needs, or an exact value."""
    return key in _CATEGORIES or key.startswith("=")


def _compare_choice(
    a: _Arg,
    key: str,
    body: list[object],
    translated: list[object],
    found: list[Difference],
    dropped: list[tuple[int, int]],
) -> None:
    exact = key.startswith("=")  # the number is known: "=1 {one item}" may drop the #
    if a.type in PLURALS and not exact and POUND in body and POUND not in translated:
        found.append(("# in " + a.choice(key), None))
    _compare_level(body, translated, found, dropped)
