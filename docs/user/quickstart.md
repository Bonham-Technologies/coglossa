# Translate your first document

Once Coglossa is running ([Install](install.md)), open `http://<host>:8080` in a browser. With
the demo, every screen works, but the translations are placeholders; with your own model servers
([Your model servers](model-servers.md)), they are real.

## Start a translation

1. Choose **New translation**.
2. Under **Files**, drop one or more files on the page, or click to choose them. You can also
   paste text under **Paste text**. [Formats and languages](formats-and-languages.md) lists the
   files Coglossa reads.
3. Under **To**, choose the language to translate into. **From** is set to
   **Detect automatically**; choose the language yourself if you know it.
4. Choose **Translate**.

The files you add together make one translation, with one translation guide, so names and terms
come out the same in every file. Each file gets a tab of its own.

## Watch it work

The translation's page shows each step live: Coglossa reads the document, builds the translation
guide, has two translators render every passage, has a reviewer settle their differences, and
checks the result. For a long document it may stop once the guide is built and wait for you:
**Continue as is**, or **Look at the guide first** to correct names and terms before the
translation starts.

When it finishes, the page says in plain words how it went, and how many passages are worth a
look before you download.

## Check the passages it flags

The original and the translation stand side by side. A flagged passage says why, in plain
words: the meaning may have shifted, a number differs, the translation doesn't follow your
guide. Choose **Next to check →** to go from one flagged passage to the next. On each one you
can:

- choose **Edit** and change the translation;
- choose **Pick a better version**, to use another translator's version instead;
- choose **It's fine**, to mark the passage checked and move on;
- use **Always translate** to fix how a name or a term is translated, everywhere in the
  translation.

The **Translation guide** holds the names, terms and style the translation follows. After you edit
it, choose **Update the translations** to bring the finished translations in line with it.

## Download the result

**Download** gives the translation as a web page, a Word file, or a side-by-side Word file with
the reviewer's notes. A PowerPoint, Excel, OpenDocument, subtitle, app text or XLIFF file also
comes back as the same file, translated. A recording's translation downloads as a subtitle
file, SRT or WebVTT. A translation memory (TMX), of every passage or only the ones a person
checked, takes the translation to other translation tools.

## Already have a translation?

**Check a translation**, on the same page as **New translation**, checks a translation made
elsewhere, by a contractor, another team or an older tool: a TMX file, or a CSV or Excel file
with the original in the first column and the translation in the second. Each pair gets the same
scores and flags as a passage Coglossa translated, and nothing is changed.
