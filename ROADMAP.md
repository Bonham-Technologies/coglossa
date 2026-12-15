# Coglossa roadmap

What we're working on, in plain words. Updated by the project's maintainers; last refreshed 2026-12-12.

## Now

- Translate an XLIFF file from a translation tool (XLIFF 1.2 or 2.x) and give it back filled in.
- Score the translations such a file already holds, not just keep them.
- Use different models for different language pairs, for any role.
- Translate the alt text on pictures in Word, PowerPoint, Excel and OpenDocument files.

## Next

- Translate chart titles, axis labels and SmartArt text, then comments and slide and sheet headers and footers.
- Translate audio recordings: transcribe them with your own speech model, then translate them as subtitles.
- Mark OpenDocument downloads right-to-left for Arabic, Hebrew and similar languages.
- A "Use this translation" button when a passage has an exact past approved translation.
- Check that plural and select messages in software string files keep their keywords.
- Keyboard and layout polish: a skip link, one tab stop for the passage table, a review summary that fits a phone, and tidier Settings.
- Compress the web app and reports when the browser asks for it.
- Plain words in XLIFF notes, and code kept as written marked "don't translate".
- Browser tests for the XLIFF round trip and the subtitle and same-format downloads.

## Recently shipped

- v0.1.1, with a software bill of materials built from the tagged code and one version across every package.
- Reuse past approved translations: import a translation memory (TMX) and give translators the closest matches.
- Check a translation made elsewhere: upload paired files and get the same scores and flags.
- Translate OpenDocument files (.odt, .ods, .odp) and software string files (JSON, RESX) in their own format.
- Read scanned PDFs and pictures of text with your own vision model.
- An optional step that fixes what the checker found, kept only when it checks out better.
- New flags: terms the guide says to avoid, subtitles too long to read in time, and passages where a model answered instead of translating.
- A quality scorecard per file and per set, with a CSV download and the same table in the benchmark.
- Download a guide's terms and names as a CSV or TBX glossary.
- Find a word or phrase across a file or a whole set.
- Dedicated translation models such as TranslateGemma can take a translator seat.
- Say when part of a file is in another language.
- Clearer messages: why an unreadable file failed, a warning when an edit loses formatting, and how many passages are left to check on each file's tab.
- A setting to turn off the single-letter shortcuts.
- coglossa.tech links the latest release and how to check it.
