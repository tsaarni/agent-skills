# Agent Skills

A collection of personal Agent Skills and prompt skills for Copilot, Claude Code, Kiro, Pi, Gemini, and Antigravity.

## Installation

```bash
make install
```

The installer symlinks skills into each agent's skills directory without modifying any files in this repository or touching third-party skills already installed.

Prompt skills (skills with `disable-model-invocation: true` in their frontmatter) are user-invoked workflows:
- **Copilot, Claude Code, and Pi** receive them as symlinks alongside all other skills.
- **Kiro and Gemini** skip them in their skills directories (so the model will not auto-activate them) and receive converted native prompt/command files (`~/.kiro/prompts/*.md` and `~/.gemini/commands/*.toml`).
- **Antigravity** skips them in its skills directory.
