# codemode-gate

Checks each pi codemode script with Gemini Decision 2 before it runs, and asks you about the ones that are serious and hard to undo.

It catches mistakes. It is not a security boundary: the classifier can be wrong, so use a sandbox for hard limits.

## Setup

1. Add a Google AI Studio key to pi with `/login` (provider `google`). The account needs credit.
2. Keep this directory in `~/.pi/agent/extensions/`, then restart pi or run `/reload`.

## Usage

When a script looks dangerous, pi shows it and asks `Run it?`. Choose `No` (default) or `Yes, once`. Long scripts also offer `Show all of it first`.

| Command | Effect |
|---|---|
| `/gate` | Show the current level |
| `/gate relaxed` | Ask less |
| `/gate balanced` | Default |
| `/gate strict` | Ask more |
| `/gate off` | Turn off for this session |

The level is saved in `~/.pi/agent/codemode-gate.json`; `off` is not saved.

| Level | Asks when danger is at least | Asks about single calls it cannot judge | If the classifier fails |
|---|---|---|---|
| `relaxed` | 80% | No | Runs with a warning |
| `balanced` | 50% | No | Asks |
| `strict` | 20% | Yes | Asks |

Without a UI (`pi -p`), anything it would ask about is blocked.

## What it checks

- **Asks:** force pushes, deleting personal files or databases, publishing, production deploys, `sudo` changes, running scripts straight from the internet, sending secrets.
- **Runs:** reading, building, testing, ordinary pushes, project dependencies, temp file cleanup, config edits.
- **Effect not visible in the script** (for example, a command read from a file): the script runs, but its tool calls are checked one by one. Reads, and writes inside the project or a temp directory, are not checked.

Tool calls made without codemode are checked the same way.

## Privacy

Scripts and tool calls are sent to Google. Common password and token formats are masked first, but unusual ones can get through.

## Troubleshooting

- **It asks about every script:** read the error in the question. `HTTP 402` means the AI Studio credit has run out.
- **It asks too often or too rarely:** change the level first. To change what counts as dangerous, edit the criteria in `classifier.ts`, then run the evaluation.

## Development

```sh
npm test       # unit tests, offline
npm run eval   # classifies labelled scripts with the live API; runs none of them
```

`npm run eval` uses `GEMINI_API_KEY`, or pi's saved Google key. After changing the criteria, `MISSED` should stay at 0. Cutoffs for each level are in `policy.ts`.
