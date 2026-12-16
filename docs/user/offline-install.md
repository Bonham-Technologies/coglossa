# Install Coglossa on an air-gapped network

Coglossa is built for networks with no internet access. Everything it needs comes in one
offline bundle: the app, the scoring service and its models, the database, the scripts for
installing, backing up and restoring, the operator guide, these pages and a test set for
measuring quality. You build the bundle once on a computer that has internet access, carry it
onto the closed network, and install it there.

The bundle is not attached to the release on GitHub: with its scoring models it is far over
GitHub's 2 GB limit for one file. Each release has the source you build it from.

## 1. Get a release's source

On a computer with internet access, get the source of the release you want (the latest is on
[the releases page](https://github.com/Bonham-Technologies/coglossa/releases/latest)) in one of
two ways.

**With git.** Check out the release at its tag:

```sh
git clone --branch v<version> https://github.com/Bonham-Technologies/coglossa.git
cd coglossa
```

From a git checkout, `make bundle` names the bundle after the release's tag, and it refuses a
checkout with uncommitted changes.

**From the source archive.** Each release has the source archive
(`coglossa-<version>-source.tar.gz`), a `SHA256SUMS` file, a list of the packages Coglossa
depends on (an SPDX software bill of materials) and, for each file, a signed record of how
GitHub built it. Download the archive and `SHA256SUMS` from the release into one folder, then,
in a terminal in that folder, check them and unpack the archive:

```sh
sha256sum -c --ignore-missing SHA256SUMS
gh attestation verify coglossa-<version>-source.tar.gz \
  --repo Bonham-Technologies/coglossa
tar -xzf coglossa-<version>-source.tar.gz
cd coglossa-<version>
```

The second command needs the GitHub command-line tool, `gh`, signed in. The same two checks also
work on the bill of materials. They do not cover the "Source code" links GitHub adds to every
release, so download `coglossa-<version>-source.tar.gz`, not those.

An archive has no git history, so `make bundle` names the bundle after the version in the
source, and it does not look for edits: the checks above are what vouch for the files. To give a
build another name, for example a build from files you have changed, run `deploy/bundle.sh`
(the script `make bundle` runs) yourself with `--version` and the name, as well as `--weights`
and the other options the `bundle` target in the `Makefile` passes. Then check the result as
`make bundle` does: `deploy/tests/check-bundle.sh dist/coglossa-<name>-linux-amd64.tar`.

## 2. Build the bundle

Build it on the same connected computer. It needs Docker with internet access, make, Python
3.12 with uv, and git if you used a git checkout. In the checkout or the unpacked archive, run:

```sh
make weights
make flores
make bundle
```

- `make weights` fetches the scoring models once, about 25 GB, into `~/coglossa-weights`.
- `make flores` fetches FLORES-200 once, the test sentences for measuring quality on your own
  models, into `~/coglossa-flores`.
- `make bundle` builds the images, writes `dist/coglossa-<version>-linux-amd64.tar` with its
  `.sha256` file, and checks the result. It needs about 70 GB free in `dist/`. Its scorer is
  built for NVIDIA graphics cards and also runs on the processor; add `SCORER=cpu` to
  `make bundle` for a smaller bundle that runs on the processor only.

## 3. Carry it in and install it

Copy the `.tar` file and its `.sha256` file onto the closed network in the way your site allows,
for example on a removable disk. On the computer that will run Coglossa, check that the copy
arrived whole:

```sh
sha256sum -c coglossa-<version>-linux-amd64.tar.sha256
```

Then follow [Install](install.md) from step 1. `install.sh` checks every file in the bundle
again before it loads anything.

## What stays inside the network

Once installed, Coglossa sends nothing outside the computer except requests to the model servers
you configure. Your documents, translations and reviews stay in its database and its files
volume on that computer. The web app needs nothing from the internet either: its fonts come with
it, for nearly every script in use today.

Upgrades work the same way: build the new release's bundle on the connected computer, carry it
in, and follow [Upgrades](../operator-guide.md#10-upgrades) in the operator guide.
