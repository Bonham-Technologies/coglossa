# Coglossa documentation

Coglossa translates documents with a team of AI agents on your own model servers, then shows
which passages a person should check, and why. It runs on one Linux computer with Docker and
never needs the internet, so it also runs on air-gapped networks.

These pages are for the person who installs and runs Coglossa:

- [Install](install.md): what the computer needs, and installing from the offline bundle.
- [Offline install](offline-install.md): getting Coglossa onto a network with no internet
  access.
- [Your model servers](model-servers.md): connecting the OpenAI-compatible model servers that
  Coglossa uses.
- [Your first document](quickstart.md): translating and checking a document in the web app.
- [Formats and languages](formats-and-languages.md): the files Coglossa reads and writes, and
  how far its scores can be trusted in each language.
- [Questions](faq.md): short answers to common questions.

The [operator guide](../operator-guide.md) is the full reference: every setting, users and the
reverse proxy, backups, restore, upgrades, troubleshooting and benchmarking your models. Every
offline bundle has it as `operator-guide.md`, with these pages beside it in `docs/`.
