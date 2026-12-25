<img src="trunkline/assets/icon.svg" width="96" alt="">

# Trunkline

**SSH terminals and file transfer in one window, on one login. For Windows, Mac, and Linux.**

Trunkline puts a dual-pane file manager and tabbed terminals, local and remote, on a single SSH login. Copy files both ways, zip and encrypt them, and let an AI help, with your approval.

![Trunkline with files on this computer on the left, files on a Raspberry Pi on the right, and the Pi's terminal below](docs/trunkline.png)

> **Status:** tested on Windows 11, Linux, and Raspberry Pi 5. Two things should work but are untested: running it on a Mac, and connecting to a Windows server. If you try either one, please open an issue with your system version and what happened.

## Install and run

Needs Python 3.10 or newer. Download this repository (green **Code** button, **Download ZIP**), extract it, and open a terminal in that folder:

**Windows (PowerShell)**

    py -m venv .venv
    .venv\Scripts\pip install .
    .venv\Scripts\trunkline

**Linux and macOS**

    python3 -m venv .venv
    .venv/bin/pip install .
    .venv/bin/trunkline

On Debian, Ubuntu, or Raspberry Pi OS, `sudo apt install python3-venv libxcb-cursor0` first.

**Raspberry Pi 5:** tested on the stock desktop with its 16K-page kernel. If the terminal stays blank on yours, try `QTWEBENGINE_CHROMIUM_FLAGS="--disable-gpu" .venv/bin/trunkline`, and please open an issue.

**Start it from a menu:** run `trunkline --shortcut` once, with the same path as above. It adds Trunkline to the Start menu on Windows or the app menu on Linux.

## Using it

| Key (in a file pane) | Does |
|---|---|
| Ctrl+Enter or F5 | Copy the selection to the other pane |
| Ctrl+C / Ctrl+V | Copy and paste files, also with Explorer or Finder for local files |
| F2 / F7 / Del | Rename / new folder / delete |
| Backspace / Ctrl+R | Up one folder / refresh |

- **Label** in the Connect box is only a label for the tabs and the site list. Trunkline never tries to connect to it; it always connects to **Host or IP address**. Left empty, the server's own name is shown.
- Drag between panes, or drag in from Explorer, Finder, or your Linux file manager.
- Right-click for Compress or encrypt, Extract, and Open terminal here.
- **+** at the right of the tabs opens another terminal, local or remote. All remote ones share the login.
- **Split view** on: files above, terminals below. Off: Files is a tab like the others.
- Ctrl+PgUp and Ctrl+PgDown step through the tabs. Ctrl+Shift+T opens another terminal like the current one.
- Typing `exit` in the last remote terminal logs out. Closing its tab does not.
- In the terminal, selecting copies and right-click pastes, as in PuTTY. Ctrl+Shift+C and Ctrl+Shift+V also work.
- Ctrl+C on a file, then paste in a terminal, types its quoted path.
- Shift+Enter sends Esc+Enter, which programs such as Claude Code read as a new line.
- Double-click a file on the server, or right-click and choose **Edit**, to open it in your own editor. See below.
- Local deletes go to the trash. Deletes on the server are permanent, and you are asked first.

## Editing a file on the server

Double-click it. Trunkline fetches a copy, opens it in your editor, and sends it back each time you save.

- With more than one editor installed, Trunkline asks once which to use. Right-click and **Choose editor…** changes it.
- **Editing 1 file** at the bottom of the window lists what is open. Choose **Done editing** there to remove the copy.
- If the server's file changed after you opened it, Trunkline asks before replacing it.
- If the connection is down, your save waits on this computer and goes up when you connect to that server again.
- A server file never runs as a program. Text opens in the editor, and pictures and PDFs open in your usual viewer. Copy anything else to your computer first.
- You need permission to write in the file's folder. Trunkline does not use `sudo`.

## Make the file pane follow `cd`

The server's shell has to report its folder. For bash, add this to `~/.bashrc` on the server:

    PROMPT_COMMAND='printf "\e]7;file://%s%s\a" "$HOSTNAME" "${PWD// /%20}"'"${PROMPT_COMMAND:+;$PROMPT_COMMAND}"

## Connecting to a Windows computer

Windows includes an SSH server, turned off by default. In an administrator PowerShell on that computer:

    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
    Start-Service sshd
    Set-Service sshd -StartupType Automatic

- **Windows 10 (1809 or later), 11, Server 2019, Server 2022:** all three lines.
- **Server 2025:** already installed, so skip the first line.
- **Server 2016 and older:** not built in. Microsoft's Win32-OpenSSH release on GitHub is the usual route.

The terminal opens in `cmd`. To get PowerShell instead:

    New-ItemProperty -Path HKLM:\SOFTWARE\OpenSSH -Name DefaultShell -PropertyType String -Force -Value C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe

## Letting an AI use it

**AI setup…** shows what to paste for Claude desktop, Claude Code, or n8n. **AI access** turns it on, and it is off whenever Trunkline starts or the connection changes.

| The AI wants to | What happens |
|---|---|
| List or read under a folder that a pane shows | Allowed |
| Read anywhere else, or anything that looks like a key or password | Asks every time |
| Write, copy, or run a command | Asks; you can allow that kind for the session |

- When it wants to change a text file, you see the lines that change, old and new.
- "For this session" on a command covers **any** command on that computer. Use it only while you are watching.
- Anything that comes through the n8n tunnel asks before it reads files on this computer, even in open folders.
- The AI's own tab shows what it did. `~/.trunkline/ai-log.jsonl` keeps a record.
- **Stop AI access** ends its running commands and copies, and refuses what is waiting.
- The name shown in a request is what the AI app calls itself. Trunkline can't check it.
- The secret-file check goes by file name. A secret in an ordinary file such as `notes.txt` is not caught.
- It listens only on this computer, port 47321. To change the token, delete `~/.trunkline/ai.json` and redo the n8n setup.

### n8n on a server or a Raspberry Pi

Trunkline can carry n8n's requests back through the SSH login. Nothing is opened on your computer. The server must run ordinary OpenSSH; Tailscale's own SSH is not enough.

1. On the server, let a tunnel use a private address (not needed if n8n runs outside Docker):

       echo 'GatewayPorts clientspecified' | sudo tee /etc/ssh/sshd_config.d/20-trunkline.conf
       sudo sshd -t && sudo systemctl reload ssh

2. If the server runs `ufw`, let its Docker networks in:

       sudo ufw allow from 172.16.0.0/12 to 172.17.0.1 port 47321 proto tcp

3. Connect Trunkline to the server, open **AI setup…**, choose **n8n on the server**, and tick the box.
4. Turn on **AI access**. The light at the bottom should say "with tunnel".
5. Put the endpoint and token in n8n's MCP Client Tool node.

Trunkline closes the tunnel if the server would open the port to every network it is on. The tunnel works only while Trunkline is connected and AI access is on.

## Where things are kept

- `~/.trunkline/sites.json`: host, port, user, and key file path. No passwords.
- `~/.trunkline/known_hosts`: server keys you have trusted.
- `~/.ssh/trunkline_ed25519`: this computer's key, if you set up key login.
- `~/.trunkline/edit`: copies of server files you are editing. They are removed when you finish or close Trunkline, except for changes that never reached the server.
- Passwords: Windows Credential Manager, macOS Keychain, or the Linux keyring.

To take a key off a server, delete the line ending in `trunkline@<this computer>` from its `authorized_keys`.

## Not there yet

Two servers at once, one-time codes at login, and tar.gz on a Windows server.

## Tests

A quick check of your own computer. It needs no SSH server or admin rights, and it doesn't touch your saved sites, passwords, or settings:

    pip install ".[test]"
    python -m pytest tests -v

As root on Linux, with `openssh-server`, `7zip`, and `xvfb` installed, the same command runs the full set against a real SSH server.

## License

MIT. See `LICENSE`. xterm.js is bundled, also under MIT. See `trunkline/assets/XTERM-LICENSE`.
