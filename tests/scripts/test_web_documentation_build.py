"""The Dashboard product carries the same-version Docs export and tracks its source inputs."""
import json
import os
from pathlib import Path
import subprocess
import sys


REPO = Path(__file__).resolve().parents[2]


def _write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _build_source(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "source"
    icons = tmp_path / "icons"
    _write(icons / "web/public/favicon.ico", "icon")
    _write(source / "web/tsconfig.json", "{}")
    _write(source / "apps/docs/content/guide.mdx", "# Guide\n")
    _write(source / "web/node_modules/typescript/package.json", json.dumps({
        "name": "typescript", "type": "module", "main": "index.js",
    }))
    _write(source / "web/node_modules/typescript/index.js", """
export default {
  sys: { writeFile() {} },
  createSolutionBuilderHost() { return { writeFile() {} }; },
  createSolutionBuilder() { return { build() { return 0; } }; },
  formatDiagnosticsWithColorAndContext() { return ''; },
};
""")
    _write(source / "web/node_modules/vite/package.json", json.dumps({
        "name": "vite", "type": "module", "main": "index.js",
    }))
    _write(source / "web/node_modules/vite/index.js", """
import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs';
export async function build(options) {
  appendFileSync(process.env.BUILD_LOG, 'vite\\n');
  mkdirSync(options.build.outDir, { recursive: true });
  writeFileSync(options.build.outDir + '/index.html', '<html>dashboard</html>');
}
""")
    _write(source / "apps/docs/package-lock.json", "{}")
    next_template = tmp_path / "next-template"
    _write(next_template / "package.json", json.dumps({
        "name": "next", "type": "module", "bin": {"next": "dist/bin/next.js"},
    }))
    _write(next_template / "dist/bin/next.js", """
import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs';
if (process.argv.at(-1) !== 'build') throw new Error('Next must build');
if (process.env.HERMES_DOCS_BASE_PATH !== '/documentation') throw new Error('Wrong Docs basePath');
if (process.env.NEXT_PUBLIC_DOCS_BASE_PATH !== '/documentation') throw new Error('Wrong public Docs basePath');
appendFileSync(process.env.BUILD_LOG, 'next\\n');
mkdirSync('out/guide', { recursive: true });
mkdirSync('out/_next/static', { recursive: true });
mkdirSync('.next/cache', { recursive: true });
mkdirSync('.source/dynamic', { recursive: true });
writeFileSync('.next/cache/build', 'generated');
writeFileSync('.source/dynamic/index.ts', 'export const generated = true;');
writeFileSync('out/index.html', '<script src="/documentation/_next/static/app.js"></script><h1>Docs</h1>');
writeFileSync('out/guide/index.html', '<h1>Guide</h1>');
writeFileSync('out/_next/static/app.js', 'const base = "/documentation/";');
""")
    npm = tmp_path / "bin/npm"
    _write(npm, f"""#!{sys.executable}
import os
from pathlib import Path
import shutil
with open(os.environ['BUILD_LOG'], 'a') as log:
    log.write('npm-ci\\n')
shutil.copytree(os.environ['NEXT_TEMPLATE'], Path.cwd() / 'node_modules/next')
""")
    npm.chmod(0o755)
    _write(source / "apps/docs/scripts/prebuild.mjs", """
import { appendFileSync } from 'node:fs';
appendFileSync(process.env.BUILD_LOG, 'prebuild\\n');
""")
    _write(source / "apps/docs/scripts/postbuild.mjs", """
import { appendFileSync } from 'node:fs';
appendFileSync(process.env.BUILD_LOG, 'postbuild\\n');
""")
    return source, icons


def _run_build(tmp_path: Path):
    source, icons = _build_source(tmp_path)
    out = tmp_path / "product"
    log = tmp_path / "events.log"
    script = f"""
import {{ buildWeb }} from {json.dumps((REPO / 'scripts/build/web.mjs').as_uri())};
await buildWeb({{ source: {json.dumps(str(source))}, icons: {json.dumps(str(icons))}, out: {json.dumps(str(out))} }});
"""
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        cwd=REPO,
        env={
            **os.environ,
            "BUILD_LOG": str(log),
            "NEXT_TEMPLATE": str(tmp_path / "next-template"),
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        },
        text=True, capture_output=True, check=False, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return source, out, log


def test_web_product_contains_docs_built_after_vite(tmp_path):
    _, out, log = _run_build(tmp_path)

    assert (out / "index.html").read_text() == "<html>dashboard</html>"
    assert "Docs" in (out / "documentation/index.html").read_text()
    assert "Guide" in (out / "documentation/guide/index.html").read_text()
    assert (out / "documentation/_next/static/app.js").is_file()
    assert log.read_text().splitlines() == ["npm-ci", "prebuild", "vite", "next", "postbuild"]


def test_web_freshness_tracks_documentation_sources(tmp_path):
    source, _, _ = _run_build(tmp_path)
    script = f"""
import {{ sourceEntries }} from {json.dumps((REPO / 'scripts/build/freshness.mjs').as_uri())};
console.log(JSON.stringify(sourceEntries({json.dumps(str(source))}, 'web').map(entry => entry.name)));
"""
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        cwd=REPO, text=True, capture_output=True, check=True, timeout=30,
    )

    entries = json.loads(result.stdout)
    assert "apps/docs/content/guide.mdx" in entries
    assert "apps/docs/package-lock.json" in entries
    assert "apps/docs/.source/dynamic/index.ts" not in entries
    assert "apps/docs/.next/cache/build" not in entries
    assert "apps/docs/out/index.html" not in entries
