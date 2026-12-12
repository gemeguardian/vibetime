package main

import (
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"
)

// A "project" is the outermost git repository (or the first-level directory) under a
// *container* directory such as ~, ~/Projects, /opt, /srv or /var/www. Activity in system
// areas of a Linux server (/etc, /usr, /var ...) goes to the virtual "server" project.

const serverProject = "server"

var markers = []string{"go.mod", "Cargo.toml", "package.json", "pyproject.toml", "setup.py",
	"CMakeLists.txt", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
	"composer.json", "Gemfile", "pubspec.yaml", "Makefile", "deno.json", "mix.exs", "pom.xml"}

var staticContainers = map[string]bool{
	"/": true, "/root": true, "/home": true, "/opt": true, "/srv": true, "/tmp": true, "/mnt": true,
	"/media": true, "/data": true, "/var/www": true, "/var/lib/pterodactyl": true,
	"/var/lib/pterodactyl/volumes": true, "/usr/local/src": true, "/workspace": true,
	"/workspaces": true, "/Users": true, "/Volumes": true, "/private/tmp": true,
}

// sub-folders of $HOME that hold projects but are never projects themselves
var homeContainers = []string{"", ".config", ".local", ".local/share", "go", "go/src", "projects",
	"Projects", "src", "code", "Code", "dev", "Dev", "Developer", "Downloads", "Desktop", "Documents",
	"repos", "git", "github", "GitHub", "work", "Work", "workspace", "Workspace", "IdeaProjects",
	"PycharmProjects", "WebstormProjects", "GolandProjects", "StudioProjects", "AndroidStudioProjects",
	"source", "source/repos", "Sites", "sandbox", "tmp"}

var systemPrefixes = []string{"/etc/", "/usr/", "/var/", "/lib/", "/lib64/", "/bin/", "/sbin/", "/proc/",
	"/sys/", "/boot/", "/run/", "/dev/"}
var projectAreas = []string{"/var/www/", "/var/lib/pterodactyl/", "/usr/local/src/"}

var groupingNames = map[string]bool{"plugins": true, "projects": true, "repos": true, "apps": true,
	"services": true, "sites": true, "code": true, "src": true, "work": true, "volumes": true, "bots": true,
	"modules": true, "sources": true, "packages": true, "experiments": true}

var containerCache map[string]bool

func isContainer(p string) bool {
	if containerCache == nil {
		containerCache = map[string]bool{}
		home := filepath.ToSlash(homeDir())
		for _, h := range homeContainers {
			if h == "" {
				containerCache[home] = true
			} else {
				containerCache[home+"/"+h] = true
			}
		}
	}
	if staticContainers[p] || containerCache[p] {
		return true
	}
	parts := strings.Split(strings.Trim(p, "/"), "/")
	if len(parts) > 0 && (parts[0] == "home" || parts[0] == "Users") {
		if len(parts) == 2 {
			return true
		}
		if len(parts) >= 3 && (parts[2] == ".config" || parts[2] == ".local") && len(parts) <= 4 {
			return true
		}
	}
	// Windows: C:, C:/Users, C:/Users/<name>
	if len(parts) >= 1 && len(parts[0]) == 2 && parts[0][1] == ':' {
		if len(parts) == 1 || (strings.EqualFold(parts[1], "Users") && len(parts) <= 3) {
			return true
		}
	}
	return false
}

func exists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

func isDir(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.IsDir()
}

func isAbs(p string) bool {
	return filepath.IsAbs(p) || strings.HasPrefix(p, "/")
}

var projectCache = map[string]string{}

// projectRoot returns the project root for an absolute file or directory path ("" if none).
func projectRoot(path string, dir bool) string {
	if path == "" || !isAbs(path) {
		return ""
	}
	path = filepath.Clean(path)
	slash := filepath.ToSlash(path)
	if runtime.GOOS == "linux" {
		withSlash := slash + "/"
		prefixOfPath := func(prefix string) bool { return strings.HasPrefix(withSlash, prefix) }
		if slices.ContainsFunc(systemPrefixes, prefixOfPath) && !slices.ContainsFunc(projectAreas, prefixOfPath) {
			return serverProject
		}
	}
	d := path
	if !dir {
		d = filepath.Dir(path)
	}
	if r, ok := projectCache[d]; ok {
		return r
	}
	var chain []string // deepest first
	cur := d
	for {
		if isContainer(filepath.ToSlash(cur)) {
			break
		}
		chain = append(chain, cur)
		parent := filepath.Dir(cur)
		if parent == cur {
			break
		}
		cur = parent
	}
	root := ""
	if len(chain) > 0 {
		slices.Reverse(chain)
		for _, c := range chain { // outermost git repository wins (monorepos)
			if exists(filepath.Join(c, ".git")) {
				root = c
				break
			}
		}
		if root == "" {
			for _, c := range chain {
				for _, m := range markers {
					if exists(filepath.Join(c, m)) {
						root = c
						break
					}
				}
				if root != "" {
					break
				}
			}
		}
		if root == "" {
			if len(chain) > 1 && groupingNames[strings.ToLower(filepath.Base(chain[0]))] {
				root = chain[1]
			} else {
				root = chain[0]
			}
		}
	}
	projectCache[d] = root
	return root
}

// gitBranch reads .git/HEAD of the repository containing dir (no git binary needed).
func gitBranch(dir string) string {
	if dir == "" || dir == serverProject || !isAbs(dir) {
		return ""
	}
	cur := filepath.Clean(dir)
	for i := 0; i < 40; i++ {
		g := filepath.Join(cur, ".git")
		if st, err := os.Stat(g); err == nil {
			gitDir := g
			if !st.IsDir() { // worktree / submodule: "gitdir: <path>"
				b, err := os.ReadFile(g)
				if err != nil {
					return ""
				}
				gd := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(string(b)), "gitdir:"))
				if !filepath.IsAbs(gd) {
					gd = filepath.Join(cur, gd)
				}
				gitDir = gd
			}
			b, err := os.ReadFile(filepath.Join(gitDir, "HEAD"))
			if err != nil {
				return ""
			}
			head := strings.TrimSpace(string(b))
			if strings.HasPrefix(head, "ref:") {
				return strings.TrimPrefix(strings.TrimSpace(strings.TrimPrefix(head, "ref:")), "refs/heads/")
			}
			if len(head) >= 8 {
				return head[:8]
			}
			return ""
		}
		parent := filepath.Dir(cur)
		if parent == cur {
			break
		}
		cur = parent
	}
	return ""
}

var absPathRe = regexp.MustCompile(`(?:^|[\s'"=(;|&>])(/(?:[\w.@+-]+/)*[\w.@+-]+)`)

// pathsInCommand extracts absolute paths mentioned in a shell command (best effort).
func pathsInCommand(cmd string) []string {
	if len(cmd) > 4000 {
		cmd = cmd[:4000]
	}
	var out []string
	for _, m := range absPathRe.FindAllStringSubmatch(cmd, 16) {
		p := m[1]
		if len(p) < 3 || strings.HasPrefix(p, "/dev/") || strings.HasPrefix(p, "/proc/") {
			continue
		}
		out = append(out, p)
		if len(out) >= 8 {
			break
		}
	}
	return out
}

// fillProject sets Project/Branch from the first file, else from cwd.
func fillProject(e *Event) {
	if e.Project == "" {
		for _, f := range e.Files {
			if f.Project != "" && f.Project != serverProject {
				e.Project = f.Project
				break
			}
		}
	}
	if e.Project == "" && e.Cwd != "" {
		e.Project = projectRoot(e.Cwd, true)
	}
	if e.Project == "" {
		for _, f := range e.Files {
			if f.Project != "" {
				e.Project = f.Project
				break
			}
		}
	}
	if e.Branch == "" && e.Project != "" && e.Project != serverProject {
		e.Branch = gitBranch(e.Project)
	}
}
