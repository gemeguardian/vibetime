"""File-extension / command based language detection (WakaTime-style names)."""
from __future__ import annotations

import os
import re

EXTENSIONS: dict[str, str] = {
    # systems
    "c": "C", "h": "C",
    "cc": "C++", "cpp": "C++", "cxx": "C++", "c++": "C++", "hpp": "C++", "hh": "C++", "hxx": "C++",
    "ino": "C++", "ipp": "C++", "tpp": "C++",
    "m": "Objective-C", "mm": "Objective-C++",
    "rs": "Rust", "go": "Go", "zig": "Zig", "nim": "Nim", "v": "V",
    "asm": "Assembly", "s": "Assembly", "smali": "Smali",
    "cu": "CUDA", "cuh": "CUDA", "metal": "Metal",
    "glsl": "GLSL", "vert": "GLSL", "frag": "GLSL", "comp": "GLSL", "hlsl": "HLSL", "wgsl": "WGSL",
    # jvm / mobile
    "java": "Java", "kt": "Kotlin", "kts": "Kotlin", "scala": "Scala", "groovy": "Groovy",
    "gradle": "Gradle", "clj": "Clojure", "swift": "Swift", "dart": "Dart",
    # scripting
    "py": "Python", "pyi": "Python", "pyx": "Cython", "ipynb": "Jupyter",
    "rb": "Ruby", "php": "PHP", "pl": "Perl", "pm": "Perl", "lua": "Lua", "luau": "Luau",
    "r": "R", "jl": "Julia", "ex": "Elixir", "exs": "Elixir", "erl": "Erlang",
    "hs": "Haskell", "ml": "OCaml", "fs": "F#", "cs": "C#", "vb": "Visual Basic",
    "sh": "Bash", "bash": "Bash", "zsh": "Bash", "fish": "Fish", "ps1": "PowerShell",
    "bat": "Batch", "cmd": "Batch", "awk": "Awk",
    # web
    "js": "JavaScript", "mjs": "JavaScript", "cjs": "JavaScript", "jsx": "JSX",
    "ts": "TypeScript", "mts": "TypeScript", "cts": "TypeScript", "tsx": "TSX",
    "vue": "Vue.js", "svelte": "Svelte", "astro": "Astro",
    "html": "HTML", "htm": "HTML", "css": "CSS", "scss": "SCSS", "sass": "Sass", "less": "LESS",
    "ejs": "EJS", "hbs": "Handlebars", "twig": "Twig", "jinja": "Jinja", "j2": "Jinja",
    "graphql": "GraphQL", "gql": "GraphQL", "wasm": "WebAssembly", "wat": "WebAssembly",
    # data / config
    "sql": "SQL", "prisma": "Prisma", "proto": "Protocol Buffers",
    "json": "JSON", "jsonc": "JSON", "json5": "JSON", "yaml": "YAML", "yml": "YAML",
    "toml": "TOML", "xml": "XML", "ini": "INI", "conf": "Config", "cfg": "Config",
    "env": "Config", "properties": "Properties", "nix": "Nix", "tf": "HCL", "hcl": "HCL",
    "md": "Markdown", "mdx": "MDX", "rst": "reStructuredText", "tex": "TeX",
    "csv": "CSV", "svg": "SVG",
    # telegram plugins (exteraGram / Heroku / Goroku modules) are python
    "plugin": "Python",
}

FILENAMES: dict[str, str] = {
    "dockerfile": "Docker", "containerfile": "Docker", "docker-compose.yml": "Docker",
    "docker-compose.yaml": "Docker", "compose.yml": "Docker", "compose.yaml": "Docker",
    "makefile": "Makefile", "gnumakefile": "Makefile", "cmakelists.txt": "CMake",
    "go.mod": "Go", "go.sum": "Go", "cargo.toml": "Rust", "cargo.lock": "Rust",
    "build.gradle": "Gradle", "build.gradle.kts": "Kotlin", "settings.gradle.kts": "Kotlin",
    "package.json": "JSON", "requirements.txt": "Python", "pyproject.toml": "Python",
    "gemfile": "Ruby", "rakefile": "Ruby", "justfile": "Just", "nginx.conf": "Nginx",
    ".bashrc": "Bash", ".zshrc": "Bash", ".profile": "Bash", "pkgbuild": "Bash",
}

# Languages that say nothing about what you are actually *building*. They are kept
# when explicitly touched, but never override a "real" language during fill-forward.
WEAK_LANGUAGES = {"JSON", "YAML", "TOML", "Markdown", "Config", "INI", "CSV", "XML",
                  "Properties", "reStructuredText", "SVG", "MDX"}

_EXT_RE = re.compile(r"\.([A-Za-z0-9+]{1,12})$")


def language_for_path(path: str | None) -> str | None:
    if not path:
        return None
    name = os.path.basename(path.rstrip("/")).lower()
    if not name:
        return None
    if name in FILENAMES:
        return FILENAMES[name]
    if name.startswith("dockerfile"):
        return "Docker"
    if name.endswith(".nginx.conf") or "/nginx/" in path:
        if name.endswith(".conf") or "sites-" in path:
            return "Nginx"
    if name.endswith(".service") or name.endswith(".timer"):
        return "Systemd"
    m = _EXT_RE.search(name)
    if not m:
        return None
    return EXTENSIONS.get(m.group(1).lower())


# (regex on a shell command, language). Only used as a weak hint when a session
# never touches a file with a recognised extension.
_COMMAND_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(^|[\s;&|(])cargo\s"), "Rust"),
    (re.compile(r"(^|[\s;&|(])rustc\s"), "Rust"),
    (re.compile(r"(^|[\s;&|(])go\s+(build|run|test|mod|vet|get|install|generate)\b"), "Go"),
    (re.compile(r"(^|[\s;&|(])(g\+\+|clang\+\+|cmake|ninja)\s"), "C++"),
    (re.compile(r"(^|[\s;&|(])(gcc|clang)\s"), "C"),
    (re.compile(r"(^|[\s;&|(])(\./)?gradlew?\s"), "Kotlin"),
    (re.compile(r"(^|[\s;&|(])(kotlinc)\s"), "Kotlin"),
    (re.compile(r"(^|[\s;&|(])(javac|mvn)\s"), "Java"),
    (re.compile(r"(^|[\s;&|(])(tsc|tsx|deno)\s"), "TypeScript"),
    (re.compile(r"(^|[\s;&|(])(npm|pnpm|yarn|bun|npx|bunx|node)\s"), "JavaScript"),
    (re.compile(r"(^|[\s;&|(])(python3?|pip3?|uv|pytest|poetry)\s"), "Python"),
    (re.compile(r"(^|[\s;&|(])(php|composer|artisan)\s"), "PHP"),
    (re.compile(r"(^|[\s;&|(])(ruby|bundle|rails)\s"), "Ruby"),
    (re.compile(r"(^|[\s;&|(])(dotnet)\s"), "C#"),
    (re.compile(r"(^|[\s;&|(])(flutter|dart)\s"), "Dart"),
    (re.compile(r"(^|[\s;&|(])(swift|xcodebuild)\s"), "Swift"),
]


def language_for_command(cmd: str | None) -> str | None:
    if not cmd:
        return None
    head = cmd[:2000]
    for rx, lang in _COMMAND_HINTS:
        if rx.search(head):
            return lang
    return None
