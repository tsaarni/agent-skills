.PHONY: install backup

install:
	@uv run --no-project python install.py

backup:
	@gemini/backup.sh
	@pi-coding-agent/backup.sh
	@kiro/backup.sh
	@sandboxes/gravelpit/backup.sh
