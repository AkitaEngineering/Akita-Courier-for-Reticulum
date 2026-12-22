"""Regression coverage for interruption, retries and existing destination files."""

import io
import os
import queue
import threading
from types import SimpleNamespace

import pytest
from test_protocol_runtime import DummyLink, build_zfile_packet

import akita_courier as azr
from akita_courier_config import MAX_FILE_SIZE, check_source, load_identity, normalize_address

header = azr.build_zmodem_header


def data_packet(offset, data):
    return header(azr.AKITA_ZDATA, offset) + data + azr.crc32_func(data).to_bytes(4, "little")


@pytest.fixture
def peer(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(azr, "receive_directory", str(tmp_path))
    monkeypatch.setattr(azr, "file_to_send_path", str(tmp_path / "file.bin"))
    monkeypatch.setattr(azr, "receive_conflict_policy", "skip")
    monkeypatch.setattr(azr, "event_stream", io.StringIO())
    monkeypatch.setattr(azr, "link_send", lambda link, data: sent.append(data) is None)
    monkeypatch.setattr(azr, "conflict_answers", queue.Queue())

    def run(*responses, send=False):
        monkeypatch.setattr(azr, "target_link", DummyLink())
        monkeypatch.setattr(azr, "transfer_event", threading.Event())
        monkeypatch.setattr(azr, "cancel_transfer_flag", threading.Event())
        replies = iter(responses)
        sent.clear()
        monkeypatch.setattr(azr, "link_receive", lambda timeout=0: next(replies, None))
        if send:
            result = azr.run_zmodem_sender_protocol()
        else:
            result = azr.run_zmodem_receiver_protocol()
        assert azr.transfer_event.is_set() and azr.target_link is None
        return result, [azr.parse_zmodem_header(packet)[:2] for packet in sent]

    return run


@pytest.mark.parametrize("reply", [None, azr.AKITA_ZFERR, azr.AKITA_ZNAK, azr.AKITA_ZFIN])
def test_sender_needs_commit_confirmation(peer, tmp_path, reply, capsys):
    (tmp_path / "file.bin").write_bytes(b"hi")
    result, frames = peer(
        header(azr.AKITA_ZRINIT),
        header(azr.AKITA_ZRPOS),
        header(azr.AKITA_ZACK, 2),
        header(reply) if reply else None,
        send=True,
    )
    assert result == "failed"
    assert (azr.AKITA_ZEOF, 2) in frames
    assert "sent successfully" not in capsys.readouterr().out


def test_sender_missing_file_releases_link(peer):
    assert peer(send=True)[0] == "failed"


def test_sender_bounds_repeated_zrpos(peer, tmp_path):
    (tmp_path / "file.bin").write_bytes(b"file")
    result, frames = peer(header(azr.AKITA_ZRINIT), *[header(azr.AKITA_ZRPOS)] * 11, send=True)
    assert result == "failed"
    assert frames[-1][0] == azr.AKITA_ZABORT
    assert frames.count((azr.AKITA_ZDATA, 0)) == 10


def offer(size=6):
    return header(azr.AKITA_ZRQINIT), build_zfile_packet("file.bin", size=size)


@pytest.mark.parametrize("changes", [{"mtime": 1}, {"mode": 0o600}, {"offset": 1}, {"size": 12}])
def test_mismatched_checkpoint_cannot_bypass_skip(peer, tmp_path, changes):
    original = tmp_path / "file.bin"
    original.write_bytes(b"old")
    checkpoint = {"filename": "file.bin", "size": 6, "offset": 3, "mtime": 0, "mode": 0o644}
    checkpoint.update(changes)
    azr.save_checkpoint(**checkpoint)
    result, frames = peer(*offer())
    assert result == "skipped"
    assert frames[-1][0] == azr.AKITA_ZSKIP
    assert original.read_bytes() == b"old"
    assert azr.load_checkpoint("file.bin") == checkpoint


def test_interrupted_overwrite_preserves_original_and_resumes(peer, monkeypatch, tmp_path):
    original = tmp_path / "file.bin"
    original.write_bytes(b"old file")
    monkeypatch.setattr(azr, "receive_conflict_policy", "overwrite")
    result, _ = peer(*offer(), data_packet(0, b"abc"), header(azr.AKITA_ZCAN))
    assert result == "failed"
    assert original.read_bytes() == b"old file"
    assert azr.load_checkpoint("file.bin")["offset"] == 3
    result, frames = peer(*offer(), data_packet(3, b"def"), header(azr.AKITA_ZEOF, 6), header(azr.AKITA_ZFIN))
    assert result == "success"
    assert (azr.AKITA_ZRPOS, 3) in frames
    assert original.read_bytes() == b"abcdef"
    assert list(tmp_path.iterdir()) == [original]


def test_bad_crc_and_duplicate_do_not_write_extra_bytes(peer, tmp_path):
    chunk = data_packet(0, b"abcdef")
    broken = chunk[:-1] + bytes([chunk[-1] ^ 1])
    result, frames = peer(*offer(), broken, chunk, chunk, header(azr.AKITA_ZEOF, 6), header(azr.AKITA_ZFIN))
    assert result == "success"
    assert frames.count((azr.AKITA_ZRPOS, 0)) == 2
    assert frames.count((azr.AKITA_ZACK, 6)) == 2
    assert (tmp_path / "file.bin").read_bytes() == b"abcdef"


def test_zero_byte_file(peer, tmp_path):
    result, _ = peer(*offer(0), header(azr.AKITA_ZEOF), header(azr.AKITA_ZFIN))
    assert result == "success"
    assert (tmp_path / "file.bin").read_bytes() == b""


def test_no_space_keeps_original(peer, monkeypatch, tmp_path):
    original = tmp_path / "file.bin"
    original.write_bytes(b"old")
    monkeypatch.setattr(azr, "receive_conflict_policy", "overwrite")
    monkeypatch.setattr(azr.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    result, frames = peer(*offer())
    assert result == "failed"
    assert frames[-1][0] == azr.AKITA_ZFERR
    assert original.read_bytes() == b"old"


@pytest.mark.parametrize("target", ["file.bin", "file.bin.checkpoint"])
def test_receiver_leaves_symlinks_alone(peer, tmp_path, target):
    other = tmp_path / "other"
    other.write_bytes(b"important")
    try:
        (tmp_path / target).symlink_to(other)
    except OSError:
        pytest.skip("Symlinks unavailable")
    result, _ = peer(*offer(), data_packet(0, b"abcdef"))
    assert result == "failed"
    assert other.read_bytes() == b"important"


@pytest.mark.parametrize("name", ["x.checkpoint", "x.akita-part", "a\nb"])
def test_reject_transfer_state_as_filename(peer, tmp_path, name):
    result, frames = peer(header(azr.AKITA_ZRQINIT), build_zfile_packet(name))
    assert result == "failed"
    assert frames[-1][0] == azr.AKITA_ZFERR
    assert list(tmp_path.iterdir()) == []


def test_unrelated_sidecar_survives(peer, tmp_path):
    sidecar = tmp_path / "file.bin.checkpoint"
    sidecar.write_bytes(b"unrelated data")
    assert peer(*offer())[0] == "failed"
    assert sidecar.read_bytes() == b"unrelated data"


def test_old_prompt_answer_cannot_replace_another_file(peer, monkeypatch, tmp_path):
    (tmp_path / "file.bin").write_bytes(b"old")
    monkeypatch.setattr(azr, "receive_conflict_policy", "prompt")
    azr.conflict_answers.put(("earlier", "overwrite"))

    def answer(event, **fields):
        if event == "conflict":
            azr.conflict_answers.put((fields["request_id"], "skip"))

    monkeypatch.setattr(azr, "notify", answer)
    assert peer(*offer())[0] == "skipped"
    assert (tmp_path / "file.bin").read_bytes() == b"old"


def test_both_ends_reject_oversized_files(peer, monkeypatch, tmp_path):
    assert peer(*offer(MAX_FILE_SIZE + 1))[0] == "failed"
    path = tmp_path / "file.bin"
    path.touch()
    stat = path.stat()
    with monkeypatch.context() as patch:
        patch.setattr(
            os, "stat", lambda path: SimpleNamespace(st_size=MAX_FILE_SIZE + 1, st_mode=stat.st_mode)
        )
        with pytest.raises(ValueError, match="4 GiB"):
            check_source(path)


def test_identity_and_address_round_trip(tmp_path):
    key = tmp_path / "keys" / "identity"
    identity = load_identity(key)
    assert load_identity(key).hash == identity.hash
    if os.name == "posix":
        assert not key.stat().st_mode & 0o077
    pretty = azr.RNS.prettyhexrep(identity.hash)
    assert normalize_address(" " + pretty.upper() + "\n") == identity.hash.hex()
    for invalid in ("z" * 32, "ab" * 15, pretty[:-1]):
        with pytest.raises(ValueError):
            normalize_address(invalid)
    key.write_bytes(b"broken")
    with pytest.raises(ValueError):
        load_identity(key)
    assert key.read_bytes() == b"broken"


def test_identity_upgrade_keeps_receive_address(tmp_path, monkeypatch):
    from akita_courier_config import DEFAULT_IDENTITY, LEGACY_IDENTITY, default_identity_path, service_hash

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert default_identity_path() == DEFAULT_IDENTITY
    previous = load_identity(LEGACY_IDENTITY)
    expected = azr.RNS.Destination.hash(previous, "akita_zmodem", "transfer_server")
    assert service_hash(load_identity(default_identity_path())) == expected
    assert not os.path.exists(os.path.expanduser(DEFAULT_IDENTITY))
    new_identity = load_identity(DEFAULT_IDENTITY)
    assert load_identity(default_identity_path()).hash == new_identity.hash
    assert load_identity(LEGACY_IDENTITY).hash == previous.hash
