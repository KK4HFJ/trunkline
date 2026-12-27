# Changelog

All notable changes to Trunkline, newest first.

## 1.0.2 (2026-12-27)

- Fixed: the divider between **Name** and **Size** in the file lists couldn't be dragged. Name still takes the spare
  space when the list gets wider or narrower.

## 1.0.1 (2026-12-27)

- Fixed, Windows: **AI setup** could show `.\trunkline-mcp.EXE` instead of the full path. Claude desktop then said
  "trunkline couldn't start. Its command wasn't found." If you saw that, update Trunkline, copy the text from
  **AI setup…** again, and replace the `trunkline` entry in Claude's config with it.

## 1.0.0 (2026-12-25)

The first public release: SSH terminals and a dual-pane file manager in one window, on one login.

- Terminals and file transfer share a single login per server. Stay logged in to several servers, show any two in the
  panes, and copy straight from one to the other.
- Copy, move, rename, delete, zip, encrypt, and extract, on this computer or on a server. Edit a server's file in your
  own editor, and each save goes back.
- The file pane follows `cd` in the terminal. On a Linux server that needs no setup.
- An AI such as Claude can work through it, one approval at a time. Its access is off until you turn it on.
- Installers for Windows and Mac. They aren't signed yet, so the first start brings a warning:
  [how to get past it](https://github.com/KK4HFJ/trunkline#install). On Linux and Raspberry Pi, run it from the source.
- Tested on Windows 11, Linux, and Raspberry Pi 5. A Mac and Windows Server 2022 and 2025 are tested on GitHub's
  machines only. If you use either one, please say how it went.

Since 0.10.0:

- The bar of buttons under the menus is gone, because the menus have everything on it. **Stop AI access** is at the
  bottom of the window while AI access is on.
- The "Split view" checkbox is now **Show below the files**, in the Terminal menu.

## 0.10.0 (2026-12-25)

- A menu bar: **Connections**, **Files**, **Terminal**, **AI**, and **Help**. Connections lists your saved servers, and
  one click connects.
- Fixed: **Pane follows terminal** did nothing on most servers, because their shells don't report their folder. On a
  Linux server Trunkline now looks it up, with no setup. Elsewhere it says so, and offers to add the lines it needs.
- Closing Trunkline no longer asks about a server file once its editor is closed. When it does ask, it names the
  files and says whether every save is on the server.
- An installer for Windows, and disk images for Mac.
- `trunkline --check` tests an installed copy: the window, a terminal, the AI helper, keys, encrypted ZIP files,
  editors, and the password store.
- Fixed on a Windows server: a failed command was reported to an AI as having worked, and quotes were lost where
  PowerShell is the default shell. An AI's commands there now always run in PowerShell.
- Fixed: a delete or copy that finished late could take a pane back to the folder you had just left.
- Tested against Windows Server 2022 and 2025.

## 0.9.0 (2026-12-25)

- **Move to other pane**, on the right-click menu under Copy, and on Ctrl+Shift+Enter or F6. It works between
  this computer and a server, and from one server to another. Each original is removed only after its copy is
  confirmed. If a copy fails, or the file changes meanwhile, the original stays and you are told.
- Fixed: on Windows, double-clicking a text file on your own computer opened Notepad even after you chose another
  editor. Files that belong to another program still open in that program.

## 0.8.2 (2026-12-25)

- On Windows, Trunkline opens in front of your other windows instead of behind them.
- New `CHANGELOG.md` and `AGENTS.md`.

## 0.8.1 (2026-12-25)

- An AI must always ask before it reads files that look like recovery codes, backup codes, or seed
  phrases, such as `github-recovery-codes.txt`. Before, it could read them freely under an open folder.

## 0.8.0 (2026-12-25)

- **Several servers at once.** Each has its own login and its own terminals, with a color and a name on every tab.
- **Either file pane can show this computer or any connected server**, and remembers its last folder on each.
- **Copy straight from one server to another.** The files pass through your computer.
- **AI permissions cover one server.** With several connected, the AI has to say which one it means. A request
  that comes through one server's n8n tunnel asks before it reads anything on another server.
- Fixed: if a login dropped while the Delete question was open, the delete could be applied to a file with the
  same path on your own computer. Delete, rename, and new folder now stay with the computer you were asked about.
- Fixed: extracting a `.tar.gz` on a Python without the tar safety filter (before 3.10.12 and 3.11.4) stopped with
  a confusing error. It now says what is wrong.
- Extracting a tar never writes through a link or makes a link that leads outside, so an older Python with the
  CVE-2025-4517 hole in its own filter is covered too.

## 0.7.0 (2026-12-25)

- **When an AI wants to change a text file, you see the lines that change**, old and new. If the file changes while
  you decide, nothing is written.
- **Double-click a file on the server to open it in your own editor.** Each save goes back to the server. Trunkline
  asks before it replaces a version that someone else changed, and keeps saves made while the connection is down.

## 0.6.1 (2026-12-25)

- **Label** in the Connect box: a name for each server, shown on the tabs and in the site list. Left empty, it
  becomes the server's own name.

## 0.6.0 and earlier

Not published. SSH terminals and a dual-pane file manager on one login, saved sites and key setup, ZIP with
encryption, and AI access with approvals for Claude desktop, Claude Code, and n8n.
