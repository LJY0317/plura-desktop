"""Release/distribution tests that do not require GitHub or a real installer run."""

from __future__ import annotations

from pathlib import Path
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "scripts/render-macos-release-installer.py"
TEMPLATE = ROOT / "scripts/install-plura-desktop-macos.sh"
STANDALONE_BUILDER = ROOT / "scripts/build-macos-standalone.sh"
DMG_BUILDER = ROOT / "scripts/build-macos-release-dmg.sh"
RELEASE_WORKFLOW = ROOT / ".github/workflows/release.yml"
PYPI_WORKFLOW = ROOT / ".github/workflows/publish-pypi.yml"
WORKFLOW_DIR = ROOT / ".github/workflows"


class ReleaseDistributionTests(unittest.TestCase):
    def test_macos_builders_match_current_chatgpt_minimum_os(self):
        standalone = STANDALONE_BUILDER.read_text(encoding="utf-8")
        dmg = DMG_BUILDER.read_text(encoding="utf-8")
        self.assertIn('MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-14.0}"', standalone)
        self.assertIn("arm64-apple-macos14.0", dmg)
        self.assertIn("x86_64-apple-macos14.0", dmg)
        self.assertIn("<key>LSMinimumSystemVersion</key><string>14.0</string>", dmg)
        self.assertNotIn("macos12.0", dmg)
        self.assertNotIn("<string>12.0</string>", dmg)

    def test_release_workflow_keeps_non_notarized_dmg_as_prerelease(self):
        source = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("! -name '*-macOS-signed.dmg'", source)
        self.assertIn("! -name '*-macOS-unsigned.dmg'", source)
        self.assertIn("--prerelease", source)
        self.assertIn("--latest", source)
        self.assertNotIn("--latest=false", source)
        self.assertNotIn("--prerelease=false", source)

    def test_release_workflow_is_immutable_and_attests_final_assets(self):
        source = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("workflow_dispatch:", source)
        self.assertIn("PLURA_RELEASE_TAG:", source)
        self.assertIn("ref: ${{ env.PLURA_RELEASE_TAG }}", source)
        self.assertIn("published releases are immutable", source)
        self.assertNotIn("--clobber", source)
        self.assertIn("--draft", source)
        self.assertIn('gh release upload "$PLURA_RELEASE_TAG" ./*', source)
        self.assertIn('gh release edit "$PLURA_RELEASE_TAG" --draft=false', source)
        self.assertEqual(source.count("gh release edit"), 1)
        self.assertIn("cleanup_draft", source)
        self.assertRegex(source, r"actions/attest@[0-9a-f]{40} # v4")
        self.assertIn("subject-checksums: release/SHA256SUMS", source)
        self.assertIn("attestations: write", source)
        self.assertIn("id-token: write", source)
        self.assertRegex(source, r"actions/upload-artifact@[0-9a-f]{40} # v7")
        self.assertRegex(source, r"actions/download-artifact@[0-9a-f]{40} # v8")
        self.assertIn("RELEASE-METADATA.json", source)
        self.assertIn('"sourceTag"', source)
        self.assertIn('"sourceCommit"', source)
        self.assertIn('"workflowCommit"', source)
        self.assertIn("verify-published-release:", source)
        self.assertIn("needs: publish", source)
        self.assertIn("attestations: read", source)
        self.assertIn('python scripts/verify-release.py "$PLURA_RELEASE_TAG"', source)

    def test_pypi_workflow_uses_manual_trusted_publishing_without_token_secret(self):
        source = PYPI_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", source)
        self.assertIn("ref: ${{ inputs.tag }}", source)
        self.assertIn("default: false", source)
        self.assertIn("if: ${{ inputs.publish }}", source)
        self.assertIn("name: pypi", source)
        self.assertIn("id-token: write", source)
        self.assertIn("attestations: read", source)
        self.assertIn("gh release download", source)
        self.assertIn(".immutable", source)
        self.assertIn("SHA256SUMS", source)
        self.assertIn("RELEASE-METADATA.json", source)
        self.assertIn("gh attestation verify", source)
        self.assertNotIn("python -m build", source)
        self.assertIn(
            "pypa/gh-action-pypi-publish@dc37677b2e1c63e2034f94d8a5b11f265b73ba33",
            source,
        )
        self.assertIn("packages-dir: dist/", source)
        self.assertNotIn("password:", source)

    def test_all_external_workflow_actions_are_pinned_to_commit_shas(self):
        pinned = re.compile(r"^\s*(?:-\s*)?uses:\s+[^@\s]+@[0-9a-f]{40}(?:\s+#\s+\S.*)?$")
        for path in sorted(WORKFLOW_DIR.glob("*.yml")):
            with self.subTest(workflow=path.name):
                for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if "uses:" not in line:
                        continue
                    self.assertRegex(
                        line,
                        pinned,
                        msg=f"{path.name}:{line_number} must pin an immutable action commit SHA",
                    )

    def test_renderer_binds_release_metadata_without_leaving_template_tokens(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-render-", dir=ROOT) as root:
            output = Path(root) / "install.sh"
            sha = "a" * 64
            subprocess.run(
                [
                    sys.executable,
                    str(RENDERER),
                    "--template",
                    str(TEMPLATE),
                    "--output",
                    str(output),
                    "--repository",
                    "example/plura-desktop",
                    "--tag",
                    "v0.1.0",
                    "--version",
                    "0.1.0",
                    "--wheel",
                    "plura_desktop-0.1.0-py3-none-any.whl",
                    "--sha256",
                    sha,
                    "--standalone-arm64",
                    "plura-desktop-macos-arm64.zip",
                    "--standalone-arm64-sha256",
                    "c" * 64,
                    "--standalone-x86-64",
                    "plura-desktop-macos-x86_64.zip",
                    "--standalone-x86-64-sha256",
                    "d" * 64,
                ],
                check=True,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertNotIn("@@PLURA_", rendered)
            self.assertIn('RELEASE_MODE="release"', rendered)
            self.assertIn('RELEASE_REPOSITORY="example/plura-desktop"', rendered)
            self.assertIn('RELEASE_TAG="v0.1.0"', rendered)
            self.assertIn(f'RELEASE_WHEEL_SHA256="{sha}"', rendered)
            self.assertIn('RELEASE_STANDALONE_ARM64="plura-desktop-macos-arm64.zip"', rendered)
            self.assertIn('RELEASE_STANDALONE_X86_64="plura-desktop-macos-x86_64.zip"', rendered)
            if os.name != "nt":
                self.assertTrue(output.stat().st_mode & 0o100)

    def test_renderer_rejects_tag_version_mismatch(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-render-bad-", dir=ROOT) as root:
            result = subprocess.run(
                [
                    sys.executable,
                    str(RENDERER),
                    "--template",
                    str(TEMPLATE),
                    "--output",
                    str(Path(root) / "install.sh"),
                    "--repository",
                    "example/plura-desktop",
                    "--tag",
                    "v9.9.9",
                    "--version",
                    "0.1.0",
                    "--wheel",
                    "plura_desktop-0.1.0-py3-none-any.whl",
                    "--sha256",
                    "b" * 64,
                    "--standalone-arm64",
                    "plura-desktop-macos-arm64.zip",
                    "--standalone-arm64-sha256",
                    "c" * 64,
                    "--standalone-x86-64",
                    "plura-desktop-macos-x86_64.zip",
                    "--standalone-x86-64-sha256",
                    "d" * 64,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--tag must be exactly v<version>", result.stderr)

    def test_macos_installer_uses_checksum_bound_no_index_wheel_install(self):
        source = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("shasum -a 256", source)
        self.assertIn("--no-deps --no-index", source)
        self.assertIn("--standalone", source)
        self.assertIn("_diagnose-cli", source)
        self.assertIn("install-record", source)
        self.assertIn("codesign --verify --strict", source)
        self.assertIn("schema=3", source)
        self.assertNotIn("curl -fsSL", source)

    def test_guided_updater_can_follow_prerelease_only_distribution(self):
        source = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("api.github.com/repos/${RELEASE_REPOSITORY}/releases?per_page=1", source)
        self.assertIn("/usr/bin/plutil -extract 0.tag_name raw", source)
        self.assertIn("releases/download/\\$tag/install-plura-desktop-macos.sh", source)
        self.assertNotIn("releases/latest/download/install-plura-desktop-macos.sh", source)
        self.assertIn("if [ -t 0 ]; then", source)
        self.assertIn('echo "Update finished. Press Return to close."', source)

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_updater_recovers_an_interrupted_installer_download(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-download-", dir=ROOT) as root:
            home = Path(root)
            archive = self.runtime_archive(home)
            rendered = home / "installer.sh"
            rendered.write_text(TEMPLATE.read_text().replace("@@PLURA_RELEASE_MODE@@", "release"))
            env = {**os.environ, "HOME": root}
            subprocess.run(
                ["/bin/sh", str(rendered), "--standalone", str(archive), "--version", "0.1.0",
                 "--standalone-sha256", hashlib.sha256(archive.read_bytes()).hexdigest(), "--cli-only"],
                env=env, capture_output=True, text=True, check=True,
            )
            tools = home / "Applications/Plura Desktop Tools"
            updater = tools / "Update Plura Desktop.command"
            staging = tools / ".update-download"
            unrelated = tools / ".keep"
            unrelated.write_text("preserve")
            shims = home / "shims"
            shims.mkdir()
            curl = shims / "curl"
            curl.write_text(r'''#!/bin/sh
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then output=$2; break; fi
  shift
done
case "$output" in
  */releases.json)
    [ ! -e "$(dirname "$output")/install.sh" ] || exit 31
    printf '[{"tag_name":"v0.1.1"}]\n' > "$output"
    ;;
  */install.sh)
    if [ "${PLURA_TEST_INTERRUPT:-}" = 1 ]; then
      printf 'partial! (\n' > "$output"
      kill -KILL "$PPID"
      exit 1
    fi
    printf '#!/bin/sh\ntouch "$HOME/fixture-applied"\n' > "$output"
    ;;
  *) exit 32 ;;
esac
''')
            curl.chmod(0o700)
            env["PATH"] = f"{shims}:{env['PATH']}"
            killed = subprocess.run(
                ["/bin/sh", str(updater)], env={**env, "PLURA_TEST_INTERRUPT": "1"},
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(killed.returncode, -9, killed.stderr)
            self.assertTrue((staging / "install.sh").is_file())
            subprocess.run(
                ["/bin/sh", str(updater)], env=env, capture_output=True, text=True, check=True, timeout=15,
            )
            self.assertTrue((home / "fixture-applied").exists())
            self.assertFalse(staging.exists())
            self.assertEqual(unrelated.read_text(), "preserve")

    @staticmethod
    def runtime_archive(home: Path) -> Path:
        source = home / "standalone.c"
        source.write_text(
            '#include <stdio.h>\n#include <string.h>\n'
            'int main(int argc, char **argv) { '
            'if (argc > 1 && strstr(argv[1], "-default-shortcut")) { '
            'for (int i=1; i<argc; i++) printf("%s%s", i==1 ? "" : " ", argv[i]); puts(""); '
            '} else puts("Plura Desktop 0.1.0"); return 0; }\n',
            encoding="utf-8",
        )
        executable = home / "plura-desktop-standalone"
        subprocess.run(["xcrun", "clang", str(source), "-o", str(executable)], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", str(executable)], check=True)
        archive = home / "runtime.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.write(executable, "plura-desktop/plura-desktop")
            bundle.writestr("plura-desktop/_internal/owned-runtime-resource", "support file")
        return archive

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_folder_runtime_update_and_removal_own_support_files(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-folder-", dir=ROOT) as root:
            home = Path(root)
            archive = self.runtime_archive(home)
            user_data = home / ".codex-profile2/keep"
            user_data.parent.mkdir()
            user_data.write_text("user data", encoding="utf-8")
            env = {**os.environ, "HOME": str(home)}
            arguments = ["/bin/sh", str(TEMPLATE), "--standalone", str(archive),
                         "--standalone-sha256", hashlib.sha256(archive.read_bytes()).hexdigest(),
                         "--version", "0.1.0", "--cli-only"]
            runtime = home / "Library/Application Support/PluraDesktop/distribution/cli-runtime"
            for _ in range(2):
                subprocess.run(arguments, env=env, capture_output=True, text=True, check=True)
                self.assertEqual((runtime / "_internal/owned-runtime-resource").read_text(), "support file")
            uninstall = home / "Applications/Plura Desktop Tools/Uninstall Plura Desktop.command"
            subprocess.run(["/bin/sh", str(uninstall)], input="REMOVE\n", env=env, capture_output=True, text=True, check=True)
            self.assertFalse(runtime.exists())
            self.assertEqual(user_data.read_text(), "user data")

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_default_shortcut_hooks_require_opt_in_record(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-shortcut-", dir=ROOT) as root:
            home = Path(root)
            archive = self.runtime_archive(home)
            env = {**os.environ, "HOME": str(home)}
            arguments = ["/bin/sh", str(TEMPLATE), "--standalone", str(archive),
                         "--standalone-sha256", hashlib.sha256(archive.read_bytes()).hexdigest(),
                         "--version", "0.1.0", "--cli-only"]
            shortcut = home / "Applications/ChatGPT Profile 1.app"
            shortcut.mkdir(parents=True)
            (shortcut / "foreign").write_text("preserve")
            result = subprocess.run(arguments, env=env, capture_output=True, text=True, check=True)
            self.assertNotIn("refresh-default-shortcut", result.stdout)
            self.assertEqual((shortcut / "foreign").read_text(), "preserve")
            meta = home / "Library/Application Support/PluraDesktop"
            record = meta / "default-shortcut.json"
            self.assertFalse(record.exists())
            # The fake CLI only echoes lifecycle calls; actual path/identity checks
            # are exercised in the adapter tests.
            record.write_text("{}")
            result = subprocess.run(arguments, env=env, capture_output=True, text=True, check=True)
            self.assertIn("refresh-default-shortcut", result.stdout)
            uninstall = home / "Applications/Plura Desktop Tools/Uninstall Plura Desktop.command"
            result = subprocess.run(["/bin/sh", str(uninstall)], input="CANCEL\n", env=env,
                                    capture_output=True, text=True, check=True)
            self.assertIn("uninstall-default-shortcut", result.stdout)
            self.assertNotIn("uninstall-default-shortcut --yes", result.stdout)
            self.assertTrue(uninstall.exists())
            result = subprocess.run(["/bin/sh", str(uninstall)], input="REMOVE\n", env=env,
                                    capture_output=True, text=True, check=True)
            self.assertIn("uninstall-default-shortcut --yes", result.stdout)
            self.assertEqual((shortcut / "foreign").read_text(), "preserve")

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_install_recovers_after_kill_at_runtime_and_record_boundaries(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-crash-", dir=ROOT) as root:
            home = Path(root)
            archive = self.runtime_archive(home)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            env = {**os.environ, "HOME": root}
            arguments = ["/bin/sh", str(TEMPLATE), "--standalone", str(archive),
                         "--version", "0.1.0", "--cli-only", "--standalone-sha256"]
            subprocess.run([*arguments, digest], env=env, capture_output=True, text=True, check=True)
            meta = home / "Library/Application Support/PluraDesktop"
            runtime = meta / "distribution/cli-runtime"
            record = meta / "distribution/install-record"
            launcher = meta / "bin/plura-desktop"
            original_ids = tuple(path.stat().st_ino for path in (runtime, record, launcher))
            original_record = record.read_bytes()
            user_data = home / "unrelated-data"
            user_data.write_text("preserve")
            shims = home / "shims"
            shims.mkdir()
            mv = shims / "mv"
            mv.write_text(
                '#!/bin/sh\n'
                'case "$PLURA_TEST_INTERRUPT:$*" in\n'
                ' before-record:*".guided-install/new-record "*) kill -KILL "$PPID"; exit 1 ;;\n'
                'esac\n'
                '/bin/mv "$@" || exit $?\n'
                'case "$PLURA_TEST_INTERRUPT:$*" in\n'
                ' old-runtime:*".guided-install/old-runtime") kill -KILL "$PPID" ;;\n'
                ' after-record:*".guided-install/new-record "*) kill -KILL "$PPID" ;;\n'
                'esac\n'
            )
            mv.chmod(0o700)
            for boundary in ("old-runtime", "before-record"):
                with self.subTest(boundary=boundary):
                    interrupted = subprocess.run(
                        [*arguments, digest], capture_output=True, text=True,
                        env={**env, "PATH": f"{shims}:{env['PATH']}", "PLURA_TEST_INTERRUPT": boundary},
                        timeout=25,
                    )
                    self.assertEqual(interrupted.returncode, -9, interrupted.stderr)
                    self.assertTrue((meta / ".guided-install/old-runtime").is_dir())
                    # Stop on a bad candidate after startup recovery, before allowing another update.
                    recovered = subprocess.run([*arguments, "0" * 64], env=env, capture_output=True,
                                               text=True, timeout=25)
                    self.assertIn("checksum", recovered.stdout + recovered.stderr)
                    self.assertFalse((meta / ".guided-install").exists())
                    self.assertEqual(tuple(path.stat().st_ino for path in (runtime, record, launcher)), original_ids)
                    self.assertEqual(record.read_bytes(), original_record)
                    self.assertEqual(user_data.read_text(), "preserve")
                    subprocess.run([str(launcher), "--version"], env=env, capture_output=True, check=True)
            committed = subprocess.run(
                [*arguments, digest], capture_output=True, text=True,
                env={**env, "PATH": f"{shims}:{env['PATH']}", "PLURA_TEST_INTERRUPT": "after-record"},
                timeout=25,
            )
            self.assertEqual(committed.returncode, -9, committed.stderr)
            committed_ids = tuple(path.stat().st_ino for path in (runtime, record, launcher))
            self.assertNotEqual(committed_ids, original_ids)
            recovered = subprocess.run([*arguments, "0" * 64], env=env, capture_output=True,
                                       text=True, timeout=25)
            self.assertIn("checksum", recovered.stdout + recovered.stderr)
            self.assertFalse((meta / ".guided-install").exists())
            self.assertEqual(tuple(path.stat().st_ino for path in (runtime, record, launcher)), committed_ids)
            self.assertEqual(user_data.read_text(), "preserve")
            subprocess.run([*arguments, digest], env=env, capture_output=True, text=True, check=True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_identity_rejects_other_volume_or_inode(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-reboot-", dir=ROOT) as root:
            home = Path(root)
            archive = self.runtime_archive(home)
            env = {**os.environ, "HOME": str(home)}
            arguments = ["/bin/sh", str(TEMPLATE), "--standalone", str(archive),
                         "--version", "0.1.0", "--cli-only"]
            subprocess.run(arguments, env=env, capture_output=True, text=True, check=True)
            record = home / "Library/Application Support/PluraDesktop/distribution/install-record"
            current = record.read_text()
            self.assertIn("schema=3\n", current)
            for changed in (
                re.sub(r"(?m)^runtime_identity=[^:]+:",
                       "runtime_identity=00000000-0000-0000-0000-000000000000:", current),
                re.sub(r"(?m)^(runtime_identity=[^:]+:)[0-9]+$", r"\g<1>0", current),
            ):
                record.write_text(changed)
                result = subprocess.run(arguments, env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("runtime identity changed", result.stdout + result.stderr)
            record.write_text(current)
            uninstall = home / "Applications/Plura Desktop Tools/Uninstall Plura Desktop.command"
            subprocess.run(["/bin/sh", str(uninstall)], input="REMOVE\n", env=env,
                           capture_output=True, text=True, check=True)
            self.assertFalse(record.exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS installer integration test")
    def test_guided_update_refuses_running_profile_before_runtime_swap(self):
        with tempfile.TemporaryDirectory(prefix="plura-release-running-", dir=ROOT) as root:
            home = Path(root)
            meta = home / "Library/Application Support/PluraDesktop"
            meta.mkdir(parents=True)
            control = meta / "plura-desktop"
            control.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"state": "running"}\'\n', encoding="utf-8")
            control.chmod(0o700)
            (meta / "profile-2-install-manifest.json").write_text("{}\n", encoding="utf-8")
            archive = self.runtime_archive(home)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            env = dict(os.environ)
            env["HOME"] = str(home)
            result = subprocess.run(
                [
                    "/bin/sh",
                    str(TEMPLATE),
                    "--standalone",
                    str(archive),
                    "--standalone-sha256",
                    digest,
                    "--version",
                    "0.1.0",
                    "--cli-only",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Quit ChatGPT Profile 2 normally", result.stdout + result.stderr)
            self.assertFalse((meta / "distribution/cli-runtime").exists())


if __name__ == "__main__":
    unittest.main()
