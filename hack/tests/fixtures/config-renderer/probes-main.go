// Command probes renders the exact bytes `fullsend repos install` would write,
// without touching a repository. It exists because install refuses to run
// against a repo that has not been adopted yet (ADR-0122) or that still carries
// a legacy create_issues block, which is precisely the case the day-0 migration
// has to produce a PR for.
//
// Build it against the fullsend release the manifest pins (see build.sh), so the
// embedded workflow templates and the renderers match that release byte for byte.
//
//	probes render   <manifest> <owner/repo>   .fullsend/config.yaml body, marker excluded
//	probes shim     <ref> <tag>               .github/workflows/fullsend.yaml
//	probes scaffold <path> <ref> <tag>        a thin stage caller, e.g. .github/workflows/prioritize.yml
//	probes template <install> <template> <ref> <tag>
//	                                          any template rendered to an install path, e.g. the fork PR stub
//	probes poll     <ref> <tag> <email> <oauth> [authorization-secret...]
//	                                          the managed Jira poll caller
//	probes validate <manifest>                parse + validate the manifest, no output on success
//
// <ref> is the full 40-character commit SHA the manifest's fullsend_ref resolves
// to (a short SHA is not a valid uses: reference and is refused); <tag> is the
// human-readable ref (v0.56.1) that lands in the traceability comment.
package main

import (
	"context"
	"fmt"
	"os"
	"reflect"
	"regexp"

	"github.com/fullsend-ai/fullsend/internal/repos"
	"github.com/fullsend-ai/fullsend/internal/scaffold"
)

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}

func main() {
	if len(os.Args) < 2 {
		fail("usage: probes render <manifest> <owner/repo> | shim <ref> <tag> | scaffold <path> <ref> <tag> | template <install-path> <template-path> <ref> <tag> | poll <ref> <tag> <email:0|1> <oauth:0|1> [authorization-secret...] | validate <manifest>")
	}
	switch os.Args[1] {
	case "render":
		if len(os.Args) != 4 {
			fail("usage: probes render <manifest> <owner/repo>")
		}
		render(os.Args[2], os.Args[3])
	case "shim":
		if len(os.Args) != 4 {
			fail("usage: probes shim <ref> <tag>")
		}
		emit(".github/workflows/fullsend.yaml", "templates/shim-per-repo.yaml", os.Args[2], os.Args[3])
	case "scaffold":
		if len(os.Args) != 5 {
			fail("usage: probes scaffold <path> <ref> <tag>")
		}
		emit(os.Args[2], os.Args[2], os.Args[3], os.Args[4])
	case "template":
		if len(os.Args) != 6 {
			fail("usage: probes template <install-path> <template-path> <ref> <tag>")
		}
		emit(os.Args[2], os.Args[3], os.Args[4], os.Args[5])
	case "poll":
		if len(os.Args) < 6 {
			fail("usage: probes poll <ref> <tag> <email:0|1> <oauth:0|1> [authorization-secret...]")
		}
		poll(os.Args[2], os.Args[3], os.Args[4] == "1", os.Args[5] == "1", os.Args[6:])
	case "validate":
		if len(os.Args) != 3 {
			fail("usage: probes validate <manifest>")
		}
		manifest(os.Args[2])
	default:
		fail("unknown subcommand %q", os.Args[1])
	}
}

func load(path string) (*repos.Manifest, string) {
	m, err := repos.LoadManifest(context.Background(), path)
	if err != nil {
		fail("loading manifest: %v", err)
	}
	forge := "github"
	if m.GitHub == nil && m.GitLab != nil {
		forge = "gitlab"
	}
	return m, forge
}

func manifest(path string) {
	m, _ := load(path)
	if err := m.Validate(); err != nil {
		fail("invalid manifest: %v", err)
	}
}

func render(path, name string) {
	m, forge := load(path)
	entries := m.AllRepos()
	for i := range entries {
		if entries[i].Name != name {
			continue
		}
		body, ok, err := m.RenderManagedConfig(forge, entries[i])
		if err != nil {
			fail("rendering %s: %v", name, err)
		}
		if !ok {
			fail("%s is not config-managed", name)
		}
		os.Stdout.Write(body)
		return
	}
	fail("%s is not in %s", name, path)
}

// shortSHA matches an abbreviated commit SHA. A reusable-workflow reference
// must be a full 40-character SHA, a tag, or a branch: GitHub cannot resolve a
// short SHA there, so the workflow is invalid and the run fails with no jobs.
var shortSHA = regexp.MustCompile(`^[0-9a-fA-F]{7,39}$`)

func requireFullRef(ref string) {
	if shortSHA.MatchString(ref) {
		fail("%q looks like an abbreviated commit SHA; pass the full 40-character SHA (a short SHA in a uses: reference makes the workflow invalid and it never runs)", ref)
	}
}

// poll renders the managed Jira poll caller. The release varies its secret
// lines with repository secrets the preview cannot read, so the caller passes
// the state it inferred from the current managed caller: whether the poll job
// forwards the account email, the OAuth client credentials, and the
// authorization variables. Releases before the authorization variables take
// three arguments; reflection lets one probe source build against every pin.
func poll(ref, tag string, email, oauth bool, secrets []string) {
	requireFullRef(ref)
	opts := scaffold.RenderOptionsForInstall(false, ref, tag)
	fn := reflect.ValueOf(scaffold.RenderJiraPollCaller)
	args := []reflect.Value{reflect.ValueOf(opts), reflect.ValueOf(email), reflect.ValueOf(oauth)}
	if fn.Type().NumIn() == 4 {
		args = append(args, reflect.ValueOf(secrets))
	}
	out := fn.Call(args)
	if err := out[1]; !err.IsNil() {
		fail("rendering Jira poll caller: %v", err.Interface())
	}
	os.Stdout.Write(out[0].Bytes())
}

func emit(installPath, templatePath, ref, tag string) {
	requireFullRef(ref)
	raw, err := scaffold.FullsendRepoFile(templatePath)
	if err != nil {
		fail("reading template %s: %v", templatePath, err)
	}
	opts := scaffold.RenderOptionsForInstall(false, ref, tag)
	rendered, err := scaffold.RenderTemplate(templatePath, raw, opts)
	if err != nil {
		fail("rendering %s: %v", installPath, err)
	}
	os.Stdout.Write(scaffold.PrependManagedHeader(installPath, rendered))
}
