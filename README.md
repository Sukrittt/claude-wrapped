# Claude Wrapped

A skill that turns a year of your Claude Code prompts into an interactive, Spotify-Wrapped-style story: one HTML file, 15 slides, a quiz, a prompt slot machine and a card to share.

![Eight slides from the example](preview.jpg)

To see it move, download [`wrapped.html`](wrapped.html) and open it in a browser. Robin, Mossy and every prompt in it are made up.

## Use it

Install it as a Claude Code skill:

```bash
git clone https://github.com/Sukrittt/claude-wrapped ~/.claude/skills/claude-wrapped
```

Then, in Claude Code:

```
/claude-wrapped
```

Or skip the install and give Claude Code just the [`SKILL.md`](SKILL.md) file. It fetches the other two files by itself.

You need Claude Code and Python 3.9 or newer. Nothing else is installed.

## How it works

1. `wrapped.py collect` reads your local history (read-only) and counts.
2. Claude reads your prompts, picks the quotes and writes the jokes.
3. `wrapped.py build` checks that the totals add up, that every quote is something you typed, and that nothing looks like a password or key. Then it writes the page.

`python3 wrapped.py test` runs the self-check.

## Privacy

The script never uses the network, and the page is written to your disk and published nowhere. Claude does read your prompts to write the copy, as in any session. The page loads its fonts from Google Fonts and falls back to system fonts offline.

The finished page contains your real prompts, so think before you post it. The card from the last slide holds only numbers and your persona.

## What it can and cannot see

- Everything typed in the Claude Code terminal this year.
- Desktop app and IDE prompts, models, titles and pull requests, as far back as your transcripts go. Claude Code deletes them after about 30 days by default; raise `cleanupPeriodDays` in your settings now for a better one next year.
- [T3 Code](https://github.com/pingdotgg/t3code) threads, if you use it.
- Not claude.ai chats, and not your other computers.

Not affiliated with Anthropic or Spotify. MIT licensed.
