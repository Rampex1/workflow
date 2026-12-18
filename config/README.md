# config

My terminal setup: Rex (desktop app) → Neovim (LazyVim), all on Catppuccin Mocha. Ghostty is the plain terminal. Herdr and tmux configs are kept for reference; neither auto-starts.

**Moved:** Neovim, Ghostty and nightsky now live in the workspace repo (`workspace/config/`); their sections below are kept for reference.

**Archived:** the Rex, Herdr and tmux setups now live in `archive/`, since the Workspace app replaced them. Paths below that start with `rex/`, `herdr/` or `tmux/` are under `archive/`.

Migrating to a new machine or tool? Give [`SETUP-PROMPT.md`](SETUP-PROMPT.md) to an AI assistant: it describes the whole setup and the reasons behind it.

| Folder       | Goes to                  |
| ------------ | ------------------------ |
| `archive/rex/`   | `~/.config/rex/` (`init.lua`; `settings.sh` is run, not copied) |
| `archive/herdr/` | `~/.config/herdr-app/` (legacy) |
| `nvim/`      | `~/.config/nvim/`        |
| `ghostty/`   | `~/.config/ghostty/`     |
| `archive/tmux/`  | `~/.config/tmux/` (legacy) |
| `nightsky/`  | `~/.local/bin/nightsky` (symlink), plus a Claude Code Stop hook |

## Install

```sh
xcode-select --install   # git + C compiler (treesitter)
brew install neovim node ripgrep fd lazygit
brew install --cask ghostty
# Rex app: https://www.superlogical.com/rex/docs/installation

# from this folder
cp -R ghostty nvim ~/.config/
mkdir -p ~/.config/rex && cp rex/init.lua ~/.config/rex/ && rex config reload
# Rex > Settings > General > Remote Control on, then:
rex/settings.sh   # theme, font, glass, Option as Alt
mkdir -p ~/.local/bin && ln -sf "$PWD/nightsky/nightsky" ~/.local/bin/nightsky   # symlink: edits here apply right away
```

For nightsky's list of finished Claude sessions, add this to the `hooks` of the `Stop` entry in `~/.claude/settings.json`:

```json
{ "type": "command", "command": "\"$HOME/.local/bin/nightsky\" --notify 2>/dev/null || true", "timeout": 5 }
```

Open `nvim` once and lazy.nvim installs the plugins pinned in `lazy-lock.json`.

To pull changes back from this machine:

```sh
rsync -a --delete --exclude .DS_Store ~/.config/nvim/ nvim/
cp ~/.config/rex/init.lua rex/
```

## Rex app

- `init.lua`: all key bindings (below). Herdr spaces are Rex sessions; tabs and panes are the same.
- `settings.sh`: the settings Rex keeps in the app rather than a file: official Catppuccin Mocha (imported from `Catppuccin Mocha Official`, the same palette as Herdr's theme), dark, sidebar and window tinted with the theme, blue edge on the focused pane, unfocused panes dimmed text only, Glass style with glass panes (the blurred see-through look; needs macOS 26, skipped before that), JetBrainsMono Nerd Font Mono 18, ligatures off, Option sends Alt, key sequence hints on, and the sidebar on the left (sessions and their tabs, agent status on each tab; `Cmd-.` shows Activity grouped by session).
- Ctrl-h/j/k/l is a Lua function in `init.lua`: it asks Rex what's in front of the focused pane and lets vim/nvim/fzf have the key, otherwise moves pane.
- Code files open in nvim in Rex, not Cursor: clicking a link to a file (or double-clicking one in Finder) opens it in a new pane beside the one you're in, which closes when you quit nvim. Rex has no setting for this (it hands file links to macOS), so `Rex nvim.app` is made the default app for code types and runs `rex/rex-open`. Set up:

  ```sh
  # from this folder
  app=~/Applications/"Rex nvim.app"
  osacompile -o "$app" rex/rex-nvim.applescript
  p="$app/Contents/Info.plist"
  /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier local.rex-nvim" -c "Add :CFBundleDocumentTypes array" \
    -c "Add :CFBundleDocumentTypes:0 dict" -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Editor" \
    -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Alternate" -c "Add :CFBundleDocumentTypes:0:LSItemContentTypes array" \
    -c "Add :CFBundleDocumentTypes:0:LSItemContentTypes:0 string public.data" "$p"
  codesign --force --deep --sign - "$app"   # editing Info.plist breaks the signature
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app"
  brew install duti
  for e in md markdown ts tsx js jsx mjs py lua swift toml yaml yml json sh zsh bash css scss go rs c h cpp hpp java kt rb sql vue svelte; do
    duti -s local.rex-nvim .$e all
  done
  ```

  Don't add `LSUIElement` (background-only) to the app: macOS then never runs its `open` handler. To go back, `~/.config/rex/file-handlers-before.txt` lists each extension's previous app; `duti -s <bundle id> .<ext> all` restores one.

## nightsky

An idle-tab screensaver that holds the keyboard while you're away. Run `nightsky` in a pane you're leaving: a clock, the date and tonight's moon phase over a night scene, with twinkling stars and the odd shooting star.

- `nightsky` picks a scene at random; `nightsky 1`, `2` or `3` picks one (the names work too):
  1. `lake`: a moonlit lake under the Milky Way; the moon shows tonight's real phase.
  2. `aurora`: northern lights over a snowy pine forest.
  3. `seattle`: the city across Elliott Bay, with the Space Needle, Mount Rainier, a ferry and the Stripe office with its wordmark on the roof. Windows go dark as the night wears on.
- **Only `q` quits.** Other keys, Ctrl-C/Z/\, Esc and pastes do nothing. With Caps Lock on, `q` types `Q`, so turn it off first.
- **Keys are held system-wide while its tab is in front:** only `q`, Ctrl-S `h` and Ctrl-S `l` (Rex's previous and next tab) get through, so Cmd-Tab, Spotlight, Mission Control and Rex's shortcuts do nothing. Give Rex Server Accessibility (System Settings › Privacy & Security › Accessibility) for this: it, not Rex.app, runs the shells, from `~/Library/Application Support/com.superlogical.rex/RexServer`; without it only macOS's own shortcuts (Cmd-Tab, Spotlight, Mission Control, spaces) are off, and nightsky says so under the date. Move to another tab (Ctrl-S `h`/`l`) or click another session and your keys work again; come back and they're held. Rex tells nightsky when its tab gains or loses focus. The mouse and trackpad still work, so for a real lock use the lock screen (Touch ID or the menu). macOS keeps those shortcuts off after a process ends, so they're listed in `~/.cache/nightsky-hotkeys` and the next run turns them back on if nightsky was killed.
- **Finished sessions:** the Stop hook (`nightsky --notify`) logs each Claude Code session that finishes to `~/.cache/nightsky-events`. Sessions in the same Rex tab that finish while nightsky runs are listed under the date, and a shooting star marks each one.
- **Needs:** `python3` (standard library only) and a terminal with 24-bit colour. The Seattle city is drawn with Unicode octants (2×4 block characters), which Rex draws itself. Before relying on another terminal, check that `python3 -c 'print("".join(map(chr, range(0x1CD00, 0x1CD40))))'` prints block shapes.
- **Changing it:** `./nightsky --check` renders every scene at several sizes and tests the quit key. `preview.py` (needs Pillow) saves a frame as a PNG, drawn the way the terminal draws it, so you can see a change; `preview.py nightsky hash`, run before and after, tells you whether any frame changed.

## Herdr app (legacy)

- `settings.json`: Catppuccin Mocha theme, JetBrains Mono 18, Option as Alt (moved over from Ghostty).
- `layouts/ghostty.json`: copy of the shipped `main` layout with a blurred, 90% opaque background, the sidebar using the `*-nav` mods, and a zero-height `pane-nav` block.
- `mods/spaces-nav`, `mods/agents-nav`: copies of the shipped Spaces and Agents panels that can take the keyboard. They're cloned from Herdr 0.1.18 and won't update with the app.
- `mods/pane-nav`: vim-tmux-navigator for Herdr. Ctrl-h/j/k/l go to vim/nvim/fzf when one is in front, otherwise move to the next pane or panel.

## Neovim setup

Extras (`:LazyExtras`): mini-files, json, typescript, mini-animate. Options: no relative numbers, no swapfile, root = cwd, no auto comment continuation, no signature-help popup.

`lua/config/keymaps.lua`: Ctrl-h/j/k/l move between splits, and past the last split ask Rex (detected by `REX_BLOCK`) or Herdr (`HC_TERMINAL_ID`) to move to the next pane.

## Keys

**Rex** (prefix `C-s`, tmux-style: press Ctrl-s, release, then the key; `C-s C-s` sends a real Ctrl-s)
- `C-h/j/k/l`: move between nvim splits and Rex panes
- `c` new tab, `h`/`l` previous/next tab, `1`–`9` go to tab
- `"` split down, `%` split right, arrows or `o` move between panes, `x` close pane, `&` close tab, `z` zoom
- `,` rename tab, `$` rename session, `(`/`)` previous/next session, `w` Go to Anything, `s` session picker, `r` reload config
- Kept from Herdr: `Ctrl-1..9` sessions, `F2` rename tab, `Shift-F2` rename session, `Cmd-B` sidebar
- Rex defaults: `Cmd-T` new tab, `Cmd-1..9` tabs, `Cmd-N` new session, `Cmd-K` sessions, `Cmd-P` Go to Anything, `Cmd-D`/`Cmd-Shift-D` split, `Cmd-W` close pane (else tab), `Cmd-.` Activity (agents)

**Neovim**: stock [LazyVim keys](https://www.lazyvim.org/keymaps) (leader `Space`), plus the Ctrl-h/j/k/l navigation above

**Ghostty**: reload config with `cmd+shift+,`.
