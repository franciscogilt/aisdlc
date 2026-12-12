"""Pruebas de las herramientas nuevas: versiones automaticas, plugin compartido y app de arranque."""
import ast
import datetime as dt
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sk = load("starterkit", "starterkit.py")
uv = load("update_versions", "tools/update_versions.py")
TODAY = dt.date(2026, 11, 15)


def cyc(cycle, released, eol=False, lts=False):
    return {"cycle": cycle, "releaseDate": released, "eol": eol, "lts": lts}


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


e2e_plan = _load("e2e_plan", "tools/e2e_plan.py")


class PickCycleTests(unittest.TestCase):
    def test_skips_eol_and_too_recent(self):
        cycles = [cyc("3.15", "2026-10-01"),            # muy reciente (< 60 dias)
                  cyc("3.14", "2025-10-07"),
                  cyc("3.13", "2024-10-07"),
                  cyc("3.9", "2020-10-05", eol="2025-10-31")]
        self.assertEqual(uv.pick_cycle(cycles, False, TODAY), "3.14")

    def test_lts_only(self):
        cycles = [cyc("25", "2025-10-15", lts="2025-10-28"), cyc("24", "2025-05-06", eol="2026-01-01"),
                  cyc("26", "2026-05-01", lts="2026-12-01"),    # aun no es LTS
                  cyc("22", "2024-04-24", lts="2024-10-29")]
        self.assertEqual(uv.pick_cycle(cycles, True, TODAY), "25")

    def test_numeric_ordering(self):
        cycles = [cyc("9", "2020-01-01"), cyc("17", "2024-01-01"), cyc("10", "2021-01-01")]
        self.assertEqual(uv.pick_cycle(cycles, False, TODAY), "17")

    def test_nothing_eligible(self):
        self.assertIsNone(uv.pick_cycle([cyc("1", "2026-11-01")], False, TODAY))

    def test_major_of(self):
        self.assertEqual(uv.major_of("v5.0.1"), "v5")
        self.assertEqual(uv.major_of("2.36.0"), "v2")      # setup-php publica tags sin 'v'
        self.assertIsNone(uv.major_of("codeql-bundle-v2.1"))
        self.assertIsNone(uv.major_of(None))

    def test_latest_major_skips_bundles_and_prereleases(self):
        releases = [{"tag_name": "codeql-bundle-v2.9.0"}, {"tag_name": "v4.0.0-rc1", "prerelease": True},
                    {"tag_name": "v3.30.1"}, {"tag_name": "v3.30.0"}]
        original = uv.fetch_json
        uv.fetch_json = lambda url: releases
        try:
            self.assertEqual(uv.latest_major("github/codeql-action"), "v3")
        finally:
            uv.fetch_json = original

    def test_dotnet_is_normalized(self):
        self.assertEqual(uv.normalize("dotnet", "10"), "10.0")
        self.assertEqual(uv.normalize("dotnet", "10.0"), "10.0")
        self.assertEqual(uv.normalize("node", "24"), "24")


class PlanTests(unittest.TestCase):
    def test_plan_starterkit_updates_runtimes_and_actions(self):
        text = ('RT = dict(python="3.12", node="24")\n'
                '_step("actions/setup-python@v4")\n- uses: github/codeql-action/init@v2\n')
        new, changes = uv.plan_starterkit(text, {"python": "3.14", "node": "24"},
                                          {"actions/setup-python": "v5", "github/codeql-action": "v3"})
        self.assertIn('python="3.14"', new)
        self.assertIn("setup-python@v5", new)
        self.assertIn("codeql-action/init@v3", new)
        self.assertEqual(len(changes), 3)

    def test_plan_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            sa = pathlib.Path(tmp) / "starter_apps" / "x"
            sa.mkdir(parents=True)
            req = sa / "requirements.txt"
            req.write_text("fastapi==0.1.0\n-r other.txt\nuvicorn[standard]==0.2.0\n")
            old_root = uv.ROOT
            uv.ROOT = pathlib.Path(tmp)
            try:
                new, changes = uv.plan_pins(req, lambda pkg: {"fastapi": "9.9.9", "uvicorn": "0.2.0"}[pkg])
            finally:
                uv.ROOT = old_root
            self.assertIn("fastapi==9.9.9", new)
            self.assertIn("uvicorn[standard]==0.2.0", new)
            self.assertIn("-r other.txt", new)
            self.assertEqual(len(changes), 1)

    def test_current_pins_in_repo_are_exact(self):
        for req in (ROOT / "starter_apps").glob("*/requirements*.txt"):
            for line in req.read_text().splitlines():
                self.assertTrue(line.startswith("-r ") or "==" in line, f"{req}: {line!r} sin version fija")
                self.assertNotIn("0.0.0", line)


class PluginTests(unittest.TestCase):
    def test_plugin_is_in_sync_with_templates(self):
        r = subprocess.run([sys.executable, "tools/build_plugin.py", "--check"], cwd=ROOT,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_plugin_manifests(self):
        files = sk.plugin_files()
        plugin = json.loads(files["plugin/.claude-plugin/plugin.json"])
        market = json.loads(files[".claude-plugin/marketplace.json"])
        self.assertEqual(plugin["name"], "aisdlc")
        self.assertEqual(market["plugins"][0]["source"], "./plugin")
        self.assertIn("plugin/agents/verifier.md", files)
        self.assertIn("plugin/skills/security-review/SKILL.md", files)
        self.assertIn("plugin/commands/new-task.md", files)

    def test_plugin_mode_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--plugin", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            self.assertFalse((p / ".claude/skills").exists())
            self.assertFalse((p / ".claude/commands").exists())
            self.assertFalse((p / ".claude/agents").exists())
            self.assertTrue((p / ".claude/hooks/protected_paths.py").exists())  # el hook sigue siendo local
            settings = json.loads((p / ".claude/settings.json").read_text())
            self.assertTrue(settings["enabledPlugins"]["aisdlc@aisdlc"])
            self.assertEqual(settings["extraKnownMarketplaces"]["aisdlc"]["source"]["repo"], "franciscogilt/aisdlc")
            self.assertIn("/aisdlc:new-task", (p / "CLAUDE.md").read_text())

    def test_local_mode_keeps_plain_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            sk.main(["--stack", "go", "--out", tmp])
            p = pathlib.Path(tmp)
            self.assertTrue((p / ".claude/skills/security-review/SKILL.md").exists())
            claude_md = (p / "CLAUDE.md").read_text()
            self.assertIn("`/new-task <ID>`", claude_md)
            self.assertNotIn("aisdlc:", claude_md)
            self.assertNotIn("enabledPlugins", (p / ".claude/settings.json").read_text())


class ComposeTests(unittest.TestCase):
    def test_postgres_volume_path_follows_version(self):
        original = sk.RT["postgres"]
        try:
            sk.RT["postgres"] = "17"
            self.assertIn("dbdata:/var/lib/postgresql/data", sk.compose_for("fastapi", "postgres"))
            sk.RT["postgres"] = "18"
            c = sk.compose_for("fastapi", "postgres")
            self.assertIn("dbdata:/var/lib/postgresql\n", c)
            self.assertNotIn("/var/lib/postgresql/data", c)
        finally:
            sk.RT["postgres"] = original


class StarterAppTests(unittest.TestCase):
    def test_with_app_generates_runnable_project_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "fastapi", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            for rel in ("app/main.py", "tests/test_api.py", "requirements.txt", "requirements-dev.txt",
                        "pyproject.toml"):
                self.assertTrue((p / rel).exists(), rel)
            ast.parse((p / "app/main.py").read_text())
            self.assertIn("requirements-dev.txt", (p / ".github/workflows/ci.yml").read_text())
            meta = json.loads((p / ".claude/factory.json").read_text())
            self.assertTrue(meta["with_app"])

    def test_every_starter_app_is_registered_and_in_e2e(self):
        import yaml
        yaml.safe_load((ROOT / ".github/workflows/e2e.yml").read_text())  # el workflow sigue siendo YAML valido
        matrix = {m["stack"] for m in e2e_plan.STACKS}
        dirs = {p.name for p in (ROOT / "starter_apps").iterdir() if p.is_dir()}
        self.assertEqual(set(sk.STARTER_APPS), dirs)
        self.assertEqual(set(sk.STARTER_APPS), matrix)

    def test_django_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "django", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            for rel in ("manage.py", "config/settings.py", "core/views.py", "core/tests.py", "requirements.txt"):
                self.assertTrue((p / rel).exists(), rel)
            self.assertIn("APP_ENV: development", (p / ".github/workflows/ci.yml").read_text())
            self.assertIn("config.wsgi", (p / "Dockerfile").read_text())  # el Dockerfile apunta al modulo real
            self.assertIn("gunicorn", (p / "requirements.txt").read_text())

    def test_express_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "express", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            pkg = json.loads((p / "package.json").read_text())
            for script in ("test", "lint"):
                self.assertIn(script, pkg["scripts"])
            self.assertTrue((p / "package-lock.json").exists())  # `npm ci` lo exige
            self.assertNotIn("node_modules", [c.name for c in p.iterdir()])
            self.assertIn("src/index.js", (p / "Dockerfile").read_text())

    def test_dotnet_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "dotnet", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            for rel in ("global.json", "App.slnx", "src/App/Program.cs", "tests/App.Tests/ApiTests.cs"):
                self.assertTrue((p / rel).exists(), rel)
            df = (p / "Dockerfile").read_text()
            self.assertIn("src/App/App.csproj", df)  # publica el proyecto real, no la solucion
            self.assertNotIn("TODO", df)

    def test_springboot_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "springboot", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            for rel in ("pom.xml", "checkstyle.xml", ".mvn/wrapper/maven-wrapper.properties",
                        "src/main/java/com/example/app/App.java"):
                self.assertTrue((p / rel).exists(), rel)
            self.assertTrue(os.access(p / "mvnw", os.X_OK))  # el Dockerfile y el CI ejecutan ./mvnw
            self.assertIn("<java.version>%s</java.version>" % sk.RT["java"], (p / "pom.xml").read_text())

    def test_go_app_only_depends_on_pgx(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            for rel in ("go.mod", "main.go", "server.go", "server_test.go"):
                self.assertTrue((p / rel).exists(), rel)
            # politica: libreria estandar + el driver de Postgres (Go no trae uno); nada mas como dependencia directa
            mod = (p / "go.mod").read_text()
            direct = [ln.split()[1] for ln in mod.splitlines() if ln.startswith("require ") and "(" not in ln]
            direct += [ln.split()[0] for ln in mod.splitlines() if ln.startswith("\t") and "// indirect" not in ln]
            self.assertEqual(direct, ["github.com/jackc/pgx/v5"])
            self.assertTrue((p / "go.sum").exists())
            self.assertIn("go %s" % sk.RT["go"], (p / "go.mod").read_text())

    def test_nextjs_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "nextjs", "--db", "postgres", "--with-app", "--out", tmp]), 0)
            p = pathlib.Path(tmp)
            self.assertTrue((p / "package-lock.json").exists())
            self.assertTrue((p / "public").is_dir())  # el Dockerfile copia public/
            self.assertIn("standalone", (p / "next.config.mjs").read_text())

    def test_spa_apps_serve_health_and_copy_the_real_output(self):
        for stack, out in (("react", "/app/dist "), ("angular", "/app/dist/app/browser ")):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(sk.main(["--stack", stack, "--with-app", "--out", tmp]), 0)
                p = pathlib.Path(tmp)
                self.assertIn(out, (p / "Dockerfile").read_text())
                self.assertNotIn("TODO", (p / "Dockerfile").read_text())
                self.assertIn("/health", (p / "nginx.conf").read_text())
                self.assertTrue((p / "package-lock.json").exists())

    def test_remaining_apps(self):
        cases = {
            "laravel": ("composer.lock", "artisan", "routes/api.php"),
            "rails": ("Gemfile.lock", "bin/rails", "app/controllers/items_controller.rb"),
            "quarkus": ("pom.xml", "mvnw", "src/main/java/com/example/app/ItemResource.java"),
        }
        for stack, files in cases.items():
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(sk.main(["--stack", stack, "--db", "postgres", "--with-app", "--out", tmp]), 0)
                p = pathlib.Path(tmp)
                for rel in files:
                    self.assertTrue((p / rel).exists(), f"{stack}: {rel}")
                for rel in files[1:2]:  # los scripts se ejecutan: necesitan permiso de ejecucion
                    self.assertTrue(os.access(p / rel, os.X_OK), f"{stack}: {rel}")
                self.assertTrue((p / "Dockerfile").exists(), stack)  # Rails sin app no tiene; con app si
                self.assertFalse((p / ".env").exists(), stack)  # nunca se incluyen secretos reales
                self.assertFalse((p / "config/master.key").exists(), stack)

    def test_with_app_unsupported_stack(self):
        original = sk.STARTER_APPS
        sk.STARTER_APPS = ("fastapi",)  # los 12 stacks ya tienen app: simula uno sin ella
        try:
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(sk.main(["--stack", "rails", "--with-app", "--out", tmp]), 2)
        finally:
            sk.STARTER_APPS = original

    def test_generated_python_tooling_is_lint_exempt(self):
        for rel, content, _m, _e in sk.build_files("d", "fastapi", "none", "none", "none", "@o/t"):
            if rel.endswith(".py"):
                self.assertIn("# ruff: noqa", content, rel)




class ExistingProjectTests(unittest.TestCase):
    """Adopcion en un proyecto que ya existe: el kit respeta su gestor de paquetes y su runtime."""

    def gen(self, stack, files):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            for name, content in files.items():
                (p / name).write_text(content)
            self.assertEqual(sk.main(["--stack", stack, "--db", "postgres", "--out", tmp]), 0)
            return {f: (p / f).read_text() for f in (".github/workflows/ci.yml", "Dockerfile")}

    def test_pnpm_project(self):
        out = self.gen("nextjs", {"package.json": '{"scripts": {"build": "next build"}}', "pnpm-lock.yaml": "x"})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("pnpm install --frozen-lockfile --config.strict-dep-builds=false", ci)
        self.assertIn("corepack enable", ci)
        self.assertIn("no define el script lint", ci)  # no tiene lint: no debe romper el CI
        self.assertNotIn("--if-present", ci)  # pnpm se lo pasaria al script
        self.assertNotIn("npm ci", ci)
        self.assertIn("COPY package.json pnpm-lock.yaml ./", out["Dockerfile"])

    def test_npm_project_with_scripts_is_unchanged(self):
        out = self.gen("nextjs", {"package.json": '{"scripts": {"lint": "x", "test": "x", "build": "x"}}'})
        self.assertIn("npm ci", out[".github/workflows/ci.yml"])
        self.assertNotIn("--if-present", out[".github/workflows/ci.yml"])

    def test_declared_python_runtime_is_respected(self):
        out = self.gen("django", {"runtime.txt": "python-3.10.8\n"})
        self.assertIn('python-version: "3.10"', out[".github/workflows/ci.yml"])
        self.assertIn("FROM python:3.10", out["Dockerfile"])

    def test_malformed_package_json_does_not_crash(self):
        self.gen("express", {"package.json": "{no es json"})

    def test_bun_project(self):
        out = self.gen("angular", {"package.json": '{"scripts": {"build": "ng build", "test": "vitest"}}', "bun.lock": "x"})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("oven-sh/setup-bun@v", ci)
        self.assertIn("bun install --frozen-lockfile", ci)
        self.assertIn("no define el script lint", ci)
        self.assertIn("bun run test --watch=false", ci)
        self.assertIn("bun audit", ci)
        self.assertNotIn("npm ", ci)
        self.assertNotIn("cache: npm", ci)  # setup-node no sabe cachear bun
        self.assertIn("bun install --frozen-lockfile", out["Dockerfile"])
        self.assertIn("COPY package.json bun.lock* ./", out["Dockerfile"])

    def test_pnpm_angular_passes_test_flags(self):
        out = self.gen("angular", {"package.json": '{"scripts": {"test": "ng test"}}', "pnpm-lock.yaml": "x"})
        self.assertIn("pnpm run test --watch=false", out[".github/workflows/ci.yml"])
        self.assertNotIn("npm test", out[".github/workflows/ci.yml"])

    def test_existing_workflow_is_kept_and_factory_one_goes_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            (p / ".github/workflows").mkdir(parents=True)
            (p / ".github/workflows/ci.yml").write_text("name: mi ci\n")
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            self.assertEqual((p / ".github/workflows/ci.yml").read_text(), "name: mi ci\n")
            aside = p / ".github/starter-workflows/ci.yml"
            self.assertIn("quality", aside.read_text())
            self.assertFalse((p / ".github/workflows/ci.starter.yml").exists())  # dentro de workflows/ se ejecutaria

    def gen_tree(self, stack, files):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            for name, content in files.items():
                (p / name).parent.mkdir(parents=True, exist_ok=True)
                (p / name).write_text(content)
            self.assertEqual(sk.main(["--stack", stack, "--out", tmp]), 0)
            return {f: (p / f).read_text() if (p / f).exists() else "" for f in (".github/workflows/ci.yml", "Dockerfile")}

    def test_python_requirements_folder(self):
        out = self.gen_tree("django", {"manage.py": "", "requirements/development.txt": "-r base.txt\n",
                                       "requirements/base.txt": "django\n", "requirements/production.txt": "-r base.txt\n"})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("pip install -r requirements/development.txt", ci)
        self.assertIn("pip-audit -r requirements/development.txt", ci)
        self.assertIn('cache-dependency-path: "requirements/*.txt"', ci)  # sin esto setup-python falla
        self.assertNotIn("-r requirements.txt", ci)
        self.assertIn("pip install --no-cache-dir -r requirements/production.txt", out["Dockerfile"])

    def test_python_requirements_txt_plus_dev_folder(self):
        out = self.gen_tree("django", {"requirements.txt": "-r requirements/production.txt\n",
                                       "requirements/development.txt": "pytest\n", "requirements/production.txt": ""})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("pip install -r requirements.txt\n", ci)
        self.assertIn("pip install -r requirements/development.txt\n", ci)

    def test_python_pyproject_only(self):
        out = self.gen_tree("fastapi", {"pyproject.toml": '[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest"]\n'})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn('pip install -e ".[dev]"', ci)
        self.assertIn('cache-dependency-path: "pyproject.toml"', ci)
        self.assertNotIn("requirements.txt", ci.split("Install")[1].split("Lint")[0])

    def test_prettier_project_ignores_kit_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            (p / "package.json").write_text('{"scripts": {"test": "prettier --check ."}}')
            (p / ".prettierignore").write_text("dist\n")
            self.assertEqual(sk.main(["--stack", "nextjs", "--out", tmp]), 0)
            ignore = (p / ".prettierignore").read_text()
            self.assertTrue(ignore.startswith("dist\n"))  # lo del usuario queda intacto
            for entry in (".claude/", "evals/", "intent/_templates/", "CLAUDE.md", "SDLC-README.md"):
                self.assertIn(entry + "\n", ignore)
            self.assertNotIn("intent/\n", ignore)
            self.assertEqual(sk.main(["--update", "--out", tmp]), 0)
            self.assertEqual((p / ".prettierignore").read_text().count(sk.PRETTIER_BEGIN), 1)  # idempotente

    def test_no_prettier_no_ignore_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            self.assertFalse((pathlib.Path(tmp) / ".prettierignore").exists())

    def test_laravel_uses_own_lint_and_frontend_package_manager(self):
        out = self.gen_tree("laravel", {"composer.json": '{"scripts": {"lint": "mago lint", "test": "pest"}}',
                                        "package.json": '{"scripts": {"build": "vite build"}}', "pnpm-lock.yaml": "x"})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("composer lint", ci)
        self.assertIn("composer test", ci)
        self.assertNotIn("pint", ci)
        self.assertIn("pnpm install --frozen-lockfile", ci)
        self.assertIn("pnpm run build", ci)
        self.assertNotIn("npm run build --if-present", ci)

    def test_laravel_without_pint_skips_lint(self):
        out = self.gen_tree("laravel", {"composer.json": '{"require": {"laravel/framework": "^13"}}'})
        self.assertIn("no trae laravel/pint", out[".github/workflows/ci.yml"])

    def test_system_packages_are_taken_from_existing_ci(self):
        out = self.gen_tree("rails", {".github/workflows/test.yml":
                                      "jobs:\n  t:\n    steps:\n      - run: sudo apt-get update && "
                                      "sudo apt-get install --no-install-recommends -y libvips ffmpeg\n"})
        ci = out[".github/workflows/ci.yml"]
        self.assertIn("sudo apt-get install --no-install-recommends -y libvips ffmpeg", ci)
        self.assertLess(ci.index("Dependencias del sistema"), ci.index("- name: Install"))

    def test_frontend_does_not_copy_env_example(self):
        out = self.gen_tree("nextjs", {"package.json": '{"scripts": {"build": "next build"}}', ".env.example": "X=1\n"})
        self.assertNotIn("cp .env.example .env", out[".github/workflows/ci.yml"])

    def test_node_env_example_is_copied(self):
        out = self.gen_tree("express", {"package.json": '{"scripts": {"test": "jest"}}', ".env.example": "PORT=3000\n"})
        self.assertIn("[ -f .env ] || cp .env.example .env", out[".github/workflows/ci.yml"])

    def test_agents_md_is_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            (p / "AGENTS.md").write_text("# reglas del equipo\n")
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            claude = (p / "CLAUDE.md").read_text()
            self.assertTrue(claude.startswith("@AGENTS.md\n"))
            self.assertEqual(sk.main(["--update", "--out", tmp]), 0)
            self.assertFalse((p / "CLAUDE.starter.md").exists())  # --update no ve diferencias falsas


class AdoptDotnetTests(unittest.TestCase):
    def test_nuget_vulnerabilities_do_not_break_restore_until_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            ci = pathlib.Path(tmp) / ".github/workflows/ci.yml"
            self.assertEqual(sk.main(["--stack", "dotnet", "--adopt", "--out", tmp]), 0)
            text = ci.read_text()
            self.assertIn("dotnet restore -p:NuGetAudit=false", text)
            self.assertIn("dotnet test -p:NuGetAudit=false", text)
            self.assertIn("dotnet build --no-restore -p:NuGetAudit=false", text)
            self.assertIn("dotnet list package --vulnerable", text)  # la auditoria propia sigue informando
            yaml.safe_load(text)
            self.assertEqual(sk.main(["--strict", "audit", "--out", tmp]), 0)
            text = ci.read_text()
            self.assertNotIn("NuGetAudit", text)
            self.assertIn("          dotnet restore\n", text)


class RunCiLocallyTests(unittest.TestCase):
    def test_continue_on_error_is_tolerated_like_github(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp)
            (p / ".github/workflows").mkdir(parents=True)
            (p / ".github/workflows/x.yml").write_text(
                "jobs:\n  quality:\n    steps:\n"
                "      - name: lint\n        continue-on-error: true\n        run: exit 3\n"
                "      - name: test\n        run: touch ran\n")
            r = subprocess.run([sys.executable, str(ROOT / "tools/run_ci_locally.py"), tmp, "--workflow",
                                ".github/workflows/x.yml"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertTrue((p / "ran").exists())  # el paso tolerado no detuvo el siguiente
            self.assertIn("fallo tolerado", r.stdout)


class AdoptModeTests(unittest.TestCase):
    def test_adopt_then_strict_by_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            ci = pathlib.Path(tmp) / ".github/workflows/ci.yml"
            self.assertEqual(sk.main(["--stack", "fastapi", "--adopt", "--out", tmp]), 0)
            self.assertEqual(ci.read_text().count("continue-on-error"), 2)  # lint y auditoria, nada mas
            self.assertEqual(sk.main(["--strict", "lint", "--out", tmp]), 0)
            self.assertEqual(ci.read_text().count("continue-on-error"), 1)
            self.assertIn("adopcion:audit", ci.read_text())
            self.assertEqual(sk.main(["--update", "--out", tmp]), 0)  # update no revierte el modo
            self.assertEqual(ci.read_text().count("continue-on-error"), 1)
            self.assertEqual(sk.main(["--strict", "all", "--out", tmp]), 0)
            self.assertNotIn("continue-on-error", ci.read_text())
            meta = json.loads((pathlib.Path(tmp) / ".claude/factory.json").read_text())
            self.assertFalse(meta["adopt"])

    def test_default_is_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            self.assertNotIn("continue-on-error", (pathlib.Path(tmp) / ".github/workflows/ci.yml").read_text())


class DeployWorkflowTests(unittest.TestCase):
    def test_every_target_generates_valid_yaml(self):
        import yaml
        combos = [(st, c, "none") for st in ("fastapi", "go") for c in ("aws", "azure", "gcp")]
        combos += [("nextjs", "none", "vercel"), ("react", "none", "netlify")]
        for stack, cloud, deploy in combos:
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(sk.main(["--stack", stack, "--cloud", cloud, "--deploy", deploy, "--out", tmp]), 0)
                data = yaml.safe_load((pathlib.Path(tmp) / ".github/workflows/deploy.yml").read_text())
                self.assertIn("workflow_dispatch", data[True])  # manual: nunca despliega solo
                self.assertEqual(data["jobs"]["deploy"]["environment"], "production")

    def test_no_deploy_workflow_without_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "fastapi", "--out", tmp]), 0)
            self.assertFalse((pathlib.Path(tmp) / ".github/workflows/deploy.yml").exists())


class EvalAndMetricsTests(unittest.TestCase):
    def test_add_eval_appends_case_and_runs_evals(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            subprocess.run(["git", "init", "-q", tmp], check=True)
            cases = pathlib.Path(tmp) / "evals/hook_cases.json"
            before = len(json.loads(cases.read_text()))
            r = subprocess.run([sys.executable, "scripts/add_eval.py", "borrado de raiz", "--tool", "Bash",
                                "--command", "rm -rf /", "--expect", "block"],
                               cwd=tmp, capture_output=True, text=True)
            self.assertIn("Caso agregado", r.stdout)
            self.assertEqual(len(json.loads(cases.read_text())), before + 1)
            dup = subprocess.run([sys.executable, "scripts/add_eval.py", "borrado de raiz", "--tool", "Bash",
                                  "--command", "x", "--expect", "block"], cwd=tmp, capture_output=True, text=True)
            self.assertNotEqual(dup.returncode, 0)  # no permite nombres repetidos
            self.assertEqual(len(json.loads(cases.read_text())), before + 1)

    def test_metrics_github_flag_is_wired(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sk.main(["--stack", "go", "--out", tmp]), 0)
            src = (pathlib.Path(tmp) / "scripts/metrics.py").read_text()
            ast.parse(src)
            self.assertIn("--github", src)
            self.assertIn("lead_time_h_mediana", src)


class E2EPlanTests(unittest.TestCase):
    def names(self, event, files):
        return [s["stack"] for s in e2e_plan.plan(event, files)]

    def test_main_and_manual_run_everything(self):
        for event in ("push", "workflow_dispatch", "schedule"):
            self.assertEqual(len(self.names(event, [])), len(sk.STARTER_APPS))

    def test_shared_changes_run_everything(self):
        for f in ("starterkit.py", "tools/run_ci_locally.py", ".github/workflows/e2e.yml"):
            self.assertEqual(len(self.names("pull_request", [f])), len(sk.STARTER_APPS), f)

    def test_one_app_runs_only_that_stack(self):
        self.assertEqual(self.names("pull_request", ["starter_apps/go/server.go", "README.md"]), ["go"])
        self.assertEqual(sorted(self.names("pull_request", ["starter_apps/go/a.go", "starter_apps/rails/Gemfile"])),
                         ["go", "rails"])

    def test_docs_and_tests_only_run_nothing(self):
        self.assertEqual(self.names("pull_request", ["README.md", "tests/test_tools.py"]), [])


class DependabotTests(unittest.TestCase):
    def test_groups_minor_updates_and_angular_together(self):
        for stack in sk.STACKS:
            cfg = yaml.safe_load(sk.dependabot_yml(stack))
            for entry in cfg["updates"]:
                self.assertEqual(entry["groups"]["menores"]["update-types"], ["minor", "patch"], stack)
        ng = [e for e in yaml.safe_load(sk.dependabot_yml("angular"))["updates"] if e["package-ecosystem"] == "npm"][0]
        self.assertIn("@angular/*", ng["groups"]["angular"]["patterns"])
        self.assertEqual(list(ng["groups"])[0], "angular")  # el primer grupo que coincide gana
        self.assertEqual(ng["ignore"][0]["dependency-name"], "typescript")

    def test_repo_dependabot_covers_every_starter_app(self):
        cfg = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
        dirs = set()
        for e in cfg["updates"]:
            dirs.update(e.get("directories") or [e["directory"]])
        for stack in sk.STARTER_APPS:
            if stack in ("fastapi", "django"):
                continue  # sus pins los actualiza tools/update_versions.py
            self.assertTrue(any(d.startswith(f"/starter_apps/{stack}") for d in dirs), stack)


if __name__ == "__main__":
    unittest.main()
