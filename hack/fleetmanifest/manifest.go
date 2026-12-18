// Package fleetmanifest loads a fleet manifest with the installer's own
// loader, so every program built here agrees on what a manifest is before it
// asks its own question about one.
package fleetmanifest

import (
	"context"

	"github.com/fullsend-ai/fullsend/internal/repos"
)

// Load parses and resolves path the way `fullsend repos install` does.
func Load(path string) (*repos.Manifest, error) {
	return repos.LoadManifest(context.Background(), path)
}

