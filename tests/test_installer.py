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
  printf '#!/bin/sh\\necho "neo-rx $*" >> "$STUB_LOG"\\necho "neo-rx 0.0-test"\\n' > "$3/bin/neo-rx"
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
  */readsb-install.sh) [ ! -e "$STUB_FLAGS/no-script" ] || exit 22 ;;
  http://localhost/*) [ ! -e "$STUB_FLAGS/no-map" ] || exit 22 ;;
esac
cp "$STUB_ARCHIVE" "$output"
"""

_LOGGING_STUB = """#!/bin/sh
echo "{name} $*" >> "$STUB_LOG"
"""

# Stand-ins for what the ADS-B step asks about the system.
_SYSTEM_STUBS = {
    "readsb": """#!/bin/sh
if [ -e "$STUB_FLAGS/rtlsdr" ]; then
  echo "use with --device-type rtlsdr"
fi
echo "  --device-type=<type>"
""",
    "ss": """#!/bin/sh
[ ! -e "$STUB_FLAGS/port-80" ] || echo "LISTEN 0 511 *:80 *:*"
""",
    "systemctl": """#!/bin/sh
case "$*" in
  "is-active --quiet lighttpd") [ -e "$STUB_FLAGS/lighttpd" ] ;;
  "is-active --quiet readsb") [ ! -e "$STUB_FLAGS/readsb-down" ] ;;
esac
""",
    "dpkg-query": """#!/bin/sh
[ -e "$STUB_FLAGS/distro-readsb" ] && printf 'install ok installed'
""",
    "rtl_test": """#!/bin/sh
cat "$STUB_FLAGS/sdrs" >&2 2>/dev/null
exit 1
""",
}

# sudo only records what it is asked to do, except that it performs the file
# copies, and "running" the decoder's install script makes readsb capable.
_ADSB_SUDO_STUB = """#!/bin/sh
echo "sudo $*" >> "$STUB_LOG"
case "$1" in
  cp) shift; exec cp "$@" ;;
  bash)
    [ ! -e "$STUB_FLAGS/script-fails" ] || exit 1
    : > "$STUB_FLAGS/rtlsdr"
    mkdir -p "$TAR1090_DIR"
    ;;
esac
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
        for name in ("sudo", "apt-get", "usermod", "wget", "sleep"):
            self.stub(name, _LOGGING_STUB.format(name=name))
        for name, body in _SYSTEM_STUBS.items():
            self.stub(name, body)
        # Never the real decoder settings or map.
        self.readsb_config = root / "readsb.default"
        self.map_dir = root / "tar1090"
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
            "READSB_CONFIG": str(self.readsb_config),
            "TAR1090_DIR": str(self.map_dir),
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
    result = box.run(INSTALL, answers=answer + "n\n", piped=piped)

    assert result.code == 0, result.output
    assert result.terminal.count("[y/N]") == 2  # radio tools, then ADS-B
    assert "Install radio tools (rtl-sdr direwolf)" in result.terminal
    assert _privileged(box.calls) == [
        "sudo apt-get update",
        "sudo apt-get install -y rtl-sdr direwolf",
    ]


@pytest.mark.parametrize("answer", ["n\n", "\n", "maybe\n"])
def test_other_answers_do_not_use_sudo(box: Sandbox, answer: str) -> None:
    result = box.run(INSTALL, answers=answer + "n\n", piped=True)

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

    result = box.run(INSTALL, answers="n\n")

    assert result.code == 0, result.output
    assert "Install radio tools" not in result.terminal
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


# -- Installing an archive other than the current release ------------------------------


def _older_archive(box: Sandbox) -> Path:
    """Return an archive that differs from the current release by one file."""
    box.make_archive(extra="OLDER")
    older = box.root / "older.tar.gz"
    shutil.copy(box.archive, older)
    box.make_archive()
    return older


def test_archive_file_is_installed_instead_of_the_release(box: Sandbox) -> None:
    older = _older_archive(box)
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target), "--archive", str(older))

    assert result.code == 0, result.output
    assert (target / "extracted" / "OLDER").exists()
    assert not any(c.startswith("curl") for c in box.calls)
    assert "not the current release" in result.output


def test_archive_url_is_downloaded_instead_of_the_release(box: Sandbox) -> None:
    box.make_archive(extra="OLDER")
    target = box.root / "t"
    url = "https://example.invalid/neo-rx-0.5.0.tar.gz"

    result = box.run(INSTALL, "--target-dir", str(target), "--archive", url)

    assert result.code == 0, result.output
    assert (target / "extracted" / "OLDER").exists()
    downloads = [c for c in box.calls if c.startswith("curl")]
    assert len(downloads) == 1 and downloads[0].endswith(url)


def test_failed_archive_download_does_not_install_the_release(box: Sandbox) -> None:
    box.flag("no-release")
    target = box.root / "t"
    url = "https://example.invalid/releases/download/v0.5.0/neo-rx.tar.gz"

    result = box.run(INSTALL, "--target-dir", str(target), "--archive", url)

    assert result.code == 1
    assert "could not download" in result.output
    assert len([c for c in box.calls if c.startswith("curl")]) == 1
    assert not target.exists()


def test_archive_file_named_like_an_option_is_still_read(box: Sandbox) -> None:
    older = _older_archive(box)
    shutil.copy(older, box.root / "-v")
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target), "--archive", "-v")

    assert result.code == 0, result.output
    assert (target / "extracted" / "OLDER").exists()


def test_archive_that_is_not_neo_rx_installs_nothing(box: Sandbox) -> None:
    other = box.root / "other.tar.gz"
    with tarfile.open(other, "w:gz") as archive:
        archive.add(box.log, arcname="README")
    target = box.root / "t"

    result = box.run(INSTALL, "--target-dir", str(target), "--archive", str(other))

    assert result.code == 1
    assert "does not contain Neo-RX" in result.output
    assert not target.exists()


@pytest.mark.parametrize("kind", ["file", "url"])
def test_archive_dry_run_changes_nothing(box: Sandbox, kind: str) -> None:
    source = str(_older_archive(box)) if kind == "file" else "https://x.invalid/a.tgz"
    target = box.root / "dry"

    result = box.run(
        INSTALL, "--dry-run", "--target-dir", str(target), "--archive", source
    )

    assert result.code == 0, result.output
    assert not target.exists()
    assert list(box.tmp.iterdir()) == []
    assert not any(c.startswith(("curl", "sudo", "venv-python")) for c in box.calls)
    assert source in result.output
    assert "repo-master" not in result.output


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
        (["--archive"], "--archive needs a file or URL"),
        (["--archive", "--yes"], "--archive needs a file or URL"),
        (["--archive", ""], "--archive needs a file or URL"),
        (["--archive", "/no/such/file.tar.gz"], "--archive: no such file"),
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
    assert "--archive FILE|URL" in result.output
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

    result = box.run(INSTALL, answers="y\nn\nn\n")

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


def test_first_steps_without_adsb_are_for_aprs_only(box: Sandbox) -> None:
    result = box.run(INSTALL)

    steps = result.output.split("First steps:")[1]
    assert "APRS iGate (these steps are needed only for APRS)" in steps
    assert "neo-rx adsb" not in steps  # the temporary path may say "adsb"
    assert "Running as a systemd service" in steps
    assert "extracted/docs/INSTALL.md" in steps


# -- ADS-B reception --------------------------------------------------------------

_SDRS_ONE = "Found 1 device(s):\n  0:  Nooelec, NESDR SMArt v5, SN: 22222222\n"
_SDRS_TWO = (
    "Found 2 device(s):\n  0:  Generic, RTL2832U, SN: 33333333\n"
    "  1:  Nooelec, NESDR SMArt v5, SN: 22222222\n"
)
_ORIGINAL = '# settings\nRECEIVER_OPTIONS="--gain 35"\nNET_OPTIONS="--net"\n'


@pytest.fixture
def adsb(box: Sandbox) -> Sandbox:
    """A system whose readsb cannot use an SDR, with the radio tools present."""
    box.stub("sudo", _ADSB_SUDO_STUB)
    box.stub("rtl_fm")
    box.stub("direwolf")
    box.readsb_config.write_text(_ORIGINAL, encoding="utf-8")
    (box.flags / "sdrs").write_text(_SDRS_ONE, encoding="utf-8")
    box.flag("distro-readsb")
    return box


def _changes(box: Sandbox) -> list[str]:
    """The privileged commands, without temporary paths."""
    shortened = []
    for call in _privileged(box.calls):
        words = [
            w.rsplit("/", 1)[-1] if str(box.root) in w else w for w in call.split()
        ]
        shortened.append(" ".join(words))
    return shortened


@pytest.mark.parametrize("args", [[], ["--yes"]])
def test_adsb_is_not_set_up_unless_asked_for(adsb: Sandbox, args: list[str]) -> None:
    result = adsb.run(INSTALL, *args)

    assert result.code == 0, result.output
    assert "Skipping ADS-B reception" in result.output
    assert _privileged(adsb.calls) == []
    assert adsb.readsb_config.read_text(encoding="utf-8") == _ORIGINAL


@pytest.mark.parametrize("answer", ["n\n", "\n"])
def test_adsb_question_defaults_to_no(adsb: Sandbox, answer: str) -> None:
    result = adsb.run(INSTALL, answers=answer, piped=True)

    assert result.code == 0, result.output
    # What it will do is explained before the question.
    assert "third-party script as" in result.output
    assert "Set up ADS-B reception" in result.terminal
    assert _privileged(adsb.calls) == []


@pytest.mark.parametrize(
    ("args", "answers"),
    [(["--adsb"], None), ([], "y\n"), (["--yes", "--adsb"], None)],
    ids=["option", "question", "yes"],
)
def test_adsb_installs_the_decoder_and_points_it_at_the_sdr(
    adsb: Sandbox, args: list[str], answers: str | None
) -> None:
    result = adsb.run(INSTALL, *args, answers=answers, piped=True)

    assert result.code == 0, result.output
    assert _changes(adsb) == [
        "sudo apt-get remove -y readsb",
        "sudo bash readsb-install.sh",
        "sudo cp -p readsb.default readsb.default.neo-rx.bak",
        "sudo cp readsb.default readsb.default",
        "sudo systemctl restart readsb",
    ]
    assert adsb.readsb_config.read_text(encoding="utf-8") == _ORIGINAL.replace(
        '"--gain 35"', '"--device-type rtlsdr --device 22222222 --gain 35"'
    )
    backup = Path(f"{adsb.readsb_config}.neo-rx.bak")
    assert backup.read_text(encoding="utf-8") == _ORIGINAL
    assert "neo-rx adsb setup --non-interactive --device-id 22222222" in adsb.calls
    steps = result.output.split("First steps:")[1]
    # ADS-B comes first, and APRS is marked as separate.
    assert steps.index("neo-rx adsb listen") < steps.index("neo-rx aprs setup")
    assert "Live map: http://localhost/tar1090/" in steps
    assert "needed only for APRS" in steps


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            "--device 0 --device-type rtlsdr --gain auto --ppm 0",
            "--device-type rtlsdr --device 44444444 --gain auto --ppm 0",
        ),
        (
            "--device=old --device-type=none --gain 35",
            "--device-type rtlsdr --device 44444444 --gain 35",
        ),
        ("", "--device-type rtlsdr --device 44444444"),
    ],
)
def test_adsb_replaces_the_old_device_settings(
    adsb: Sandbox, before: str, after: str
) -> None:
    adsb.readsb_config.write_text(f'RECEIVER_OPTIONS="{before}"', encoding="utf-8")

    result = adsb.run(INSTALL, "--adsb-device", "44444444")

    assert result.code == 0, result.output
    assert adsb.readsb_config.read_text(encoding="utf-8") == (
        f'RECEIVER_OPTIONS="{after}"\n'
    )


@pytest.mark.parametrize(
    ("answer", "options"),
    [
        ("22222222\n", "--device-type rtlsdr --device 22222222 --gain 35"),
        ("\n", "--device-type rtlsdr --gain 35"),
        ('"; rm x\n', "--device-type rtlsdr --gain 35"),
    ],
)
def test_adsb_asks_which_of_several_sdrs(
    adsb: Sandbox, answer: str, options: str
) -> None:
    (adsb.flags / "sdrs").write_text(_SDRS_TWO, encoding="utf-8")

    result = adsb.run(INSTALL, "--adsb", answers=answer, piped=True)

    assert result.code == 0, result.output
    assert "33333333" in result.terminal
    assert f'RECEIVER_OPTIONS="{options}"' in adsb.readsb_config.read_text(
        encoding="utf-8"
    )


def test_adsb_keeps_the_current_sdr_when_it_cannot_ask(adsb: Sandbox) -> None:
    (adsb.flags / "sdrs").write_text(_SDRS_TWO, encoding="utf-8")
    adsb.readsb_config.write_text(
        'RECEIVER_OPTIONS="--device 1 --gain 35"\n', encoding="utf-8"
    )

    result = adsb.run(INSTALL, "--adsb")

    assert result.code == 0, result.output
    assert "name one with --adsb-device" in result.output
    assert adsb.readsb_config.read_text(encoding="utf-8") == (
        'RECEIVER_OPTIONS="--device-type rtlsdr --device 1 --gain 35"\n'
    )
    assert not any("adsb setup" in call for call in adsb.calls)


def test_adsb_leaves_a_working_installation_alone(adsb: Sandbox) -> None:
    adsb.flag("rtlsdr")
    adsb.map_dir.mkdir()
    ready = 'RECEIVER_OPTIONS="--device-type rtlsdr --device 22222222"\n'
    adsb.readsb_config.write_text(ready, encoding="utf-8")
    adsb.flag("port-80")
    adsb.flag("lighttpd")

    result = adsb.run(INSTALL, "--adsb")

    assert result.code == 0, result.output
    assert "already installed" in result.output
    assert _changes(adsb) == ["sudo systemctl restart readsb"]
    assert adsb.readsb_config.read_text(encoding="utf-8") == ready
    assert not any("readsb-install" in call for call in adsb.calls)


def test_adsb_stops_before_changing_anything_if_port_80_is_taken(
    adsb: Sandbox,
) -> None:
    adsb.flag("port-80")

    result = adsb.run(INSTALL, "--adsb")

    assert result.code == 0, result.output
    assert "port 80" in result.output
    assert "ADS-B setup did not finish" in result.output
    assert _privileged(adsb.calls) == []
    assert not any("readsb-install" in call for call in adsb.calls)


@pytest.mark.parametrize(
    ("flag", "message", "changed"),
    [
        ("no-script", "Could not download", False),
        ("script-fails", "install script failed", False),
        ("readsb-down", "readsb is not running", True),
        ("no-map", "map is not answering", True),
    ],
)
def test_adsb_failures_are_reported(
    adsb: Sandbox, flag: str, message: str, changed: bool
) -> None:
    adsb.flag(flag)

    result = adsb.run(INSTALL, "--adsb")

    assert result.code == 0, result.output
    assert message in result.output
    assert "ADS-B setup did not finish" in result.output
    assert "installation complete" in result.output
    assert "neo-rx adsb listen" not in result.output
    assert (adsb.readsb_config.read_text(encoding="utf-8") != _ORIGINAL) is changed
    if flag == "no-script":
        assert _privileged(adsb.calls) == []


def test_adsb_does_not_edit_settings_it_cannot_read_safely(adsb: Sandbox) -> None:
    unusual = "RECEIVER_OPTIONS='--gain 35'\n"
    adsb.readsb_config.write_text(unusual, encoding="utf-8")

    result = adsb.run(INSTALL, "--adsb")

    assert "set --device-type rtlsdr --device 22222222" in result.output
    assert adsb.readsb_config.read_text(encoding="utf-8") == unusual


def test_adsb_dry_run_changes_nothing(adsb: Sandbox) -> None:
    result = adsb.run(INSTALL, "--dry-run", "--adsb-device", "22222222")

    assert result.code == 0, result.output
    assert "DRY RUN: sudo apt-get remove -y readsb" in result.output
    assert "DRY RUN: set --device-type rtlsdr --device 22222222" in result.output
    assert not any(c.startswith(("curl", "sudo")) for c in adsb.calls)
    assert adsb.readsb_config.read_text(encoding="utf-8") == _ORIGINAL


@pytest.mark.parametrize(
    "args",
    [
        ["--adsb-device"],
        ["--adsb-device", "--yes"],
        ["--adsb-device", ""],
        ["--adsb-device", 'a" --x'],
    ],
)
def test_bad_adsb_device(box: Sandbox, args: list[str]) -> None:
    result = box.run(INSTALL, *args)

    assert result.code == 2
    assert "--adsb-device needs a serial number or index" in result.output
    assert box.calls == []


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
