# Formats and languages

## Files Coglossa translates

| Kind | Files |
| --- | --- |
| Word | `.docx` |
| PowerPoint | `.pptx` |
| Excel | `.xlsx` |
| OpenDocument (LibreOffice) | `.odt`, `.ods`, `.odp` |
| PDF with a text layer | `.pdf` |
| Web pages | `.html`, `.htm`, `.xhtml` |
| E-books | `.epub` |
| Plain text and Markdown | `.txt`, `.md`, `.markdown` |
| Subtitles | `.srt`, `.vtt` |
| App text files | `.json`, `.resx` |
| XLIFF from a translation tool | `.xlf`, `.xliff` |
| Scanned pages and pictures of text, with a vision model | `.pdf`, `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff` |
| Text in pictures inside Word, PowerPoint and PDF files, with a vision model | `.docx`, `.pptx`, `.pdf` |
| Recordings of speech, with a speech model | `.wav`, `.mp3`, `.m4a` |

Coglossa reads plain text and Markdown (`.txt`, `.md`, `.markdown`), Word (`.docx`), PowerPoint
(`.pptx`), Excel (`.xlsx`), OpenDocument text, spreadsheets and presentations (`.odt`, `.ods`,
`.odp`, as LibreOffice saves them), HTML (`.html`, `.htm`, `.xhtml`), EPUB, PDF with a text
layer, SRT and WebVTT subtitles (`.srt`, `.vtt`), and an app's text files in JSON and .NET RESX
(`.json`, `.resx`), and a translation tool's XLIFF 1.2 or 2 file (`.xlf`, `.xliff`). A scanned
PDF stops with `needs_ocr` and the pages that have no text, unless an optional `ocr` role names
a vision model on one of your own model servers: then scanned pages, and pictures of text
(`.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`), are read by that model, and every passage read this
way says so (see [Reading scanned pages and pictures](../operator-guide.md#reading-scanned-pages-and-pictures)
in the operator guide). The same model also reads the text in pictures inside Word, PowerPoint
and PDF files, such as screenshots, stamps and diagrams pasted into a report or onto a slide:
each picture's text becomes a passage of its own, where the picture is, with the same note to
check it against the original (see "Text in pictures inside documents" below, and
[Pictures inside Word, PowerPoint and PDF files](../operator-guide.md#pictures-inside-word-powerpoint-and-pdf-files)
in the operator guide). Without such a model these files read exactly as before, and their
pictures are passed over. Recordings of
speech (`.wav`, `.mp3`, `.m4a`) are translated as subtitles when an optional `transcribe` role
names a speech-to-text model on one of your own model servers (see "Translating recordings of
speech" in the operator guide); without one they are refused with a message saying they need a
speech model. Videos are never read: save their sound as a WAV, MP3 or M4A file first. A
password-protected Word, PowerPoint, Excel or OpenDocument file is refused with a message saying
so. So is one that unpacks to more than 256 MB or holds more than 20,000 parts, which keeps a
small file built to fill the worker's memory (a "zip bomb") out.

Every translation downloads as a web page, a Word file, or a side-by-side Word file with the
reviewer's notes, and as a translation memory (TMX) for other translation tools. A Word,
PowerPoint, Excel, OpenDocument, subtitle, app text or XLIFF file also comes back as the same
file with the translated text in place, and a recording's translation downloads as a subtitle
file, SRT or WebVTT. The clean Word file leaves out chart text and comments, as it leaves out
picture descriptions and the text read from pictures; diagram text stays in. The side-by-side Word
file and the web page have them, each named chart text, diagram text, comment or text in a picture.

## What each format keeps

### Word

**Same file (Word)** in the Download menu (`exports/docx-file`) is your original file with the
translation written back into its paragraphs, tables, text boxes, headers, footers, footnotes and
endnotes. Pictures, charts, sections, page setup, styles and numbering stay as they were. The
other two Word downloads, the clean file and the side-by-side one, are new documents made from the
translation.

Bold, italic, underlined, superscript and subscript words and links come back on the translated
words (or the passage is flagged `formatting_lost`). The rest of a paragraph's look, such as its
font, size and colour, is that of its first words. Into a right-to-left language such as Arabic or
Hebrew, each translated paragraph is set to run right to left, and its alignment changes sides with
it: one on the left is now on the right, one on the right is on the left, and a centred one stays
centred. Tables keep the order of their columns: change it in Word where you need to. A paragraph
set right to left is set left to right, in the same way, for a translation that is read that way.
The clean and side-by-side files set the direction of their paragraphs too. A footnote's or
comment's mark, a picture or a page break stays at the sentence it was at: one in the middle of a
sentence comes after that sentence's translation, or after the whole passage when several sentences
were translated together. Several of them in one link, or in one piece of text as Word stores it,
stay together at the place of the first. When sentences of two paragraphs were translated together,
the translation is in the first and the second is left empty.

A paragraph keeps its original words in this download when:

- it holds something a translation can't safely be written around, such as a page number, a table of
  contents, a cross-reference or another field, a tracked change, a form control, an equation, a
  symbol or a link to a place in the file;
- a part of it was not translated;
- it shares a sentence with one of those.

A table cell is kept as a whole: when one of its paragraphs can't be written back, all of them keep
their original words.

The translation's notices name the first ten of these paragraphs and count the rest, so you know
what to translate by hand; the other downloads have what was translated of them. To have a
paragraph with a tracked change translated here, accept or reject the change in Word before you
upload the file. To get translated headings in a table of contents, update it in Word after
downloading.

Not translated in this download: charts, SmartArt diagrams, comments, equations, embedded objects
and the text in pictures. A text box also holds a copy for Word 2007 and earlier, which keeps its
original words.

Most Word files uploaded to an earlier version of Coglossa can be downloaded this way too, but no
notice names the paragraphs that keep their original words for what they hold, and some are
refused with a message that the file does not match the text that was translated. Upload the file
again to get the download with its notice.

### PowerPoint and Excel

PowerPoint: slide text (titles, text boxes, body text), table cells and speaker notes are
translated, and so are the footer, header and date text on the slide masters, their layouts and
the notes master, and a slide's date or slide number when it has words. Slide numbers and dates
PowerPoint fills in are not, nor is a paragraph holding one (the file's notices name it when it
has other words).

Excel: only cells holding text are translated; formulas, numbers, dates, booleans and sheet names
never change, and text boxes and the heading and totals rows of a table ("Format as Table", whose
column names formulas refer to) keep their original text.

Charts and SmartArt diagrams: chart titles, axis titles, a chart's own data labels, series names
and category labels with words, and the text of each SmartArt diagram are translated, each as a
passage of its own that the review screen and the downloads call chart text or diagram text.
Values, number formats and categories that are numbers never change. In Excel, categories and
series names a chart takes from cells are not passages: the chart shows the translated cells.
Excel charts of the newer kinds (waterfall, treemap and the like) and text boxes drawn on an
Excel chart are not read, and the file's notices name them. In PowerPoint, a chart's
own data (what Edit Data opens) is not changed, so editing the chart's data brings back its
original labels.

Comments and printed headers and footers: Excel notes and threaded comments with their replies,
and PowerPoint comments and replies, are translated, each as a passage of its own called a
comment; the author name Excel writes at the start of a note stays as written. Excel's printed
headers and footers are translated section by section (left, centre, right) with their codes
(`&P`, `&N`, `&D` and the like) kept as written; a section whose translation would lose or change
a code keeps its words, and so does a header or footer that would grow past Excel's 255
characters. Still left as written, and named in the file's notices: comments in Word files, a
comment that mentions someone, the copy of a threaded comment Excel keeps for its older versions,
the printed headers and footers of chart sheets and of a sheet's saved custom views, and the
headers and footers of PowerPoint handout pages.

Both download in their own format (`exports/pptx`, `exports/xlsx`): a copy of the original file
with the translated text in place, so slides, layouts, pictures, formulas and sheets stay as they
were. The document's properties and title, data-validation lists and text inside formulas also
keep their original text; alt text is translated (see "Alt text" below). Translating a cell changes what formulas see in it: a
formula that compares a cell with a fixed text or looks it up (`IF`, `VLOOKUP` keys), or a
validation list that limits a cell to certain words, may give a different result or reject the
translated text, so check those workbooks after downloading.
A file uploaded to an earlier version of Coglossa keeps its earlier reading: upload it again to
have its charts, diagrams, comments and headers and footers translated.

### OpenDocument files (LibreOffice)

`.odt`, `.ods` and `.odp` files follow the same rules and download in their own format
(`exports/odt`, `exports/ods`, `exports/odp`): a copy of the original with the translated text
in place, in which only the text of the paragraphs, cells and comments that were translated
changes; pictures, charts, page layout, formulas, numbers and dates are byte for byte as they
were, and so are styles, except the ones a right-to-left download adds (below). Text documents: headings, paragraphs, lists, table cells, text boxes, footnotes and
endnotes are translated; a table cell holding a number, a date or a formula is not.
Spreadsheets: only cells holding text, as for Excel. Presentations: slide text, tables, shapes
and speaker notes. Bold, italic, underlined, superscript and subscript words and links come back
on the translated words (or the passage is flagged `formatting_lost`). Not translated, and named
in the file's notices: charts, embedded objects, page headers and footers (printed
headers and footers of a spreadsheet too), a presentation's footer text, a spreadsheet's text
boxes and shapes, tables of contents and indexes (update them in LibreOffice after downloading,
and they take the translated headings), a paragraph holding a field (a page number, a date, a
cross-reference) or a link to another place in the document, and a paragraph holding a tracked
change (accept or reject the changes in LibreOffice before uploading to have it translated);
these keep their original text. Comments are translated, each as a passage of its own called a
comment, its paragraphs as lines; a comment holding a list, a field or a tracked change is named
in the notices and keeps its words. Slide and sheet names, validation messages, the document's
properties and title, master pages and deleted text kept by tracked changes are not translated
either. In a translated paragraph, pictures, comments and bookmarks move to its start and
footnotes to its end; a paragraph keeps its own style and the look of its first words.
Into a right-to-left language such as Arabic or Hebrew, each translated paragraph and
spreadsheet cell is set to run right to left in that language, through a style based on its own;
paragraphs and cells left as they were keep their settings, and a sheet keeps its direction. By
contrast, the Excel download marks nothing right to left: a translated cell's words show right to
left only as Excel's "Context" reading order lays them out.

### Alt text

The description and title of a picture, chart, shape or group (what screen readers read aloud in
place of it) are translated in Word, PowerPoint, Excel, OpenDocument, HTML and EPUB files
(`descr` and `title` in Office files, `svg:desc` and `svg:title` in OpenDocument files, `alt` on
HTML images). Each is a passage of its own, never joined with the text around it, and the review
screen, the web page download and the side-by-side Word file call it a picture description. The
PowerPoint, Excel, OpenDocument and same-file Word downloads write the translation in its place;
an alt text left without a translation keeps its words. The clean Word download has no pictures,
so it leaves them out. Not read: an empty description, one that is only a file name, and a picture
marked decorative (or an HTML or EPUB image with `role="presentation"`, an empty `alt`,
`aria-hidden="true"` on it or on an element around it, or marked not to translate). Still left as written: pictures only in old-style (VML) markup in Word files,
pictures on PowerPoint layouts, masters and notes pages, pictures in an OpenDocument file's
master pages, charts on an Excel chartsheet, Markdown image alt text and HTML `title`
attributes; and everything the paragraphs above list as keeping its original text still does. A file uploaded to an earlier version of Coglossa
keeps its earlier reading: upload it again to have its alt text translated. The text shown in a
picture is a different thing: see the next section.

### Text in pictures inside documents

When a vision model reads pictures (the optional `ocr` role), the text in the pictures inside
Word, PowerPoint and PDF files is read and translated, each picture's text as a passage of its
own, with a note to check it against the original. A picture that appears more than once is
read by the model once; one on three or more pages or slides, such as a logo, gives one passage,
where it first appears. The PowerPoint and same-file Word
downloads leave every picture as it is, and the clean Word download leaves the text in pictures
out; the side-by-side Word file and the web page show it as "Text in a picture".

Named in the translation's notices, so you know to check them by hand:

- a picture the model finds no text in, or fails to read;
- a picture in old-style Word markup, or one linked from another file rather than stored in it;
- a picture Coglossa can't open, such as an EMF, WMF or SVG drawing (in Word and PowerPoint
  only PNG, JPEG, GIF, BMP and TIFF pictures are read), or a damaged one;
- a picture too large to read (more than 40 million pixels), and the pictures past a file's
  limits: at most 100 pictures, and 400 million pixels of pictures in all, are read from one file.

Passed over without a notice:

- pictures marked decorative, the poster picture of a video or sound, and pictures too small to
  hold text;
- in PowerPoint, a picture used as a shape's fill. In Word these are read, and so are pictures
  grouped with shapes or placed on a drawing canvas.

Not read at all: pictures on PowerPoint layouts, masters and notes pages, a slide's background
picture, and pictures in
OpenDocument and Excel files. A PDF page that is a scan with a text layer keeps its text, and its
pictures are not read again. If the picture model doesn't answer, the run stops and says so; try
again once the model's server is back.

### Subtitles

Subtitles (SRT and WebVTT, UTF-8; an SRT file also UTF-16 with its byte order mark, or
Windows-1252): a cue's lines are read together, so a sentence written over two lines of a cue is
translated as one sentence, and the file downloads in its own format (`exports/srt`,
`exports/vtt`) with the same cues, numbers, times and cue settings, and every character outside
the cues' text unchanged (a WebVTT file's heading and its NOTE, STYLE and REGION blocks too).
Line breaks inside a cue are kept where the translation keeps them; a two-line cue translated as
one line is broken again at the space closest to the original break. `<b>`, `<i>` and `<u>` come
back around the translated words (or the passage is flagged `formatting_lost`); a voice (`<v
Name>`) or other tag around the whole cue stays outside the text, and tags inside it
(`<c.loud>`, a karaoke time, `{\an8}`) are kept as written and checked like code
(`literal_mismatch`). A sentence the models translate together over several cues is shared out
between them by the length of their original text, at spaces. A file whose times cannot be read
(a missing or broken timing line) is refused with the line named. A subtitle download is written
in the original's encoding; when a Windows-1252 file's translation has letters Windows-1252
can't hold, the download is UTF-8 with a byte order mark instead, and the run says so
(`subtitles_as_utf8`). A cue whose translation is over 42 characters a line, 2 lines or 20
characters a second (the config file's `subtitles` section sets or turns off each limit) is
flagged "This subtitle may be too long to read", unless its original was already as far over
(`subtitle_too_long`). Recordings of speech (`.wav`, `.mp3`, `.m4a`) become subtitles too when a `transcribe` role
names a speech model: each stretch of speech the model hears becomes a cue with the times it was
heard, every passage made this way is flagged "Transcribed from the recording by a speech model,
which can mishear words; check it against the recording.", the reading-speed check above
applies, and the translation downloads as SRT or WebVTT, written as UTF-8. A recording in which
the model hears no speech is refused. Videos are not read: save their sound as a WAV, MP3 or M4A
file first.

### App text files (JSON and RESX)

A JSON file (such as an app's `en.json`) has only its string values translated: keys, numbers,
`true`, `false` and `null` never change, and the download (`exports/json-file`; `exports/json`
is still the report) is the same file with each string's translation in its quotes, so it reads
as the same structure; spacing, key order and escapes outside the translated strings stay as
they were. A RESX file has only its string resources translated (the `<value>` of each
`<data>`); pictures and other non-text resources, a Windows Forms designer's `>>` entries,
`<resheader>`, `<assembly>`, the schema and each resource's `<comment>` (a note to translators,
kept as written) stay as they were, and the download (`exports/resx`) keeps comments, CDATA
sections, `xml:space`, the encoding (UTF-8 or UTF-16) and the line breaks. A RESX file with a
document type or entity declaration is refused, so nothing outside the file is ever read. Each
string is translated on its own, never joined with the next, and keeps the spaces at its ends; a
string with no letters outside its placeholders (`{0}`, `%s`) is left as written. Placeholders
(`{0}`, `{name}`, `%s`, `%1$s`, `{{x}}`, `${x}`, and .NET's `{0,-10}`) are checked like links
and code (`literal_mismatch`). Every string value is translated, so upload files of text for
people to read, not configuration files whose values are names a program looks for.

### XLIFF from a translation tool

A Trados, memoQ or other CAT tool's XLIFF 1.2 or 2 file (`.xlf`, `.xliff`) uploads as a
document. Each unit is one passage (a 1.2 unit with a `<seg-source>`, or a 2.x unit, one per
segment), and the languages come from the file: an upload into another language is refused,
the original's language is read from it, and the file is never translated into the set's other
languages. Inline codes (1.2's `g`, `x`, `bx`, `ex`, `bpt`, `ept`, `ph`, `it`, `mrk`; 2.x's
`pc`, `ph`, `sc`, `ec`, `cp`, `sm`, `em`, `mrk`) show as numbered tokens, `⟦1⟧Save⟦/1⟧` around
text and `⟦2⟧` for a code on its own, and are checked like placeholders (`literal_mismatch`):
each must come back once, with each pair opened before it closes and not crossing another. The
tokens are text in the review screen and every other download, Coglossa's own XLIFF
(`exports/xliff`) included.

Left as written, never sent to a model and saying why: units marked `translate="no"`, units the
tool marks locked (memoQ's `mq:locked`, a Trados segment's `locked`) and final ones (a 1.2
target in state `final` or `signed-off`, an approved unit, a Trados segment confirmed as
approved or signed off, a 2.x segment in state `final`). Such a passage shows the file's
translation when it has one.

A unit that already has a translation is checked, not translated again: the judge,
back-translation, scorer and exact checks rate it as they rate any translation, with no
translator or reviewer, and the run's notices say that some passages came with a translation.
Its codes are matched to the original's by element and id; a code only the translation has is
flagged (`literal_mismatch`). Coglossa never rewrites it, not even to put in a term locked in
the translation guide. Units that are checked and units that are translated are never sent in
the same batch, so a file whose translated and new units alternate takes at least one batch
for each run of units.

A target counts as no translation when it is empty, or when it is a copy of the original and
the file says it isn't translated yet: a 1.2 target in state `new` or `needs-translation`, a
2.x segment in state `initial`. Such a unit is translated. A copy with no state, or with any
other state, is checked like any translation, so a copy of a sentence can be flagged as not
translated. In a 1.2 unit with segments, each segment with text in its mark is checked and
each with an empty mark is translated. Some units are left out, neither checked nor
translated, and counted in the run's notices: a unit whose original has ⟦ or ⟧ in its text;
and, unless it is left as written, a unit whose translation has ⟦ or ⟧ in its text, or a 1.2
unit whose target has text but can't be matched to its segments (one mark per segment, in the
`<seg-source>`'s order and inside the same codes, with no text of its own outside the marks).

The download (`exports/xliff-file`, named `<name>.<language>.translated.xlf`) is the same file
with the targets filled in: an empty `<target>` keeps its attributes, a missing one is added
after the `<source>` (or `<seg-source>`), and every byte outside the targets stays as it was. A
unit left as written, left out, or with no letters is not touched, so a reviewer's edit to a
locked or final passage does not reach the file. A translation the file already held stays as
the tool wrote it unless a person changed its passage, by editing it or with "Use this version
everywhere" from a passage with the same original; then the edit is written with the target's
own codes and the spaces at its ends. Each code comes back as the original wrote it; a token
that isn't the original's, or a repeat, is left out, a pair whose tokens are missing, reversed
or crossing keeps its text without its tags, and a code still missing is added at the end of
the target.

A file uploaded to an earlier version of Coglossa keeps its earlier reading on every new run,
each unit that had a translation left as written: upload it again to have those translations
checked. A file with a document type or entity declaration is refused, as is XLIFF 1.0 or 1.1
and a 2.x file that doesn't name its target language. Coglossa's own XLIFF export is not a
document: it goes back with "Bring back edits from a translation tool", and uploading it as a
new file says so.

### Code and text marked not to translate

Code and text marked not to translate are left as written: a Markdown fenced code block (three
backticks, or three tildes with a language; indented under a list item or inside a `>`
blockquote too), an HTML `<pre>` block, a block whose text is all `<code>` or `<samp>`, and HTML
marked `translate="no"` (or `class="notranslate"`, until a `translate="yes"` inside it) are
never sent to a model and come back unchanged in every export; the review screen says so in
plain words. Key names in `<kbd>` are translated, since they are localised ("Ctrl" is "Strg" in
German). A `<pre>` that holds prose, such as verse, is translated when marked `<pre
translate="yes">`. Code or no-translate text inside a sentence stays part of the sentence, so
the sentence still reads whole, and the `literal_mismatch` check expects it back as written.
Limits: a fence must be closed inside the blockquote it opens in; a fence inside more than 8 `>`
markers, a fence on the same line as a list marker and a code block indented without a fence are
translated as text. A file uploaded to an earlier version of Coglossa keeps its earlier reading, code included,
for every new run: upload it again to have its code left as written.

## Languages

Coglossa translates between any languages your models handle. How far its scores can be
trusted depends on the language, so each language has a reliability tier:

| Tier | Languages |
| --- | --- |
| A | English (`en`), German (`de`), Spanish (`es`), French (`fr`), Italian (`it`), Portuguese (`pt`), Dutch (`nl`), Russian (`ru`), Chinese (`zh`), Japanese (`ja`) |
| B | Arabic (`ar`), Bulgarian (`bg`), Czech (`cs`), Danish (`da`), Greek (`el`), Persian (`fa`), Finnish (`fi`), Hebrew (`he`), Hindi (`hi`), Hungarian (`hu`), Indonesian (`id`), Korean (`ko`), Malay (`ms`), Norwegian Bokmål (`nb`), Norwegian (`no`), Polish (`pl`), Romanian (`ro`), Slovak (`sk`), Swedish (`sv`), Thai (`th`), Turkish (`tr`), Ukrainian (`uk`), Vietnamese (`vi`) |
| C | Every other language, including low-resource languages |

A pair of languages gets the lower tier of the two. Each tier weighs the checks differently and
has its own threshold. The thresholds were calibrated in October 2026 so that each tier flags
about one correct passage in ten; at that rate they caught 86% of the meaning errors planted in
test translations in tier A, 84% in tier B and 68% in tier C, so passages in tier C deserve a
closer look even when they are not flagged.

The tiers are defaults. Check them on your own models with the built-in benchmark, and change
them in `config/tiers.yaml`, for example to move a pair your models are strong on up a tier: see
[Language tiers](../operator-guide.md#language-tiers) and
[Benchmark your models](../operator-guide.md#12-benchmark-your-models) in the operator guide.

The web app shows text in nearly every script in use today without the internet: its fonts
come with it.
