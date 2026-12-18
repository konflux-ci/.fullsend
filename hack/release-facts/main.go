// Command release-facts answers one question at a time about the fullsend
// release it is built from, so the driver reads the release's own definition
// instead of restating it in Python.
//
// Build it against the fullsend release the manifest pins (see hack/fleet.py),
// the way the renderer and the validator are built.
//
//	release-facts managed-paths
//	    the repository-relative paths a GitHub per-repo install owns:
//	    scaffold.PathsFromInstallFiles over scaffold.CollectPerRepoInstallFiles
//	    (which installs the shim, the fork pull request stub and every
//	    scaffold.PerRepoThinCallerPaths caller), plus
//	    scaffold.JiraPollCallerPath and the .fullsend/config.yaml that
//	    `fullsend repos install` generates. Sorted, one per line.
//	release-facts install-file <path> <ref> <tag>
//	    the bytes scaffold.CollectPerRepoInstallFiles renders for one of those
//	    paths, exactly as install would write them.
//	release-facts sandbox-image
//	    config.DefaultSandboxImage, the digest-pinned sandbox the release runs.
//	release-facts schema-fields
//	    every YAML key the manifest structs declare: reflection over
//	    repos.Manifest (internal/repos/manifest.go) and
//	    config.ManagedConfigSchema (internal/config/managed.go), which is the
//	    release's own answer for the managed config block. One per line, sorted.
package main

import (
	"fmt"
	"os"
	"reflect"
	"sort"
	"strings"

	"github.com/fullsend-ai/fullsend/internal/config"
	"github.com/fullsend-ai/fullsend/internal/repos"
	"github.com/fullsend-ai/fullsend/internal/scaffold"
)

// generatedConfigPath is the file `fullsend repos install` writes from the
// manifest rather than from a scaffold template (internal/repos/install.go).
const generatedConfigPath = ".fullsend/config.yaml"

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}

func main() {
	if len(os.Args) < 2 {
		fail("usage: release-facts managed-paths | install-file <path> <ref> <tag> | sandbox-image | schema-fields")
	}
	switch os.Args[1] {
	case "managed-paths":
		if len(os.Args) != 2 {
			fail("usage: release-facts managed-paths")
		}
		managedPaths()
	case "install-file":
		if len(os.Args) != 5 {
			fail("usage: release-facts install-file <path> <ref> <tag>")
		}
		installFile(os.Args[2], os.Args[3], os.Args[4])
	case "sandbox-image":
		if len(os.Args) != 2 {
			fail("usage: release-facts sandbox-image")
		}
		fmt.Println(config.DefaultSandboxImage)
	case "schema-fields":
		if len(os.Args) != 2 {
			fail("usage: release-facts schema-fields")
		}
		for _, field := range schemaFields() {
			fmt.Println(field)
		}
	default:
		fail("unknown question %q", os.Args[1])
	}
}

// installFiles renders the per-repo install set for one release ref. The paths
// do not depend on the values; rendering them keeps the search surfaces (the
// thin caller list) in one place.
func installFiles(ref, tag string) scaffold.InstallFiles {
	files, err := scaffold.CollectPerRepoInstallFiles(false, ref, tag)
	if err != nil {
		fail("collecting per-repo install files: %v", err)
	}
	return files
}

func managedPaths() {
	paths := scaffold.PathsFromInstallFiles(installFiles("", ""))
	paths = append(paths, scaffold.JiraPollCallerPath, generatedConfigPath)
	sort.Strings(paths)
	for i, path := range paths {
		if i == 0 || path != paths[i-1] {
			fmt.Println(path)
		}
	}
}

func installFile(path, ref, tag string) {
	for _, file := range installFiles(ref, tag) {
		if file.Path == path {
			os.Stdout.Write(file.Content)
			return
		}
	}
	fail("%s is not a file install renders", path)
}

// schemaFields walks the manifest structs so a key added to a nested type is
// reported without the driver maintaining a list of the files to scrape.
func schemaFields() []string {
	fields := map[string]bool{}
	seen := map[reflect.Type]bool{}
	walkStruct(reflect.TypeOf(repos.Manifest{}), seen, fields)
	walkStruct(config.ManagedConfigSchema(), seen, fields)
	names := make([]string, 0, len(fields))
	for name := range fields {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

func walkStruct(t reflect.Type, seen map[reflect.Type]bool, fields map[string]bool) {
	for t.Kind() == reflect.Pointer || t.Kind() == reflect.Slice || t.Kind() == reflect.Array || t.Kind() == reflect.Map {
		t = t.Elem()
	}
	if t.Kind() != reflect.Struct || seen[t] {
		return
	}
	seen[t] = true
	for i := 0; i < t.NumField(); i++ {
		field := t.Field(i)
		if name := yamlKey(field); name != "" {
			fields[name] = true
		}
		walkStruct(field.Type, seen, fields)
	}
}

func yamlKey(field reflect.StructField) string {
	tag, ok := field.Tag.Lookup("yaml")
	if !ok {
		return ""
	}
	if i := strings.IndexByte(tag, ','); i >= 0 {
		tag = tag[:i]
	}
	if tag == "-" {
		return ""
	}
	return tag
}
