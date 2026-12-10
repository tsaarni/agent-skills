#!/usr/bin/env -S uv run --script
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parent
HOME = Path.home()


def parse_skill(skill_dir: Path) -> tuple[dict[str, str], str]:
    _, header, body = (skill_dir / "SKILL.md").read_text().split("---\n", 2)
    fields = {}
    for line in header.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            v = v.strip()
            fields[k.strip()] = json.loads(v) if v.startswith('"') else v
    return fields, body


def link_skills(dest: Path, skills: list[Path]) -> None:
    if dest.is_symlink():
        dest.unlink()
    dest.mkdir(parents=True, exist_ok=True)

    repo_skills = REPO / "skills"
    for entry in dest.iterdir():
        if entry.is_symlink() and entry.readlink().parent == repo_skills:
            entry.unlink()

    for skill in skills:
        target = dest / skill.name
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        target.symlink_to(skill)


def install_prompts(prompt_skills: list[tuple[Path, dict[str, str], str]]) -> None:
    kiro_dir, gemini_dir = HOME / ".kiro/prompts", HOME / ".gemini/commands"
    for d, pattern in [(kiro_dir, "my-*.md"), (gemini_dir, "my-*.toml")]:
        if d.is_symlink():
            d.unlink()
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob(pattern):
            old.unlink()

    for skill, fields, body in prompt_skills:
        # Kiro prompt (.md) — JSON strings are valid YAML 1.2.
        fm = [f"description: {json.dumps(fields['description'])}"]
        if "argument-hint" in fields:
            fm.append(f"argument-hint: {json.dumps(fields['argument-hint'])}")
        (kiro_dir / f"{skill.name}.md").write_text("---\n" + "\n".join(fm) + "\n---\n" + body)

        # Gemini command (.toml) — JSON strings are valid TOML.
        prompt = body.rstrip("\n") + "\n\nCommand arguments: {{args}}\n"
        (gemini_dir / f"{skill.name}.toml").write_text(
            f"description = {json.dumps(fields['description'])}\n"
            f"prompt = {json.dumps(prompt)}\n"
        )


def main() -> None:
    all_skills, regular_skills, prompt_skills = [], [], []
    for skill_md in sorted((REPO / "skills").glob("*/SKILL.md")):
        skill = skill_md.parent
        fields, body = parse_skill(skill)
        all_skills.append(skill)
        if fields.get("disable-model-invocation") == "true":
            prompt_skills.append((skill, fields, body))
        else:
            regular_skills.append(skill)

    # Agents that honor disable-model-invocation: true get all skills.
    for dest in [HOME / ".copilot/skills", HOME / ".claude/skills", HOME / ".pi/agent/skills"]:
        link_skills(dest, all_skills)

    # Agents that would auto-activate prompt skills get regular skills only + native prompts.
    for dest in [HOME / ".kiro/skills", HOME / ".gemini/skills", HOME / ".gemini/config/skills"]:
        link_skills(dest, regular_skills)
    install_prompts(prompt_skills)

    # Agent-specific config links.
    for src, dst in [
        (REPO / "rules/global-tools.md", HOME / ".kiro/steering/global-tools.md"),
        (REPO / "pi-coding-agent/configs/agent/APPEND_SYSTEM.md", HOME / ".pi/agent/APPEND_SYSTEM.md"),
    ]:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        dst.symlink_to(src)

    print(f"Installed {len(all_skills)} skills ({len(prompt_skills)} prompt skills).")


if __name__ == "__main__":
    main()
