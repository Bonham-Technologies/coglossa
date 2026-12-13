# Install Coglossa

Coglossa installs from one offline bundle, `coglossa-<version>-linux-amd64.tar`, on a Linux
computer with Docker. Nothing in the bundle reaches the internet. To build the bundle and carry
it onto a network with no internet access, start with [Offline install](offline-install.md).

## What the computer needs

- **System:** Linux on a 64-bit Intel or AMD processor (x86_64), with Docker Engine 24 or newer
  and the Compose plugin 2.24 or newer. Check with `docker compose version`. It also needs bash,
  coreutils and tar.
- **Memory:** at least 16 GB with the scorer on the processor, which is the default; 32 GB to
  run the larger scoring model (MetricX XL) on the processor.
- **Disk:** twice the bundle's size during the install (a bundle with the CUDA scorer is
  roughly 35 GB), plus the images Docker loads from it (about 3 GB with the CPU scorer, about
  12 GB with the CUDA scorer), plus room for your documents and backups.
- **Graphics card (optional):** the scorer runs faster on an NVIDIA graphics card with at least
  24 GB of memory, the NVIDIA driver 525 or newer and the NVIDIA Container Toolkit.
- **Network:** the computer must reach your model servers. It never needs the internet.

The operator guide's [Requirements](../operator-guide.md#2-requirements) section has the
details.

## Install it

1. Check the copy, then unpack it:

   ```sh
   sha256sum -c coglossa-<version>-linux-amd64.tar.sha256
   tar -xf coglossa-<version>-linux-amd64.tar
   cd coglossa-<version>
   ```

2. Run the installer. Add `--gpu` to run the scorer on an NVIDIA graphics card.

   ```sh
   ./install.sh
   ```

   It checks every file against `SHA256SUMS`, loads the images into Docker, and creates
   `config/coglossa.yaml`, `config/tiers.yaml` and `.env`, which holds a random database
   password. It never overwrites them, so it is safe to run again. Keep `.env`: the database
   was created with that password.

3. Edit `config/coglossa.yaml`: your model servers, their models and the model that does each
   job. [Your model servers](model-servers.md) explains each part.

4. Start Coglossa and check it:

   ```sh
   docker compose up -d --wait
   docker compose exec api coglossa doctor
   ```

   Every check in `doctor` must pass. A warning explains itself and says what to do.

5. Open `http://<host>:8080` in a browser and
   [translate your first document](quickstart.md).

The first start of the scorer takes minutes, because it loads its scoring model into memory,
and `up -d --wait` waits for it. On a slow computer it may need more than the 15 minutes it is
given; the operator guide's [Install](../operator-guide.md#3-install) section says how to give
it longer.

## Try it without model servers

The demo replaces the model servers and the scorer with synthetic ones. The translations are
placeholders, but every screen works:

```sh
docker compose -p coglossa-demo -f compose.yaml -f compose.demo.yaml up -d --wait
```

Open `http://<host>:8080`. The demo keeps its data apart from the real installation's. Stop it,
and delete its data, before you start the real installation, because both use port 8080:

```sh
docker compose -p coglossa-demo -f compose.yaml -f compose.demo.yaml down -v
```

## After the install

- **People and teams:** behind your own sign-in proxy, people see the translations of their
  teams; without one, everyone on the network sees everything. The operator guide's
  [Users, access and the reverse proxy](../operator-guide.md#6-users-access-and-the-reverse-proxy)
  section sets it up.
- **Backups and upgrades:** `./backup.sh` saves the database and the uploaded files. The
  operator guide covers [backups](../operator-guide.md#8-backups),
  [restore](../operator-guide.md#9-restore) and [upgrades](../operator-guide.md#10-upgrades).
- **When something goes wrong:** run `doctor` again, then see
  [Troubleshooting](../operator-guide.md#11-troubleshooting) in the operator guide.
