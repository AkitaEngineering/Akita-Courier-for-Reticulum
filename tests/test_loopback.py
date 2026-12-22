"""Exercise real Reticulum endpoints over a private TCP loopback interface."""

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "akita_zmodem_rns.py"


def make_configs(folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    for role, interface in (
        ("receiver", f"type = TCPServerInterface\nlisten_ip = 127.0.0.1\nlisten_port = {port}"),
        ("sender", f"type = TCPClientInterface\ntarget_host = 127.0.0.1\ntarget_port = {port}"),
    ):
        config = folder / role
        config.mkdir()
        (config / "config").write_text(
            "[reticulum]\nshare_instance = No\nenable_transport = No\n"
            "[interfaces]\n[[loopback]]\nenabled = Yes\n" + interface + "\n"
        )


def test_live_transfer(tmp_path):
    make_configs(tmp_path)
    inbox = tmp_path / "inbox"
    source = tmp_path / "snow 雪.bin"
    source.write_bytes(bytes(range(256)) * 20)
    log = tmp_path / "receiver.log"

    def cli(role):
        return [
            sys.executable,
            "-u",
            "-X",
            "utf8",
            str(SCRIPT),
            "--config",
            str(tmp_path / role),
            "-i",
            str(tmp_path / role / "node.key"),
            "-v",
        ]

    with log.open("w", encoding="utf-8") as output:
        receiver = subprocess.Popen(
            cli("receiver") + ["receive", "--recvdir", str(inbox), "--conflict-policy", "skip"],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(100):
                logs = log.read_text(encoding="utf-8")
                if "Service Announce Hash:" in logs:
                    break
                assert receiver.poll() is None, logs
                time.sleep(0.1)
            else:
                pytest.fail(f"Receiver failed to start. {logs}")

            address = logs.split("Service Announce Hash: ")[1].split()[0]
            command = cli("sender") + ["send", "-f", str(source), "-d", f"<{address}>"]
            result = subprocess.run(command, check=False, encoding="utf-8", capture_output=True, timeout=45)
            assert result.returncode == 0, (result.stdout, result.stderr, log.read_text(encoding="utf-8"))
            assert "sent successfully" in result.stdout
            received = inbox / source.name
            assert received.read_bytes() == source.read_bytes()
            assert int(received.stat().st_mtime) == int(source.stat().st_mtime)
            assert not (inbox / (source.name + ".checkpoint")).exists()
            source.write_bytes(b"keep the first file")
            command[-1] = logs.split("Reticulum identity hash: ")[1].split()[0]
            result = subprocess.run(command, check=False, encoding="utf-8", capture_output=True, timeout=45)
            assert result.returncode == 0, (result.stdout, result.stderr, log.read_text(encoding="utf-8"))
            assert "skipped by receiver" in result.stdout
            assert received.read_bytes() == bytes(range(256)) * 20
        finally:
            receiver.terminate()
            try:
                receiver.wait(timeout=5)
            except subprocess.TimeoutExpired:
                receiver.kill()
                receiver.wait()
