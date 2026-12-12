package p

import (
	"os"
	"path/filepath"
)

func safeName(s string) string { return filepath.Base(s) }

func load(k string) {
	// ruleid: request-to-path
	os.ReadFile("data/" + k)
}

func loadSafe(k string) {
	// ok: request-to-path
	os.ReadFile("data/" + k)
}
