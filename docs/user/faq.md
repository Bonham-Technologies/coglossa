# Questions about Coglossa

## Does Coglossa need the internet?

No. It installs from one offline bundle and runs on one Linux computer with Docker. You build
the bundle once on a computer that has internet access and carry it in. Once installed,
Coglossa sends nothing outside that computer except requests to the model servers you
configure. See [Offline install](offline-install.md).

## Which AI models does it use?

Yours. Coglossa works with any model server that speaks the OpenAI-compatible API, such as vLLM,
Ollama, TGI, the llama.cpp server or LM Studio, and you choose which model does each job: the
two translators, the reviewer, the guide builder, and the optional judge, back-translator, picture
reader (for scans, pictures of text and the pictures inside Word, PowerPoint and PDF files) and
speech model. See [Your model servers](model-servers.md).

## Does it need a graphics card?

Coglossa itself doesn't. Its scorer runs on the processor of a computer with at least 16 GB of
memory, or faster on an NVIDIA graphics card with at least 24 GB of memory. The model servers are
yours, and need whatever your models need.

## Where do my documents go?

They stay on the computer that runs Coglossa, in its database and its files volume. The only
text that leaves that computer goes to your own model servers, to be translated and checked.

## How does it know which passages to check?

Two translators render every passage, a reviewer settles their differences, and independent
checks score the result: a judge looks for errors, a back-translation shows whether the meaning
survived, a scorer rates the quality, and exact checks compare numbers, links, names and terms.
A passage that falls short is flagged, with the reason in plain words.

## How far can I trust the scores?

Scores are more trustworthy in some languages than others, so each language has a reliability
tier. The thresholds were calibrated in October 2026 so that each tier flags about one correct
passage in ten. At that rate they caught 86% of the meaning errors planted in test translations
in tier A, 84% in tier B and 68% in tier C, so passages in tier C deserve a closer look even when
they are not flagged. The
operator guide's [Benchmark your models](../operator-guide.md#12-benchmark-your-models) section
shows how to measure this on your own models and languages. See
[Formats and languages](formats-and-languages.md) for the tiers.

## Which files and languages does it translate?

Word, PowerPoint, Excel, OpenDocument, PDF, HTML, EPUB, plain text and Markdown, subtitles, app
text files, translation tools' XLIFF files and recordings of speech (with a speech model),
between any languages your models handle. See
[Formats and languages](formats-and-languages.md).

## Can I get my Word file back as the same file?

Yes. Choose **Same file (Word)** in the Download menu: the original file with the translation
written back into it. Its pictures, page setup and styles stay as they were. A few kinds of
paragraph, such as one with a page number or a tracked change, keep their original words, and the
translation's notices name them. See [Word](formats-and-languages.md#word).

## What if the original changes after we checked the translation?

Choose **Add a new version…** in the file's **⋯** menu. Passages a person checked are kept when
their original hasn't changed and they still follow the translation guide, and the rest is
translated. If you add the wrong file, **Remove this version…** in the same menu takes it out again.
See [When the original changes](quickstart.md#when-the-original-changes).

## Can several people use it?

Yes. Behind your own sign-in proxy, people see the translations of their teams. Without one,
everyone on the network sees everything. The operator guide's
[Users, access and the reverse proxy](../operator-guide.md#6-users-access-and-the-reverse-proxy)
section sets it up.

## How do I try it before I connect my models?

Run the demo, which uses synthetic models: see [Install](install.md#try-it-without-model-servers).
There is also a hosted preview for demonstrations, with accounts by invitation. It uses hosted
models, so it is not the offline setup. To ask for an account, write to
[support@bonham.tech](mailto:support@bonham.tech).

## How do I upgrade?

Back up with `./backup.sh`, build the new release's bundle, unpack it beside the old one, copy
your settings and `.env` across, stop the old version and install the new one. The operator
guide's [Upgrades](../operator-guide.md#10-upgrades) section has the steps.

## What licence is it under?

Coglossa is licensed under the Apache License 2.0. The source is on
[GitHub](https://github.com/Bonham-Technologies/coglossa).

## Something went wrong. Where do I start?

Run `docker compose exec api coglossa doctor`. It checks the whole installation, from each model
server to the database, and explains how to fix anything it finds. The operator guide's
[Troubleshooting](../operator-guide.md#11-troubleshooting) section covers the rest. Questions and
security reports: [support@bonham.tech](mailto:support@bonham.tech).
