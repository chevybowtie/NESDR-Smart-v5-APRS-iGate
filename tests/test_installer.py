"""Tests for ``install.sh`` and ``uninstall.sh``.

The scripts run for real, but ``sudo``, ``apt-get``, ``curl`` and ``python3``
are stand-ins that only record how they were called, so nothing is downloaded
or installed on the system.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="the installer is a Linux bash script",
)

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "install.sh"
UNINSTALL = ROOT / "uninstall.sh"

# Real tools the scripts may use; everything else is a stand-in or absent.
_REAL_TOOLS = (
    "bash sh env tar gzip cp rm mv mkdir rmdir mktemp grep ls cat chmod"
).split()

_PYTHON_STUB = """#!/bin/sh
echo "python3 $*" >> "$STUB_LOG"
if [ "$1" = "-c" ]; then
  case "$2" in
    *ensurepip*) [ ! -e "$STUB_FLAGS/no-venv" ]; exit ;;
    *version_info*) [ ! -e "$STUB_FLAGS/old-python" ]; exit ;;
  esac
fi
if [ "$1 $2" = "-m venv" ]; then
  mkdir -p "$3/bin"
  printf '#!/bin/sh\\necho "venv-python $*" >> "$STUB_LOG"\\n' > "$3/bin/python"
  printf '#!/bin/sh\\necho "neo-rx 0.0-test"\\n' > "$3/bin/neo-rx"
  : > "$3/bin/activate"
  chmod +x "$3/bin/python" "$3/bin/neo-rx"
fi
"""

_CURL_STUB = """#!/bin/sh
echo "curl $*" >> "$STUB_LOG"
output=""
while [ "$#" -gt 1 ]; do
  if [ "$1" = "-o" ]; then output=$2; fi
  shift
done
case "$1" in
  */releases/*) [ ! -e "$STUB_FLAGS/no-release" ] || exit 22 ;;
esac
cp "$STUB_ARCHIVE" "$output"
"""

_LOGGING_STUB = """#!/bin/sh
echo "{name} $*" >> "$STUB_LOG"
"""


@dataclass
class Result:
    code: int
    output: str
    terminal: str


class Sandbox:
    """An isolated home directory and PATH in which to run the scripts."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.stubs = root / "stubs"
        self.tools = root / "tools"
        self.flags = root / "flags"
        self.tmp = root / "tmp"
        self.log = root / "calls.log"
        self.archive = root / "archive.tar.gz"
        for directory in (self.home, self.stubs, self.tools, self.flags, self.tmp):
            directory.mkdir()
        self.log.touch()
        for name in _REAL_TOOLS:
            real = shutil.which(name)
            assert real is not None, name
            (self.tools / name).symlink_to(real)
        self.stub("python3", _PYTHON_STUB)
        self.stub("curl", _CURL_STUB)
        for name in ("sudo", "apt-get", "usermod"):
            self.stub(name, _LOGGING_STUB.format(name=name))
        self.make_archive()

    def stub(self, name: str, body: str | None = None) -> None:
        path = self.stubs / name
        path.write_text(body or _LOGGING_STUB.format(name=name), encoding="utf-8")
        path.chmod(0o755)

    def remove_command(self, name: str) -> None:
        for directory in (self.stubs, self.tools):
            (directory / name).unlink(missing_ok=True)

    def flag(self, name: str) -> None:
        (self.flags / name).touch()

    def make_archive(self, *, prefix: str = "", extra: str | None = None) -> None:
        """Build a miniature project archive like the one the installer fetches."""
        source = self.root / "project"
        shutil.rmtree(source, ignore_errors=True)
        files = {
            "pyproject.toml": 'name = "neo-rx"\n',
            "uninstall.sh": UNINSTALL.read_text(encoding="utf-8"),
            "src/neo_core/pyproject.toml": 'name = "neo-core"\n',
            "src/neo_aprs/pyproject.toml": 'name = "neo-aprs"\n',
            "src/stray.py": "",
        }
        if extra:
            files[extra] = ""
        for name, text in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        with tarfile.open(self.archive, "w:gz") as archive:
            for child in sorted(source.iterdir()):
                archive.add(child, arcname=prefix + child.name)

    @property
    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    def env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "PATH": f"{self.stubs}:{self.tools}",
            "TMPDIR": str(self.tmp),
            "TERM": "dumb",
            "STUB_LOG": str(self.log),
            "STUB_FLAGS": str(self.flags),
            "STUB_ARCHIVE": str(self.archive),
        }

    def run(
        self,
        script: Path,
        *args: str,
        answers: str | None = None,
        piped: bool = False,
        shell: str = "bash",
        text: str | None = None,
    ) -> Result:
        """Run a script.

        ``answers`` gives the process a terminal on which that text is typed;
        without it there is no terminal. ``piped`` feeds the script on
        standard input, as ``curl ... | bash`` does.
        """
        if piped:
            command = [str(self.tools / shell), "-s", "--", *args]
            stdin = (text or script.read_text(encoding="utf-8")).encode()
        else:
            command = [str(self.tools / shell), str(script), *args]
            stdin = b""

        typed = bytearray()
        controller = terminal = None
        preexec = None
        if answers is not None:
            pty = pytest.importorskip("pty")
            termios = pytest.importorskip("termios")
            controller, terminal = pty.openpty()
            name = os.ttyname(terminal)

            def preexec() -> None:
                # Make the pseudo-terminal this new session's /dev/tty.
                descriptor = os.open(name, os.O_RDWR)
                fcntl.ioctl(descriptor, termios.TIOCSCTTY, 0)

            def drain(source: int) -> None:
                try:
                    while data := os.read(source, 4096):
                        typed.extend(data)
                except OSError:
                    pass

            os.write(controller, answers.encode())
            reader = threading.Thread(target=drain, args=(controller,), daemon=True)
            reader.start()
        try:
            done = subprocess.run(
                command,
                input=stdin,
                capture_output=True,
                env=self.env(),
                cwd=self.root,
                start_new_session=True,
                preexec_fn=preexec,
                timeout=30,
            )
        finally:
            if terminal is not None:
                os.close(terminal)
                reader.join(timeout=2)
                os.close(controller)
        output = (done.stdout + done.stderr).decode(errors="replace")
        return Result(done.returncode, output, typed.decode(errors="replace"))


@pytest.fixture
def box(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def _installed(target: Path) -> bool:
    return (target / "extracted" / "pyproject.toml").is_file() and (
        target / ".venv" / "bin" / "python"
    ).is_file()


def _privileged(calls: list[str]) -> list[str]:
    return [c for c in calls if c.split()[0] in ("sudo", "apt-get", "usermod")]


# -- install.sh -------------------------------------------------------------------


@pytest.mark.parametrize("piped", [False, True], ids=["file", "piped"])
def test_installs_without_a_terminal_and_never_uses_sudo(
    box: Sandbox, piped: bool
) -> None:
    result = box.run(INSTALL, piped=piped)

    assert result.code == 0, result.output
    target = box.home / ".local/share/neo-rx"
    assert _installed(target)
    assert "no (no terminal to ask on)" in result.output
    assert "installation complete" in result.output
    assert _privileged(box.calls) == []
    # The temporary download directory is cleaned up.
    assert list(box.tmp.iterdir()) == []


def test_installs_all_local_packages_in_one_pip_command(box: Sandbox) -> None:
    box.run(INSTALL)

    source = box.home / ".local/share/neo-rx/extracted"
    assert (
        f"venv-python -m pip install -e {source}/src/neo_aprs "
        f"-e {source}/src/neo_core -e {source}"
    ) in box.calls


@pytest.mark.parametrize("piped", [False, True], ids=["file", "piped"])
@pytest.mark.parametrize("answer", ["y\n", "YES\n"])
def test_yes_answer_at_the_terminal_installs_radio_tools(
    box: Sandbox, piped: bool, answer: str
) -> None:
    result = box.run(INSTALL, answers=answer, piped=piped)

    assert result.code == 0, result.output
    assert result.terminal.count("[y/N]") == 1
    assert "Install radio tools (rtl-sdr direwolf)" in result.terminal
    assert _privileged(box.calls) == [
        "sudo apt-get update",
        "sudo apt-get install -y rtl-sdr direwolf",
    ]


@pytest.mark.parametrize("answer", ["n\n", "\n", "maybe\n"])
def test_other_answers_do_not_use_sudo(box: Sandbox, answer: str) -> None:
    result = box.run(INSTALL, answers=answer, piped=True)

    assert result.code == 0, result.output
    assert _privileged(box.calls) == []
    assert _installed(box.home / ".local/share/neo-rx")


def test_yes_option_installs_tools_but_never_changes_groups(box: Sandbox) -> None:
    result = box.run(INSTALL, "--yes")

    assert result.code == 0, result.output
    assert _privileged(box.calls) == [
        "sudo apt-get update",
        "sudo apt-get install -y rtl-sdr direwolf",
    ]


def test_only_missing_radio_tools_are_offered(box: Sandbox) -> None:
    box.stub("rtl_fm")

    box.run(INSTALL, "--yes")

    assert "sudo apt-get install -y direwolf" in box.calls


def test_no_question_when_radio_tools_are_present(box: Sandbox) -> None:
    box.stub("rtl_fm")
    box.stub("direwolf")

    result = box.run(INSTALL, answers="")

    assert result.code == 0, result.output
    assert "[y/N]" not in result.terminal
    assert "already installed" in result.output


def test_failed_radio_tool_install_does_not_stop_the_install(box: Sandbox) -> None:
    box.stub("sudo", "#!/bin/sh\nexit 1\n")

    result = box.run(INSTALL, "--yes")

    assert result.code == 0, result.output
    assert "continuing without them" in result.output
    assert _installed(box.home / ".local/share/neo-rx")


def test_without_sudo_prints_instructions(box: Sandbox) -> None:
    box.remove_command("sudo")

    result = box.run(INSTALL, "--yes")

    assert result.code == 0, result.output
    assert "apt-get install -y rtl-sdr direwolf" in result.output
    assert _privileged(box.calls) == []


@pytest.mark.parametrize("target_name", ["with space", "it's $here"])
def test_target_directory_with_awkward_characters(
    box: Sandbox, target_name: str
) -> None:
    target = box.root / target_name

    result = box.run(INSTALL, "--target-dir", str(target))

    assert result.code == 0, result.output
    assert _installed(target)
    # The printed commands are quoted so that they can be pasted.
    assert str(target) not in result.output.split("First steps:")[1]


def test_relative_target_directory(box: Sandbox) -> None:
    result = box.run(INSTALL, "--target-dir", "relative")

    assert result.code == 0, result.output
    assert _installed(box.root / "relative")
    assert f"-e {box.root}/relative/extracted" in "\n".join(box.calls)


def test_log_path_follows_the_data_directory_not_the_target(box: Sandbox) -> None:
    result = box.run(INSTALL, "--target-dir", str(box.root / "elsewhere"))

    expected = f"tail -f {box.home}/.local/share/neo-rx/logs/aprs/neo-rx.log"
    assert expected in result.output


@pytest.mark.parametrize("extra_args", [[], ["--yes"]])
def test_dry_run_changes_nothing(box: Sandbox, extra_args: list[str]) -> None:
    target = box.root / "dry"

    result = box.run(INSTALL, "--dry-run", "--target-dir", str(target), *extra_args)

    assert result.code == 0, result.output
    assert not target.exists()
    assert list(box.tmp.iterdir()) == []
    assert not any(c.startswith(("curl", "sudo", "venv-python")) for c in box.calls)
    assert not any("-m venv" in c for c in box.calls)
    assert "nothing was changed" in result.output


@pytest.mark.parametrize("prefix", ["", "NESDR-Smart-v5-APRS-iGate-master/"])
def test_both_archive_layouts_are_understood(box: Sandbox, prefix: str) -> None:
    box.make_archive(prefix=prefix)
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target))

    assert result.code == 0, result.output
    assert (target / "extracted" / "src" / "neo_core").is_dir()


def test_falls_back_to_the_branch_archive(box: Sandbox) -> None:
    box.flag("no-release")

    result = box.run(INSTALL)

    assert result.code == 0, result.output
    downloads = [c for c in box.calls if c.startswith("curl")]
    assert "/releases/download/" in downloads[0]
    assert downloads[1].endswith("/archive/refs/heads/master.tar.gz")


def test_unrecognised_archive_installs_nothing(box: Sandbox) -> None:
    with tarfile.open(box.archive, "w:gz") as archive:
        archive.add(box.log, arcname="README")
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target))

    assert result.code == 1
    assert "does not contain Neo-RX" in result.output
    assert not target.exists()


def test_reinstall_removes_deleted_files_and_keeps_the_rest(box: Sandbox) -> None:
    target = box.root / "t"
    box.make_archive(extra="src/neo_core/removed_later.py")
    box.run(INSTALL, "--target-dir", str(target))
    (target / "logs").mkdir()
    (target / ".venv" / "user-added").touch()
    box.make_archive()

    result = box.run(INSTALL, "--target-dir", str(target))

    assert result.code == 0, result.output
    assert not (target / "extracted/src/neo_core/removed_later.py").exists()
    assert not (target / "extracted.new").exists()
    assert (target / "logs").is_dir()
    assert (target / ".venv" / "user-added").exists()


@pytest.mark.parametrize("existing", ["extracted/notes.txt", ".venv/pyvenv.cfg"])
def test_refuses_to_overwrite_unrelated_files(box: Sandbox, existing: str) -> None:
    target = box.root / "someone-elses"
    path = target / existing
    path.parent.mkdir(parents=True)
    path.write_text("keep me", encoding="utf-8")

    result = box.run(INSTALL, "--target-dir", str(target), "--yes")

    assert result.code == 1
    assert "choose another --target-dir" in result.output
    assert path.read_text(encoding="utf-8") == "keep me"
    assert box.calls == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--target-dir"], "--target-dir needs a path"),
        (["--target-dir", "--yes"], "--target-dir needs a path"),
        (["--target-dir", ""], "--target-dir needs a path"),
        (["--bogus"], "Unknown argument: --bogus"),
    ],
)
def test_bad_arguments(box: Sandbox, args: list[str], message: str) -> None:
    result = box.run(INSTALL, *args)

    assert result.code == 2
    assert message in result.output
    assert box.calls == []


def test_help(box: Sandbox) -> None:
    result = box.run(INSTALL, "--help", piped=True)

    assert result.code == 0
    assert "Usage: install.sh" in result.output
    assert box.calls == []


def test_missing_required_package_stops_when_declined(box: Sandbox) -> None:
    box.flag("no-venv")
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target), answers="n\n")

    assert result.code == 1
    assert "install python3-venv and run this installer again" in result.output
    assert not target.exists()
    assert _privileged(box.calls) == []


def test_missing_required_package_is_installed_when_agreed(box: Sandbox) -> None:
    box.flag("no-venv")

    result = box.run(INSTALL, answers="y\nn\n")

    assert result.code == 0, result.output
    assert _privileged(box.calls) == [
        "sudo apt-get update",
        "sudo apt-get install -y python3-venv",
    ]


def test_old_python_is_rejected_before_anything_is_changed(box: Sandbox) -> None:
    box.flag("old-python")
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target), "--yes")

    assert result.code == 1
    assert "Python 3.11 or newer" in result.output
    assert not target.exists()
    assert _privileged(box.calls) == []


def test_truncated_download_does_nothing(box: Sandbox) -> None:
    whole = INSTALL.read_text(encoding="utf-8")
    truncated = whole[: whole.index('main "$@"; exit')]

    result = box.run(INSTALL, "--yes", piped=True, text=truncated)

    assert box.calls == []
    assert not (box.home / ".local").exists()
    assert "Installing" not in result.output


def test_started_with_sh_switches_to_bash(box: Sandbox) -> None:
    result = box.run(INSTALL, "--help", shell="sh")

    assert result.code == 0, result.output
    assert "Usage: install.sh" in result.output


# -- uninstall.sh ---------------------------------------------------------------


def _install_with_data(box: Sandbox, *args: str) -> tuple[Path, Path, Path]:
    """Install, then create data and configuration as normal use would."""
    result = box.run(INSTALL, *args)
    assert result.code == 0, result.output
    data = box.home / ".local/share/neo-rx"
    config = box.home / ".config/neo-rx"
    for directory in (data / "logs", data / "instances", data / "adsb", config):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "file").write_text("x", encoding="utf-8")
    target = Path(args[1]) if args else data
    return target, data, config


def test_uninstall_keeps_data_and_config_without_a_terminal(box: Sandbox) -> None:
    target, data, config = _install_with_data(box)

    result = box.run(UNINSTALL)

    assert result.code == 0, result.output
    assert not (target / ".venv").exists()
    assert not (target / "extracted").exists()
    for kept in (data / "logs", data / "instances", data / "adsb", config):
        assert (kept / "file").exists()


def test_uninstall_asks_before_deleting_data_and_config(box: Sandbox) -> None:
    _, data, config = _install_with_data(box)

    result = box.run(UNINSTALL, answers="n\ny\n")

    assert result.code == 0, result.output
    assert result.terminal.count("[y/N]") == 2
    assert (data / "instances" / "file").exists()
    assert not config.exists()


def test_uninstall_purge_removes_everything(box: Sandbox) -> None:
    target, data, config = _install_with_data(box)

    result = box.run(UNINSTALL, "--purge")

    assert result.code == 0, result.output
    assert not data.exists()
    assert not config.exists()
    assert not target.exists()


def test_uninstall_dry_run_removes_nothing(box: Sandbox) -> None:
    target, data, config = _install_with_data(box)

    result = box.run(UNINSTALL, "--dry-run", "--purge")

    assert result.code == 0, result.output
    assert _installed(target)
    assert (data / "logs" / "file").exists()
    assert (config / "file").exists()
    assert f"would remove {target}/.venv" in result.output


def test_uninstall_custom_directory_from_the_installed_copy(box: Sandbox) -> None:
    custom = box.root / "with space"
    target, data, _ = _install_with_data(box, "--target-dir", str(custom))

    result = box.run(target / "extracted" / "uninstall.sh", "--target-dir", str(custom))

    assert result.code == 0, result.output
    assert not custom.exists()
    assert (data / "logs" / "file").exists()


def test_uninstall_leaves_unrelated_directories_alone(box: Sandbox) -> None:
    project = box.root / "my-project"
    (project / ".venv").mkdir(parents=True)
    (project / "extracted").mkdir()
    (project / "extracted" / "notes.txt").touch()

    result = box.run(UNINSTALL, "--target-dir", str(project), "--purge")

    assert result.code == 0, result.output
    assert "No installation found" in result.output
    assert (project / ".venv").is_dir()
    assert (project / "extracted" / "notes.txt").exists()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--target-dir"], "--target-dir needs a path"),
        (["--bogus"], "Unknown argument: --bogus"),
    ],
)
def test_uninstall_bad_arguments(box: Sandbox, args: list[str], message: str) -> None:
    result = box.run(UNINSTALL, *args)

    assert result.code == 2
    assert message in result.output


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="needs shellcheck")
def test_scripts_pass_shellcheck() -> None:
    result = subprocess.run(
        ["shellcheck", str(INSTALL), str(UNINSTALL)], capture_output=True, text=True
    )

    assert result.returncode == 0, result.stdout
