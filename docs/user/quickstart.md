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

If the set has past translations (**Add past translations…** in the set's ⋯ menu), the **Find**
box of a document lists those with the words too, and **Past translations** beside a term of the
guide shows how it was translated before. Looking them up changes nothing in the guide.

## Download the result

**Download** gives the translation as a web page, a Word file, or a side-by-side Word file with
the reviewer's notes. A Word file also comes back as **Same file (Word)**: the original, with its
pictures, page setup and styles, and the translation in place of its text (see
[Word](formats-and-languages.md#word) for what keeps its original words). A PowerPoint, Excel,
OpenDocument, subtitle, app text or XLIFF file comes back as the same file too. A recording's
translation downloads as a subtitle file, SRT or WebVTT. A translation memory (TMX), of every
passage or only the ones a person checked, takes the translation to other translation tools.

## When the original changes

If a file changes after you have checked its translation, you don't have to start again. Open the
file's **⋯** menu, choose **Add a new version…** and give Coglossa the changed file. It is
translated into every language the file is in, and the earlier version stays as it is.

A passage is kept, with its text, its scores and its notes, only when a person checked it in the
earlier version, its original hasn't changed, and it still follows the translation guide.
Everything else is translated and checked as usual. So a passage you had checked can be
translated again: when its original changed, even by one comma, when it moved to another place in
the file, or when the guide locks a term it doesn't use or says to avoid one it does. Nothing is
kept in a language whose earlier version has no finished translation, so let that finish first.

The file's page says how many passages were kept, how many were translated, and how many of the
earlier version's were removed or changed, and lists those. A kept passage says "Carried over from
version 1" (or the version it comes from), and which version its scores are from. In the
spreadsheets (CSV) administrators download, the `carried_over` column says which passages were
kept and not checked again (the review summary), or how many were kept (the quality scorecard).

If you added the wrong file, open it, choose **Remove this version…** in its **⋯** menu and
confirm. That deletes the version: its file, its translation in every language and every review
decision made in it. It can't be undone. The version before it is the newest again, with the
passages you had checked, so you can add the right file. Only the newest version can be removed,
never the first one. A language you added while the removed version was the newest goes with it.
To get it back, open the file in that language and translate it from there, or use
**Translate into another language…** when no other file of the set is in that language.

A file has one next version: add the one after that to the newest version. Files of existing
translations (TMX, CSV, Excel) and XLIFF files can't have versions. On the computer that runs
Coglossa, `coglossa new-version RUN_ID FILE` in the `api` container does the same; the
[operator guide](../operator-guide.md#a-new-version-of-a-file) has the details.

## Already have a translation?

**Check a translation**, on the same page as **New translation**, checks a translation made
elsewhere, by a contractor, another team or an older tool: a TMX file, or a CSV or Excel file
with the original in the first column and the translation in the second. Each pair gets the same
scores and flags as a passage Coglossa translated, and nothing is changed.
