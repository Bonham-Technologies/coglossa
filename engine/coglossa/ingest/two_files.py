"""An original and its translation uploaded as two files (CGL-285), checked like a file of pairs
(`ingest.pairs`). Both are stored in one zip archive, are read by the readers every other file has
(`stages.pair_files`), and become one document of pairs: each block is an original passage with
its translation, how similar the two are, and the passages of either file with no counterpart
that follow it. Those stay with the blocks, so every run of the document says the same about
them, whichever runs are left.

The archive is this module's own: two members with fixed names, uncompressed, with fixed dates,
so the same two files always make the same archive. Reading one trusts none of that: anything else
in it, a compressed member or one whose size isn't the size it states is refused."""

import io
import re
import unicodedata
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from coglossa.ingest.align import MAX_PASSAGES, Match
from coglossa.ingest.audio import is_audio, is_video
from coglossa.ingest.base import UNREAD_PREFIX, IngestError
from coglossa.ingest.xliff import is_xliff
from coglossa.schema import (
    Block,
    BlockKind,
    PairedBy,
    Pairing,
    PairingCounts,
    Provenance,
    SourceDocument,
    Unmatched,
    UnmatchedSide,
)
from coglossa.storage import safe_filename

ARCHIVE_NAME = "two-files.zip"  # what the two are stored as; never either file's own name
ORIGINAL, TRANSLATION = UnmatchedSide.ORIGINAL, UnmatchedSide.TRANSLATION
SIDES = (ORIGINAL, TRANSLATION)
_EPOCH = (1980, 1, 1, 0, 0, 0)  # the earliest date a zip can hold
_BROKEN = "the two files were not stored in one piece; upload them again"
MAX_LISTED = 200  # passages without a counterpart a run lists on each side; the counts cover all
MAX_LISTED_CHARS = 500  # of each, in those lists
MIN_PAIRED = 5  # at least one in this many of the shorter file's passages must be matched


class TwoFilesError(IngestError):
    """The two files cannot be checked against each other; the message is plain."""


# ---------------------------------------------------------------- the archive


def pack(original: tuple[str, bytes], translation: tuple[str, bytes]) -> bytes:
    """The archive the two files (name, content) are stored in."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for side, (name, data) in zip(SIDES, (original, translation), strict=True):
            info = zipfile.ZipInfo(side.value, _EPOCH)
            info.comment = name.encode("utf-8")
            z.writestr(info, data)
    return out.getvalue()


@dataclass(frozen=True)
class StoredFile:
    side: UnmatchedSide
    name: str  # as it was uploaded
    path: Path  # under a safe name of its own


def unpack(archive: Path, folder: Path) -> list[StoredFile]:
    """The original and the translation in `archive`, written under `folder`, each in its own
    folder, as both may have the same name."""
    try:
        with zipfile.ZipFile(archive) as z:
            members = {info.filename: info for info in z.infolist()}
            if len(z.infolist()) != 2 or set(members) != {s.value for s in SIDES}:
                raise TwoFilesError(_BROKEN)
            return [_unpacked(z, members[side.value], side, folder) for side in SIDES]
    except (zipfile.BadZipFile, ValueError, EOFError, NotImplementedError, zlib.error) as e:
        if isinstance(e, IngestError):
            raise
        raise TwoFilesError(_BROKEN) from e


def _unpacked(
    z: zipfile.ZipFile, info: zipfile.ZipInfo, side: UnmatchedSide, folder: Path
) -> StoredFile:
    if info.compress_type != zipfile.ZIP_STORED or info.compress_size != info.file_size:
        raise TwoFilesError(_BROKEN)
    name = info.comment.decode("utf-8")
    path = folder / side.value / safe_filename(name)
    path.parent.mkdir()
    with z.open(info) as member, path.open("wb") as out:
        while part := member.read(1 << 20):  # stops at the stated size, and checks the sum
            out.write(part)
    return StoredFile(side, name, path)


# ---------------------------------------------------------------- the upload


def check_two_files_name(name: str) -> None:
    """Refuses, before anything is stored, a file that can't be one of the two: one that holds
    pairs already, or a recording. The caller checks that it can be read at all."""
    if PurePosixPath(name).suffix.lower() in (".tmx", ".csv"):
        raise TwoFilesError(
            f"{name} holds an original and its translation in one file; choose one file of pairs "
            "instead"
        )
    if is_xliff(name):
        raise TwoFilesError(
            f"{name} already holds an original with its translation; translate it as a file of "
            "its own instead, and the translations in it are checked"
        )
    if is_audio(name) or is_video(name):
        raise TwoFilesError(f"{name} is a recording; only files of text can be compared")


# ---------------------------------------------------------------- passages


def passages(doc: SourceDocument) -> list[Block]:
    """The blocks of a file that hold text to compare."""
    return [b for b in doc.blocks if b.kind is not BlockKind.BREAK and b.text.strip()]


def has_letters(text: str) -> bool:
    return any(c.isalpha() for c in text)


_DIGITS = re.compile(r"\d+")


def bare_key(text: str) -> tuple[str, ...]:
    """What two passages without letters must share to be the same one: their groups of digits in
    any order, whatever stands between them ("1,000.5" and "1.000,5", a date's day and month),
    or, without any, the characters themselves."""
    plain = unicodedata.normalize("NFKC", text)
    groups = _DIGITS.findall(plain)
    if not groups:
        return ("", "".join(plain.split()))
    return tuple(sorted("".join(str(unicodedata.decimal(c)) for c in g) for g in groups))


_SHEET = re.compile(r"sheet '.*'(?=, )", re.DOTALL)


def structure(doc: SourceDocument) -> list[tuple[object, ...]]:
    """What the blocks of a file are and where, without their words: the same for a file and a
    translation of it that kept its layout. A sheet counts by its order, as its name is
    translated too."""
    sheets: dict[str, int] = {}
    found: list[tuple[object, ...]] = []
    for b in doc.blocks:
        p = b.provenance
        if b.kind is not BlockKind.BREAK and not b.text.strip():
            continue
        where = p.locator or ""
        if (sheet := _SHEET.match(where)) is not None:
            number = sheets.setdefault(sheet.group(), len(sheets))
            where = f"{number}{where[sheet.end() :]}"
        cell = p.cell.model_dump_json() if p.cell is not None else None
        found.append((b.kind, p.level, p.region, cell, where))
    return found


# ---------------------------------------------------------------- the document of pairs


def check_sizes(files: Sequence[StoredFile], sides: Sequence[Sequence[Block]]) -> None:
    for file, found in zip(files, sides, strict=True):
        if len(found) > MAX_PASSAGES:
            raise TwoFilesError(
                f"{file.name} has {len(found):,} paragraphs, and at most {MAX_PASSAGES:,} can be "
                "compared; split both files into smaller ones and try again"
            )


def pair_blocks(
    name: str,
    originals: Sequence[Block],
    translations: Sequence[Block],
    matches: Sequence[Match],
    by: PairedBy,
) -> list[Block]:
    """One block for each match, in order, holding the passages without a match that come after
    it (the first also holds those before it). `name`: the original's file name."""
    if not matches:
        raise TwoFilesError(
            "no passage of the translation matches one of the original, so these don't look like "
            "the same document"
        )
    blocks = []
    for k, match in enumerate(matches):
        ours = [originals[i] for i in match.original]
        theirs = [translations[j] for j in match.translation]
        after = [
            Unmatched(side=side, number=n + 1, text=found[n].text)
            for side, found, places in (
                (ORIGINAL, originals, [m.original for m in matches]),
                (TRANSLATION, translations, [m.translation for m in matches]),
            )
            for n in _following(places, k, len(found))
        ]
        text, translation = _joined(ours), _joined(theirs)
        first = ours[0].provenance
        blocks.append(
            Block(
                id=f"b{k + 1}",
                kind=ours[0].kind,
                text=text,
                provenance=Provenance(
                    source_path=name,
                    index=k,
                    page=first.page,
                    locator=first.locator,
                    level=first.level,
                    # text left as written, such as code, only where the translation left it so
                    keep=first.keep if text == translation else None,
                    from_picture=any(b.provenance.from_picture for b in (*ours, *theirs)),
                    translation=translation,
                    paired_by=by,
                    similarity=match.similarity if by is PairedBy.MEANING else None,
                    unmatched=after,
                ),
            )
        )
    if all(b.provenance.keep is not None for b in blocks):
        raise TwoFilesError(f"{name} contains nothing to check: all of it is left as written")
    return blocks


def _following(matched: Sequence[tuple[int, ...]], k: int, total: int) -> list[int]:
    """The places without a match between match `k` and the next one (or the end), after those
    before the first match when `k` is that one."""
    before = range(matched[0][0]) if k == 0 else ()
    end = matched[k + 1][0] if k + 1 < len(matched) else total
    return [*before, *range(matched[k][-1] + 1, end)]


def _joined(blocks: Iterable[Block]) -> str:
    return "\n".join(b.text for b in blocks)


def reworded(notice: str, name: str) -> str:
    """A reader's notice about parts it couldn't read, naming the file, one of two."""
    if notice.startswith(UNREAD_PREFIX):
        rest = notice.removeprefix(UNREAD_PREFIX)
        return f"Some parts of {name} couldn't be read, so they weren't compared: {rest}"
    return f"{name}: {notice}"


# ---------------------------------------------------------------- what a run says about it


def unlikely(block: Block, floor: float) -> bool:
    """Whether a pair's two sides are less similar than `floor`."""
    similarity = block.provenance.similarity
    return similarity is not None and similarity < floor


def pairing_counts(blocks: Sequence[Block], floor: float) -> PairingCounts | None:
    """How the document's two files were matched; None for any other document. `floor`: the
    `scoring.alignment_floor` of the run that asks."""
    by = next((b.provenance.paired_by for b in blocks), None)
    if by is None:
        return None
    sides = [u.side for b in blocks for u in b.provenance.unmatched]
    checked = [b for b in blocks if b.provenance.keep is None]
    return PairingCounts(
        paired_by=by,
        floor=floor,
        pairs=len(checked),
        below_floor=sum(unlikely(b, floor) for b in checked),
        no_translation_found=sides.count(ORIGINAL),
        not_in_the_original=sides.count(TRANSLATION),
    )


def pairing(blocks: Sequence[Block], counts: PairingCounts) -> Pairing:
    """`counts` with the passages without a counterpart, in their files' order."""

    def listed(side: UnmatchedSide) -> list[Unmatched]:
        found = [u for b in blocks for u in b.provenance.unmatched if u.side is side]
        return [
            u.model_copy(update={"text": u.text[:MAX_LISTED_CHARS] + "…"})
            if len(u.text) > MAX_LISTED_CHARS
            else u
            for u in found[:MAX_LISTED]
        ]

    return Pairing(**counts.model_dump(), missing=listed(ORIGINAL), added=listed(TRANSLATION))
