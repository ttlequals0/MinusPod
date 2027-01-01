# Docker Desktop on Windows and macOS

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)

---

This guide runs MinusPod on a Windows or Mac computer with Docker Desktop. No Docker knowledge is required: copy a few commands and open a web page.

## Contents

- [What you need](#what-you-need)
- [Install Docker Desktop](#install-docker-desktop)
- [Set up the folder and start MinusPod](#set-up-the-folder-and-start-minuspod)
- [Open MinusPod and add a feed](#open-minuspod-and-add-a-feed)
- [Listen on your phone](#listen-on-your-phone)
- [Day to day](#day-to-day)
- [NVIDIA GPU on Windows (optional)](#nvidia-gpu-on-windows-optional)
- [Advanced setup](#advanced-setup)
- [Troubleshooting](#troubleshooting)

## What you need

- Windows 10 or 11, or a Mac with an Intel or Apple Silicon chip.
- At least 8 GB of RAM. This is the application minimum in [Installation](installation.md#requirements). Longer episodes require more.
- One of the following for ad detection:
  - An API key from Anthropic or [OpenRouter](https://openrouter.ai). You enter it in MinusPod after the first start.
  - No LLM at all. Choose None in Settings. A fresh install then finds little on a regular podcast feed until you mark ads, so choose a provider unless you follow only YouTube feeds. See [Choose a setup](installation.md#choose-a-setup) and [Without an LLM](installation.md#without-an-llm).

## Install Docker Desktop

1. Download Docker Desktop from the official page and run the installer:
   - Windows: [Install Docker Desktop on Windows](https://docs.docker.com/desktop/setup/install/windows-install/)
   - Mac: [Install Docker Desktop on Mac](https://docs.docker.com/desktop/setup/install/mac-install/)
2. On a Mac, select the download that matches your chip (Apple menu > About This Mac shows it).
3. On Windows, the installer sets up the WSL 2 backend automatically.
4. If the installer prompts for it, restart the computer. Then start Docker Desktop and wait until it indicates that it is running.

Verify that it works. Open PowerShell on Windows, or Terminal on a Mac, and run:

```bash
docker --version
docker compose version
```

Both commands print a version. If either fails, Docker Desktop is not yet running.

## Set up the folder and start MinusPod

On an Apple Silicon Mac, the [macOS app](installation.md#macos-app) requires no Docker and is the simpler setup. With Docker Desktop, use the CPU image. It runs on Windows and on both types of Mac, natively as arm64 on Apple Silicon. Docker Desktop on a Mac cannot pass the Mac GPU to a container, so transcription runs on the CPU there. For faster transcription, use a remote Whisper server. See [Remote Whisper APIs](transcription.md#remote-whisper-apis). On Apple Silicon, an untested option is a Parakeet server running on the Mac itself. See [MinusPod on Apple Silicon](apple-silicon.md).

The setup creates a folder with a `data` folder in it, then downloads the compose file. The password, feed address, and encryption key are all set in the browser afterward. To configure MinusPod with environment variables instead, see [Advanced setup](#advanced-setup).

### Windows (PowerShell)

Open PowerShell from the Start menu and run the following commands there, one block at a time.

If you would rather use a WSL shell such as Ubuntu, see [Using a WSL shell instead](#using-a-wsl-shell-instead).

```powershell
mkdir minuspod
cd minuspod
mkdir data
```

Download the compose file and start MinusPod. Type `curl.exe` with the `.exe`. Plain `curl` in Windows PowerShell is a different command, and the line below fails with it.

```powershell
curl.exe -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.cpu.yml
docker compose -f docker-compose.cpu.yml up -d
```

### Using a WSL shell instead

PowerShell is the path this guide assumes. A WSL distro such as Ubuntu works as well, with the following points:

- A WSL distro has no `docker` command until WSL integration is enabled for it. In Docker Desktop, open Settings > Resources > WSL integration, switch the distro on, press Apply & restart, then open a new terminal. `docker version` showing both Client and Server confirms it.
- WSL has its own filesystem. A `minuspod` folder created in the Ubuntu home directory is a different folder from `C:\Users\<you>\minuspod`. The Windows folder is reachable from WSL as `/mnt/c/Users/<you>/minuspod`. The `docker-compose.cpu.yml` and `data` folder that the container uses are the ones in the folder where you ran `docker compose ... up -d`.
- Pick one shell and one folder and stay with them. Compose names the project after the folder by default and reads `./data` relative to the compose file. Running `up -d` from a second folder that is also called `minuspod` replaces the running container with one that mounts that folder's `data`, which looks like an empty install. Nothing is deleted: the original `data` folder is still where it was. Run `up -d` from the original folder to restore it.
- The web page is at `http://localhost:8000/ui/` in a Windows browser either way.

### macOS (Terminal)

Open Terminal from Applications > Utilities.

```bash
mkdir minuspod
cd minuspod
mkdir data

curl -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.cpu.yml
docker compose -f docker-compose.cpu.yml up -d
```

The first start downloads the image, about 3 GB. Wait for the command to finish, then allow a minute for MinusPod to become ready.

## Open MinusPod and add a feed

Watch setup start to finish, including the AdSieve choice. The portrait cut and the file are listed in [Videos](videos/README.md).

https://github.com/user-attachments/assets/bdb0133e-22d5-42e4-a01c-780dd54597bb

1. Open [http://localhost:8000/ui/](http://localhost:8000/ui/) in a browser on the same computer and choose an application password. MinusPod rejects protected access until you do.
2. In the **Feed access** step, choose **Local network only** and confirm the feed address (for this computer, `http://localhost:8000`). Then save the encryption key shown. It is required to restore an encrypted database backup.
3. Choose an AI provider and model under Settings > AI and transcription. Choose None to run without an LLM.
4. Add a feed. Use the search in Add feed or paste an RSS address. [Finding feeds and usage](feeds-and-usage.md) covers both.
5. Copy the MinusPod feed address shown for that feed. Paste it into your podcast app rather than the original address.

## Listen on your phone

A podcast app on your phone must reach the computer by its home-network address, not `localhost`.

This works only with an app that fetches feeds from the phone. [Local access](security-and-storage.md#local-access) lists which apps do.

1. Find the computer's address on your network.
   - Windows: run `ipconfig` and read the IPv4 Address of your Wi-Fi or Ethernet adapter.
   - Mac: open System Settings > Network, choose your connection, and read the IP address.
2. In MinusPod, open Settings and find Feed address. Change it to that address with the port, for example, `http://192.168.1.50:8000`, and save. This is the public address that MinusPod writes into the feeds that it generates. The change applies without a restart.
3. Copy the feed address again from the web page and add it to the podcast app. Feeds that you copied before use the old address.

If feeds stop working after a restart, the router may have assigned a new address. Reserve a fixed address in the router. Changing the feed address later may make subscribers see a feed as new ([Deployment](DEPLOYMENT.md#sub-path-hosting)).

The port is open to your entire network by default, so set the application password. Read [Security and storage](security-and-storage.md) before you access MinusPod from outside your home.

## Day to day

| Task | How |
|---|---|
| Stop | In Docker Desktop, open Containers and press Stop. Or run `docker compose -f docker-compose.cpu.yml down` in the `minuspod` folder. |
| Start | Press Start in Containers, or run `docker compose -f docker-compose.cpu.yml up -d`. |
| After a restart | The compose file sets `restart: unless-stopped`, so MinusPod starts again whenever Docker Desktop starts. |
| Logs | In Containers, click the MinusPod container and open Logs. Or run `docker compose -f docker-compose.cpu.yml logs --tail 100`. |
| Update | Run the two commands below. |

Take a backup before you update. Database changes are applied on start. [Deployment](DEPLOYMENT.md) includes the update notes.

```bash
docker compose -f docker-compose.cpu.yml pull
docker compose -f docker-compose.cpu.yml up -d
```

Your data is stored in the `data` folder alongside the compose file. It contains the database, episodes, artwork, and settings. To back it up, stop MinusPod and copy the entire folder. You can also enable scheduled backups in Settings > Data and security > Scheduled backups. See [Security and storage](security-and-storage.md#scheduled-database-backups).

## NVIDIA GPU on Windows (optional)

An NVIDIA GPU speeds up local transcription but is not required. Docker Desktop supports GPUs with the WSL 2 backend and a current NVIDIA driver. Follow [GPU support in Docker Desktop](https://docs.docker.com/desktop/features/gpu/) for the requirements.

When Docker can see the GPU, use `docker-compose.yml` in place of `docker-compose.cpu.yml`. It pulls the GPU image (amd64 only) and requests one NVIDIA GPU from Docker.

```powershell
docker compose -f docker-compose.cpu.yml down
curl.exe -fsSLO https://raw.githubusercontent.com/ttlequals0/MinusPod/main/docker-compose.yml
docker compose up -d
```

The GPU image uses the same `data` folder (and the same `.env`, if you use one). It is about 8 GB. There is no GPU path for Macs, so use the CPU image there.

## Advanced setup

A `.env` file alongside the compose file sets values from outside the app, and a value set there takes precedence over the same setting in the app. Create it before the first start, or add it later and run `docker compose -f docker-compose.cpu.yml up -d` again (`restart` retains the old values). [Installation](installation.md#advanced-setup) and [Environment variables](environment-variables.md) list what you can set.

- Replace `your-key-here` with your API key.
- Replace `long-random-string-you-will-not-lose` with a long random phrase of your own and keep a copy somewhere safe. It encrypts the provider keys that you save in MinusPod, and restoring an encrypted backup requires the same phrase. Without it, MinusPod generates its own key and displays it to you during setup.
- To run without an LLM, remove the `ANTHROPIC_API_KEY` and `OPENAI_MODEL` lines and add `LLM_PROVIDER=none`.
- If the setup page prompts for a setup token, or you want one on a trusted network, see [Setup token](installation.md#setup-token).
- If you set `BASE_URL`, the Feed address field in Settings is locked. Change `BASE_URL` in `.env` instead, then run `docker compose -f docker-compose.cpu.yml up -d`.

On Windows (PowerShell), this command writes plain ASCII text, which Docker reads correctly:

```powershell
@"
ANTHROPIC_API_KEY=your-key-here
BASE_URL=http://localhost:8000
MINUSPOD_MASTER_PASSPHRASE=long-random-string-you-will-not-lose
OPENAI_MODEL=claude-haiku-4-5
"@ | Set-Content -Encoding ascii .env
```

If you prefer Notepad, choose Save as, set "Save as type" to All files, and type `.env` as the name. Notepad otherwise saves `.env.txt`, which Docker ignores. Verify with `dir -Force`.

On macOS (Terminal):

```bash
cat > .env << EOF
ANTHROPIC_API_KEY=your-key-here
BASE_URL=http://localhost:8000
MINUSPOD_MASTER_PASSPHRASE=long-random-string-you-will-not-lose
OPENAI_MODEL=claude-haiku-4-5
EOF
```

## Troubleshooting

| Problem | Fix |
|---|---|
| Port 8000 is in use or "port is already allocated" | Another program uses port 8000. Stop it, or set `MINUSPOD_PORT=8001` in `.env` and open `http://localhost:8001/ui/`. Change the feed address (Settings, or `BASE_URL` in `.env`) to the same port. |
| Settings in `.env` are ignored on Windows | The file may be named `.env.txt`. Run `dir -Force`, then `Rename-Item .env.txt .env`. After editing `.env`, run `docker compose -f docker-compose.cpu.yml up -d`; `restart` retains the old values. |
| "The command 'docker' could not be found in this WSL 2 distro" | You ran the commands in a WSL shell. Run them in PowerShell. Alternatively, enable WSL integration for that distro under Docker Desktop > Settings > Resources > WSL integration, press Apply & restart, and open a new terminal. |
| Cannot get past the setup screen | See [Cannot get past the setup screen](troubleshooting.md#cannot-get-past-the-setup-screen). |
| "no such file or directory" or "no configuration file provided" | Run the command from the `minuspod` folder that contains `docker-compose.cpu.yml`. Use `dir` (Windows) or `ls` (Mac) to check. Download the file again if it is missing. |
| The page does not load | Docker Desktop must be running. Give MinusPod a minute after the start, then read the logs. |
| Feeds stop working when the computer sleeps | MinusPod serves feeds and audio from your computer. When it sleeps or Docker Desktop is closed, podcast apps cannot fetch episodes. Change the power settings, or run MinusPod on a machine that remains on. |
| Transcription is slow | The CPU image transcribes on the processor, with the `tiny` Whisper model by default. On an Apple Silicon Mac, the GPU is not used inside Docker. A remote backend can take this work off your computer. See [Remote Whisper APIs](transcription.md#remote-whisper-apis), or on a Mac [MinusPod on Apple Silicon](apple-silicon.md). |
| An episode fails with a model or key error | Verify the key in `.env` and the model under Settings > AI and transcription. See [LLM providers](llm-providers.md). |

More help is available in [Deployment](DEPLOYMENT.md) and the [Docker Desktop documentation](https://docs.docker.com/desktop/).
