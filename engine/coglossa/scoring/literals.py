"""Literals check (spec §6.3 hard trigger `literal_mismatch`, CGL-111): web addresses, email
addresses and placeholders in the source must come through the translation exactly as written,
as a multiset. Pure functions; no I/O.

What is read, on both sides:

- **Web addresses**: ``http://``, ``https://`` and ``ftp://`` addresses and ones starting with
  ``www.``. An address is made of the characters a web address may hold unencoded (ASCII
  letters, digits and ``-._~:/?#[]@!$&'()*+,;=%``), so it ends at a space, a quotation mark, an
  angle bracket or any other character, such as Chinese text written right after it.
  Punctuation that ends a sentence (``.,;:!?'*``) is not part of an address, nor is a closing
  bracket the address did not open: in "(see https://example.com/a)" the address is
  https://example.com/a, in "https://example.com/a_(b)" the bracket is kept.
- **Email addresses**: name@domain with a dotted domain, outside web addresses.
- **Placeholders**: ``{name}``, ``{0}``, ``{}``, ``{0:.2f}``, ``{{var}}``, ``{{{var}}}``,
  ``${var}`` and printf ones such as ``%s``, ``%d``, ``%(name)s``, ``%1$s``, ``%.2f`` and ``%@``.
  A percent sign right after a letter or digit (50%, 100%d) or before a space is not one, nor
  is an ICU message ("{count, plural, one {# item} ...}"), whose words are translated.
- **Protected text**: words the file itself marks as code or not to translate inside a
  sentence (an inline ``<code>`` or ``translate="no"`` element in HTML, a `code span` in
  Markdown), passed in by the caller. Each one must appear in the translation as many times as
  in the source; next to an ASCII letter or digit it must be a whole word ("if" is not found in
  "different"), next to other scripts it need not be ("使用if语句" has it).
- **Inline codes of a translation tool's file** (CGL-195): protected text written as tokens,
  "⟦1⟧…⟦/1⟧" for a pair and "⟦2⟧" for a code on its own. Besides each being there, they must
  be there once each, with no token the original doesn't have, and each pair opened before it
  is closed and not crossing another; codes out of shape are reported as changed, the
  original's tokens against the translation's, in order.
- **Plural and select messages** (CGL-211): a string that is, as a whole, an ICU message with a
  ``plural``, ``select`` or ``selectordinal`` ("{count, plural, one {# item} other {# items}}")
  must keep its names, type keywords, choice keywords and ``#``; a translation may add the
  plural forms its language needs, such as ``few`` or ``many``, and leave out the ones it
  doesn't use, as long as it keeps ``other`` (`coglossa.scoring.icu`). In
  such a message the braces around a choice's text ("=0 {nobody}") are not a placeholder. Any
  other string is not read this way.

Every item of the source must be in the translation; an item found in the translation only is
not this check's concern. An item missing from the translation is paired with an item of the
same kind found only in the translation, in reading order, and reported as changed (both
values); otherwise as missing. Scores are never changed."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from coglossa.scoring.icu import message_check

LINK = "link"
EMAIL = "email"
PLACEHOLDER = "placeholder"
CODE = "code"
MESSAGE = "message"
_WORDS = {
    LINK: ("web address", "web addresses"),
    EMAIL: ("email address", "email addresses"),
    PLACEHOLDER: ("placeholder", "placeholders"),
    CODE: ("piece of code or text marked not to translate", "pieces of code"),
    MESSAGE: ("part of a plural or choice message", "parts of plural or choice messages"),
}

_URL_CHAR = r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_URL = re.compile(rf"(?<![A-Za-z0-9+.\-])(?:(?:https?|ftp)://|www\.){_URL_CHAR}+", re.IGNORECASE)
_URL_START = re.compile(r"(?:(?:https?|ftp)://|www\.)", re.IGNORECASE)
_TRAILING = ".,;:!?'*"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?"
_EMAIL = re.compile(rf"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9][A-Za-z0-9._%+\-]*@{_LABEL}(?:\.{_LABEL})+")
_PLACEHOLDER = re.compile(
    r"\{\{\{[^{}\n]{1,80}\}\}\}"
    r"|\{\{[^{}\n]{1,80}\}\}"
    r"|\$\{[^{}\n]{1,80}\}"
    r"|\{(?:[A-Za-z0-9_][\w.\[\]]*)?(?:![rsa])?(?::[^{}\s]{0,20})?\}"
    r"|(?<![%A-Za-z0-9_])%(?:\d+\$)?(?:\([A-Za-z_]\w*\))?[-+#0]*(?:\d+|\*)?(?:\.(?:\d+|\*))?"
    r"(?:hh|h|ll|l|L|q|j|z|t)?[sdiufFeEgGxXoc@](?![A-Za-z0-9])"
)
_ASCII_WORD = re.compile(r"[A-Za-z0-9_]")
_CODE_TOKEN = re.compile(r"⟦/?\d+⟧")
# A LaTeX command of two or more letters with the arguments before a brace: in \text{speed} or
# \href{url}{docs} the braces hold words to translate, not a placeholder. One letter is left out
# so that an escape such as \n stays text ("Line\n{name}" still has its placeholder).
_LATEX_COMMAND = re.compile(r"\\[A-Za-z]{2,}\*?(?:\[[^\[\]\n\\]{0,200}\]|\{[^{}\n\\]{0,200}\})*")
_LATEX_LOOKBACK = 1024


def _latex_argument(text: str, start: int) -> bool:
    """Whether the brace at `start` opens an argument of a LaTeX command."""
    window = text[max(0, start - _LATEX_LOOKBACK) : start]
    k = window.rfind("\\")
    return k >= 0 and _LATEX_COMMAND.fullmatch(window, k) is not None


@dataclass(frozen=True)
class Literal:
    kind: str  # link, email or placeholder
    text: str


@dataclass(frozen=True)
class Changed:
    kind: str
    source: str
    translation: str


@dataclass(frozen=True)
class Missing:
    kind: str
    source: str


_OPENER = {")": "(", "]": "["}


def _trim_url(text: str) -> str:
    """`text` without the sentence punctuation and the closing brackets it did not open at
    its end. Linear: the brackets are counted once (trimming never removes an opening one)."""
    opened = {c: text.count(o) for c, o in _OPENER.items()}
    closed = {c: text.count(c) for c in _OPENER}
    end = len(text)
    while end:
        last = text[end - 1]
        if last in _TRAILING:
            end -= 1
        elif last in _OPENER and closed[last] > opened[last]:
            closed[last] -= 1
            end -= 1
        else:
            break
    return text[:end]


def find_literals(text: str) -> list[Literal]:
    """The web addresses, email addresses and placeholders in `text`, in reading order."""
    found: list[tuple[int, Literal]] = []
    masked = list(text)
    for m in _URL.finditer(text):
        url = _trim_url(m.group())
        start = _URL_START.match(url)
        if start is None or len(url) <= start.end():
            continue
        found.append((m.start(), Literal(LINK, url)))
        masked[m.start() : m.start() + len(url)] = " " * len(url)
    rest = "".join(masked)
    for m in _EMAIL.finditer(rest):
        found.append((m.start(), Literal(EMAIL, m.group())))
        masked[m.start() : m.end()] = " " * (m.end() - m.start())
    rest = "".join(masked)
    for m in _PLACEHOLDER.finditer(rest):
        single = m.group().startswith("{") and not m.group().startswith("{{")
        if single and _latex_argument(rest, m.start()):
            continue
        found.append((m.start(), Literal(PLACEHOLDER, m.group())))
    return [item for _, item in sorted(found, key=lambda pair: pair[0])]


def _occurrences(text: str, word: str) -> int:
    """How often `word` is in `text`; next to an ASCII letter or digit only as a whole word."""
    count = 0
    pos = text.find(word)
    while pos != -1:
        end = pos + len(word)
        before = pos > 0 and _ASCII_WORD.match(word[0]) and _ASCII_WORD.match(text[pos - 1])
        after = end < len(text) and _ASCII_WORD.match(word[-1]) and _ASCII_WORD.match(text[end])
        if not before and not after:
            count += 1
            pos = text.find(word, end)
        else:
            pos = text.find(word, pos + 1)
    return count


@dataclass(frozen=True)
class LiteralMismatch:
    changed: tuple[Changed, ...] = ()  # in the source's order
    missing: tuple[Missing, ...] = ()

    def as_evidence(self) -> dict[str, object]:
        return {
            "changed": [
                {"kind": c.kind, "source": c.source, "translation": c.translation}
                for c in self.changed
            ],
            "missing": [{"kind": m.kind, "source": m.source} for m in self.missing],
        }

    def explanation(self) -> str:
        """Plain words for a reviewer (the web app shows them as they are)."""
        tail = (
            " Web addresses, email addresses, placeholders and code must be copied exactly as "
            "they are."
        )
        if any(item.kind == MESSAGE for item in (*self.changed, *self.missing)):
            tail += (
                " In a plural or choice message only the text inside the inner braces is "
                "translated: its keywords, names and # stay as written, though a translation may "
                "add the plural forms its language needs, such as few or many, and leave out "
                "the ones it doesn't use."
            )
        if len(self.changed) + len(self.missing) == 1:
            if self.changed:
                c = self.changed[0]
                head = (
                    f"A {_WORDS[c.kind][0]} was changed: the original has {c.source}; the "
                    f"translation has {c.translation}."
                )
            else:
                m = self.missing[0]
                head = (
                    f"A {_WORDS[m.kind][0]} is missing: the original has {m.source}; the "
                    "translation doesn't."
                )
            return head + tail
        kinds = list(dict.fromkeys([c.kind for c in self.changed] + [m.kind for m in self.missing]))
        names = [_WORDS[k][1] for k in kinds]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
        items = [f"{c.source} became {c.translation}" for c in self.changed]
        items += [f"{m.source} is missing" for m in self.missing]
        return f"Some {listed} were changed or left out: " + "; ".join(items) + "." + tail


def literal_check(
    source_text: str, final_text: str, protected: Sequence[str] = ()
) -> LiteralMismatch | None:
    """The web addresses, email addresses and placeholders of the source, and the `protected`
    text the file marks inside it (one entry per occurrence), that the translation does not
    have exactly as written (see the module docstring)."""
    message = message_check(source_text, final_text)
    source = find_literals(message.source_text)
    target = find_literals(message.final_text)
    available = Counter(t.text for t in target)
    missing: list[Literal] = []
    for item in source:
        if available[item.text] > 0:
            available[item.text] -= 1
        else:
            missing.append(item)
    wanted = Counter(s.text for s in source)
    extra: list[Literal] = []
    for item in target:
        if wanted[item.text] > 0:
            wanted[item.text] -= 1
        else:
            extra.append(item)
    changed: list[Changed] = []
    lost: list[Missing] = []
    for item in missing:
        pair = next((e for e in extra if e.kind == item.kind), None)
        if pair is not None:
            extra.remove(pair)
            changed.append(Changed(item.kind, item.text, pair.text))
        else:
            lost.append(Missing(item.kind, item.text))
    read = {s.text for s in source}
    counts = Counter(p for p in (p.strip() for p in protected) if p and p not in read)
    for text, n in counts.items():
        lost += [Missing(CODE, text)] * max(0, n - _occurrences(final_text, text))
    codes = [p for p in protected if _CODE_TOKEN.fullmatch(p)]
    if codes and not lost and not _codes_in_shape(codes, final_text):
        changed.append(
            Changed(
                CODE,
                " ".join(_CODE_TOKEN.findall(source_text)),
                " ".join(_CODE_TOKEN.findall(final_text)),
            )
        )
    for source_part, translated in message.differences:
        if translated is None:
            lost.append(Missing(MESSAGE, source_part))
        else:
            changed.append(Changed(MESSAGE, source_part, translated))
    if not changed and not lost:
        return None
    return LiteralMismatch(changed=tuple(changed), missing=tuple(lost))


def _codes_in_shape(codes: Sequence[str], text: str) -> bool:
    """Whether `text` has exactly the code tokens `codes`, once each, with every pair opened
    before it is closed and not crossing another (CGL-195)."""
    found = _CODE_TOKEN.findall(text)
    if Counter(found) != Counter(codes):
        return False
    closing = {c for c in codes if c.startswith("⟦/")}
    stack: list[str] = []
    for token in found:
        if token in closing:
            if not stack or stack.pop() != token.replace("⟦/", "⟦"):
                return False
        elif token.replace("⟦", "⟦/") in closing:
            stack.append(token)
    return not stack
